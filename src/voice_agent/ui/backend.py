"""Thin UI adapter reusing existing Phase 1-4 Voice Agent backend modules.

No scheduling, extraction, safety, or RAG logic is duplicated here.
When live PostgreSQL, MongoDB, OpenAI, or LangSmith are not configured/reachable,
this adapter explicitly reports them as unavailable and uses the existing
`InMemorySchedulingRepository` + a clearly labeled deterministic demo extractor
(never claiming live external integrations passed).
"""

from __future__ import annotations

import os
import re
import socket
import threading
import uuid
from datetime import date, datetime, timezone
from typing import Any

from voice_agent.config import DAILY_SLOT_WINDOWS, SLOTS_PER_TECHNICIAN, get_settings
from voice_agent.db.mongodb.collections import COLLECTION_VALIDATORS
from voice_agent.db.persistence import MongoLogRepositories, PostgresCallEventRepository
from voice_agent.integration import VoiceAgentSystemPipeline
from voice_agent.models import (
    ApplianceDetails,
    ApplianceType,
    CustomerIntent,
    CustomerIntentResult,
    ExtractedCustomerInfo,
    IssueSeverity,
    SafetyFlags,
    SafetyFlagType,
    SafetySeverity,
)
from voice_agent.observability import get_langsmith_config_summary
from voice_agent.rag import answer_faq_question, load_faq_kb
from voice_agent.scheduling import (
    InMemorySchedulingRepository,
    PostgresSchedulingRepository,
    SchedulingEngine,
)
from voice_agent.workflow import (
    MENU_PROMPT,
    build_langchain_extractor,
    detect_dnc_phrase,
    detect_safety_hazards,
    is_vague_time_phrase,
)
from voice_agent.workflow.graph import close_checkpointer, create_checkpointer


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    sock = socket.socket()
    sock.settimeout(timeout)
    try:
        sock.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


class _InMemoryEventRepo:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, int], dict[str, Any]] = {}

    def save_event(self, event: dict[str, Any]) -> None:
        self.save_events([event])

    def save_events(self, events: list[dict[str, Any]]) -> int:
        added = 0
        for ev in events:
            key = (ev["call_id"], int(ev["sequence_no"]))
            if key not in self.rows:
                self.rows[key] = dict(ev)
                added += 1
        return added


class _InMemoryMongoRepo:
    def __init__(self) -> None:
        self.transcripts: dict[str, dict[str, Any]] = {}
        self.extracted: dict[str, dict[str, Any]] = {}
        self.decisions: dict[str, dict[str, Any]] = {}
        self.handoffs: dict[str, dict[str, Any]] = {}

    def upsert_transcript(self, doc: dict[str, Any]) -> str:
        self.transcripts[doc["call_id"]] = dict(doc)
        return doc["call_id"]

    def upsert_extracted_details(self, doc: dict[str, Any]) -> str:
        key = f"{doc['call_id']}:{doc.get('prompt_version', 'v1')}"
        self.extracted[key] = dict(doc)
        return key

    def upsert_decision_log(self, doc: dict[str, Any]) -> str:
        key = f"{doc['call_id']}:{doc['action']}"
        self.decisions[key] = dict(doc)
        return key

    def upsert_handoff(self, doc: dict[str, Any]) -> str:
        self.handoffs[doc["handoff_id"]] = dict(doc)
        return doc["handoff_id"]


class _DemoDeterministicExtractor:
    """Offline fallback extractor used ONLY when `OPENAI_API_KEY` is not set.

    Reuses the existing deterministic DNC, safety, and vague-time helpers so the
    real LangGraph workflow can be exercised interactively without live API keys.
    Clearly labeled as `demo_deterministic` in UI status and extracted metadata.
    """

    def invoke(self, messages: Any) -> ExtractedCustomerInfo:
        user_content = ""
        if isinstance(messages, list):
            for msg in messages:
                if isinstance(msg, dict) and msg.get("role") == "user":
                    user_content = msg.get("content", "")
        text = user_content
        if "Customer message:" in user_content:
            text = user_content.split("Customer message:", 1)[1].strip()
        lowered = text.lower()

        # Detect language style
        if re.search(r"[\u0900-\u097f]", text):
            lang = "hi"
        elif any(
            w in lowered
            for w in ("kar do", "karo", "mera", "meri", "kal", "shaam", "subah", "paas", "nahi", "haan", "kitna")
        ):
            lang = "hinglish"
        else:
            lang = "en"

        # Detect safety hazards using existing workflow backstop
        safety: SafetyFlags = detect_safety_hazards(text)

        # Detect appliance
        appliance_type = None
        for kw, a_type in (
            ("ac", ApplianceType.AC),
            ("air conditioner", ApplianceType.AC),
            ("fridge", ApplianceType.REFRIGERATOR),
            ("refrigerator", ApplianceType.REFRIGERATOR),
            ("washing", ApplianceType.WASHING_MACHINE),
            ("washer", ApplianceType.WASHING_MACHINE),
            ("microwave", ApplianceType.MICROWAVE),
            ("purifier", ApplianceType.WATER_PURIFIER),
            ("ro ", ApplianceType.WATER_PURIFIER),
            ("geyser", ApplianceType.GEYSER),
        ):
            if kw in lowered:
                appliance_type = a_type
                break

        # Detect slot code or explicit time window
        slot_code = None
        if re.search(r"slot[_\s]?1|9\s*(to|-)\s*11|09:00", lowered):
            slot_code = "SLOT_1"
        elif re.search(r"slot[_\s]?2|11:30|11\s*(to|-)\s*1", lowered):
            slot_code = "SLOT_2"
        elif re.search(r"slot[_\s]?3|14:30|2:30|2\s*(to|-)\s*4|3\s*(to|-)\s*5", lowered):
            slot_code = "SLOT_3"
        elif re.search(r"slot[_\s]?4|17:00|5\s*(to|-)\s*7", lowered):
            slot_code = "SLOT_4"

        # Detect landmark
        landmark = None
        lm_match = re.search(r"(?:near|opposite|beside|paas)\s+([A-Za-z0-9\s]+?)(?:,|\\.|$)", text, flags=re.I)
        if lm_match:
            landmark = lm_match.group(0).strip()

        # Detect intent
        vague_time = is_vague_time_phrase(text) and slot_code is None
        faq_question = None
        if detect_dnc_phrase(text):
            intent = CustomerIntent.DO_NOT_CALL
            confidence = 0.98
        elif safety.has_safety_risk:
            intent = CustomerIntent.SAFETY_EMERGENCY
            confidence = 0.95
        elif any(p in lowered for p in ("not be home", "won't be home", "nahi rahunga", "cancel", "radd")):
            intent = CustomerIntent.CANCEL
            confidence = 0.94
        elif any(p in lowered for p in ("how much", "cost", "charge", "price", "fee", "warranty", "kitna", "kharcha", "?")):
            intent = CustomerIntent.FAQ_QUESTION
            faq_question = text
            confidence = 0.91
        elif any(p in lowered for p in ("reschedule", "shift", "move", "change slot", "slot_", "after lunch", "evening", "shaam", "tomorrow", "kal")):
            intent = CustomerIntent.RESCHEDULE
            confidence = 0.92 if slot_code else 0.88
        elif any(p in lowered for p in ("human", "agent", "manager", "representative")):
            intent = CustomerIntent.REQUEST_HUMAN
            confidence = 0.95
        elif any(p in lowered for p in ("confirm", "haan", "yes", "works", "fine", "ok", "okay")):
            intent = CustomerIntent.CONFIRM
            confidence = 0.93
        else:
            intent = CustomerIntent.UNKNOWN
            confidence = 0.42

        appliance_details = None
        if appliance_type is not None:
            appliance_details = ApplianceDetails(
                appliance_type=appliance_type,
                issue_description=text[:140] if len(text) >= 3 else "Issue reported by customer",
                severity=IssueSeverity.CRITICAL if safety.severity == SafetySeverity.CRITICAL else IssueSeverity.MEDIUM,
            )

        return ExtractedCustomerInfo(
            language_detected=lang,  # type: ignore[arg-type]
            intent_result=CustomerIntentResult(intent=intent, confidence=confidence),
            appliance_details=appliance_details,
            preferred_date=date(2026, 12, 30) if slot_code else None,
            preferred_slot_code=slot_code,  # type: ignore[arg-type]
            preferred_time_text=text if (vague_time or slot_code) else None,
            is_vague_time=vague_time,
            landmark=landmark,
            faq_question=faq_question,
            safety_flags=safety,
            raw_summary_en=text[:180] if len(text) >= 3 else "Customer utterance",
            extraction_confidence=confidence,
            needs_clarification=vague_time,
            missing_fields=["preferred_slot_code"] if vague_time and intent == CustomerIntent.RESCHEDULE else [],
        )


def _json_safe(obj: Any) -> Any:
    """Recursively convert Pydantic models, dates, enums, and sets into JSON-safe values."""
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, (date, datetime)):
        return obj.isoformat()
    if hasattr(obj, "value"):
        return obj.value
    return obj


class _HybridEventRepo:
    """Always saves in memory; also mirrors idempotently to live PostgreSQL when available."""

    def __init__(self, inner: _InMemoryEventRepo, pg_repo: PostgresCallEventRepository | None) -> None:
        self.inner = inner
        self.pg_repo = pg_repo
        self.last_live_error: str | None = None

    @property
    def rows(self) -> dict[tuple[str, int], dict[str, Any]]:
        return self.inner.rows

    def save_event(self, event: dict[str, Any]) -> None:
        self.save_events([event])

    def save_events(self, events: list[dict[str, Any]]) -> int:
        added = self.inner.save_events(events)
        if self.pg_repo is not None and events:
            try:
                self.pg_repo.save_events(events)
                self.last_live_error = None
            except Exception as exc:
                self.last_live_error = f"{type(exc).__name__}: {exc}"
        return added


class _HybridMongoRepo:
    """Always saves in memory; also upserts to live MongoDB when available."""

    def __init__(self, inner: _InMemoryMongoRepo, live_repo: MongoLogRepositories | None) -> None:
        self.inner = inner
        self.live_repo = live_repo
        self.last_live_error: str | None = None

    @property
    def transcripts(self) -> dict[str, dict[str, Any]]:
        return self.inner.transcripts

    @property
    def extracted(self) -> dict[str, dict[str, Any]]:
        return self.inner.extracted

    @property
    def decisions(self) -> dict[str, dict[str, Any]]:
        return self.inner.decisions

    @property
    def handoffs(self) -> dict[str, dict[str, Any]]:
        return self.inner.handoffs

    def upsert_transcript(self, doc: dict[str, Any]) -> str:
        res = self.inner.upsert_transcript(doc)
        if self.live_repo is not None:
            try:
                self.live_repo.upsert_transcript(doc)
                self.last_live_error = None
            except Exception as exc:
                self.last_live_error = f"{type(exc).__name__}: {exc}"
        return res

    def upsert_extracted_details(self, doc: dict[str, Any]) -> str:
        res = self.inner.upsert_extracted_details(doc)
        if self.live_repo is not None:
            try:
                self.live_repo.upsert_extracted_details(doc)
                self.last_live_error = None
            except Exception as exc:
                self.last_live_error = f"{type(exc).__name__}: {exc}"
        return res

    def upsert_decision_log(self, doc: dict[str, Any]) -> str:
        res = self.inner.upsert_decision_log(doc)
        if self.live_repo is not None:
            try:
                self.live_repo.upsert_decision_log(doc)
                self.last_live_error = None
            except Exception as exc:
                self.last_live_error = f"{type(exc).__name__}: {exc}"
        return res

    def upsert_handoff(self, doc: dict[str, Any]) -> str:
        res = self.inner.upsert_handoff(doc)
        if self.live_repo is not None:
            try:
                self.live_repo.upsert_handoff(doc)
                self.last_live_error = None
            except Exception as exc:
                self.last_live_error = f"{type(exc).__name__}: {exc}"
        return res


class VoiceAgentUIBackend:
    """Stateful UI service delegating all operations to existing Phase 1-4 modules."""

    def __init__(
        self,
        *,
        service_date: str | None = None,
        enable_live_db_mirror: bool = True,
        force_in_memory: bool = False,
        postgres_dsn: str | None = None,
        mongodb_uri: str | None = None,
        mongodb_db: str | None = None,
    ) -> None:
        settings = get_settings()
        self.service_date = service_date or str(settings.target_service_date)
        self.enable_live_db_mirror = enable_live_db_mirror
        self.force_in_memory = force_in_memory or (
            os.getenv("VOICE_AGENT_DATA_MODE", "auto").strip().lower() in {"memory", "in_memory", "mock", "demo"}
        )
        self._postgres_dsn = postgres_dsn or settings.postgres_dsn
        self._mongodb_uri = mongodb_uri or settings.mongodb_uri
        self._mongodb_db = mongodb_db or settings.mongodb_db
        self._lock = threading.Lock()
        self.pg_port_open = False
        self.pg_connected = False
        self.pg_error: str | None = None
        self.mongo_port_open = False
        self.mongo_connected = False
        self.mongo_error: str | None = None
        self.pg_live_active = False
        self.mongo_live_active = False
        self.repository_name = "InMemorySchedulingRepository"
        self.mongo_repository_name = "_InMemoryMongoRepo"
        self.data_mode = "in_memory_mock"
        self.reset()

    def _hydrate_live_events(self, pg_event_repo: PostgresCallEventRepository, mem: _InMemoryEventRepo) -> None:
        for ev in pg_event_repo.list_events():
            key = (ev["call_id"], int(ev["sequence_no"]))
            mem.rows[key] = dict(ev)

    def _hydrate_live_mongo(self, live_repo: MongoLogRepositories, mem: _InMemoryMongoRepo) -> None:
        for doc in live_repo.list_transcripts():
            mem.transcripts[doc["call_id"]] = dict(doc)
        for doc in live_repo.list_extracted_details():
            key = f"{doc['call_id']}:{doc.get('prompt_version', 'v1')}"
            mem.extracted[key] = dict(doc)
        for doc in live_repo.list_decision_logs():
            key = f"{doc['call_id']}:{doc['action']}"
            mem.decisions[key] = dict(doc)
        for doc in live_repo.list_handoffs():
            mem.handoffs[doc["handoff_id"]] = dict(doc)

    def reset(self) -> dict[str, Any]:
        """Connect to live PostgreSQL/MongoDB when available, else use in-memory fallback."""
        with self._lock:
            self.pg_port_open = False
            self.pg_connected = False
            self.pg_error = None
            self.mongo_port_open = False
            self.mongo_connected = False
            self.mongo_error = None

            pg_sched_repo: PostgresSchedulingRepository | None = None
            pg_event_repo: PostgresCallEventRepository | None = None
            live_mongo_repo: MongoLogRepositories | None = None

            mem_events = _InMemoryEventRepo()
            mem_mongo = _InMemoryMongoRepo()

            if self.enable_live_db_mirror and not self.force_in_memory:
                self.pg_port_open = _port_open("127.0.0.1", 5432)
                candidate_pg = PostgresSchedulingRepository(self._postgres_dsn)
                candidate_ev = PostgresCallEventRepository(self._postgres_dsn)
                try:
                    if candidate_pg.ping():
                        pg_sched_repo = candidate_pg
                        pg_event_repo = candidate_ev
                        self.pg_connected = True
                        self._hydrate_live_events(pg_event_repo, mem_events)
                except Exception as exc:
                    self.pg_error = f"{type(exc).__name__}: {exc}"[:240]

                self.mongo_port_open = _port_open("127.0.0.1", 27017)
                candidate_mongo = MongoLogRepositories(self._mongodb_uri, self._mongodb_db)
                try:
                    if candidate_mongo.ping():
                        live_mongo_repo = candidate_mongo
                        self.mongo_connected = True
                        self._hydrate_live_mongo(live_mongo_repo, mem_mongo)
                except Exception as exc:
                    self.mongo_error = f"{type(exc).__name__}: {exc}"[:240]

            self.pg_live_active = self.pg_connected and pg_sched_repo is not None
            self.mongo_live_active = self.mongo_connected and live_mongo_repo is not None

            if self.pg_live_active and pg_sched_repo is not None:
                self.repo: Any = pg_sched_repo
                self.pg_sched_repo: PostgresSchedulingRepository | None = pg_sched_repo
                self.repository_name = "PostgresSchedulingRepository"
            else:
                self.repo = InMemorySchedulingRepository(seed_mock_data=True)
                self.pg_sched_repo = None
                self.repository_name = "InMemorySchedulingRepository"

            self.engine = SchedulingEngine(self.repo)
            self.mongo_repository_name = "MongoLogRepositories" if self.mongo_live_active else "_InMemoryMongoRepo"

            if self.pg_live_active and self.mongo_live_active:
                self.data_mode = "live_postgres_mongo"
            elif self.pg_live_active:
                self.data_mode = "live_postgres_only"
            elif self.force_in_memory or not self.enable_live_db_mirror:
                self.data_mode = "in_memory_mock"
            else:
                self.data_mode = "in_memory_fallback"

            self.event_repo = _HybridEventRepo(mem_events, pg_event_repo)
            self.mongo_repo = _HybridMongoRepo(mem_mongo, live_mongo_repo)

            self.llm_mode = "demo_deterministic"
            extractor: Any = _DemoDeterministicExtractor()
            if not self.force_in_memory:
                env_provider = os.getenv("VOICE_AGENT_LLM_PROVIDER", "").strip().lower()
                has_openai = bool(os.getenv("OPENAI_API_KEY", "").strip())
                has_gemini = bool((os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip())
                selected_provider = env_provider or ("openai" if has_openai else ("gemini" if has_gemini else ""))
                if selected_provider in ("openai", "gemini", "google", "google_genai"):
                    normalized = "gemini" if selected_provider in ("google", "google_genai", "gemini") else "openai"
                    has_key = has_openai if normalized == "openai" else has_gemini
                    if has_key:
                        default_model = "gpt-4o-mini" if normalized == "openai" else "gemini-3.5-flash-lite"
                        chosen_model = os.getenv("VOICE_AGENT_LLM_MODEL", "").strip() or default_model
                        try:
                            extractor = build_langchain_extractor(provider=normalized, model_name=chosen_model)
                            self.llm_mode = f"live:{normalized}/{chosen_model}"
                        except Exception:
                            self.llm_mode = "demo_deterministic"

            previous_cp = getattr(self, "checkpointer", None)
            if previous_cp is not None:
                close_checkpointer(previous_cp)

            cp_pref = os.getenv("VOICE_AGENT_CHECKPOINTER", "auto").strip().lower()
            want_pg_cp = (
                self.pg_live_active
                and not self.force_in_memory
                and cp_pref not in {"memory", "memory_saver", "demo"}
            )
            self.checkpointer_error: str | None = None
            if want_pg_cp:
                try:
                    self.checkpointer = create_checkpointer(
                        use_postgres=True,
                        postgres_dsn=self._postgres_dsn,
                        auto_setup=True,
                    )
                    self.checkpointer_name = "PostgresSaver"
                    self.durable_checkpointing = True
                except Exception as exc:
                    self.checkpointer_error = f"{type(exc).__name__}: {exc}"[:240]
                    self.checkpointer = create_checkpointer(use_postgres=False)
                    self.checkpointer_name = "MemorySaver"
                    self.durable_checkpointing = False
            else:
                self.checkpointer = create_checkpointer(use_postgres=False)
                self.checkpointer_name = "MemorySaver"
                self.durable_checkpointing = False

            self.pipeline = VoiceAgentSystemPipeline(
                scheduling_engine=self.engine,
                call_event_repo=self.event_repo,
                transcript_repo=self.mongo_repo,
                handoff_repo=self.mongo_repo,
                extracted_repo=self.mongo_repo,
                decision_log_repo=self.mongo_repo,
                extractor=extractor,
                checkpointer=self.checkpointer,
            )
            self.active_sessions: dict[str, dict[str, Any]] = {}
            return {"ok": True, "service_date": self.service_date}

    def close(self) -> None:
        """Release any pooled database checkpointer resources cleanly."""
        cp = getattr(self, "checkpointer", None)
        if cp is not None:
            close_checkpointer(cp)

    def get_integration_status(self) -> dict[str, Any]:
        pg_open = _port_open("127.0.0.1", 5432)
        mongo_open = _port_open("127.0.0.1", 27017)
        pg_live_ok = bool(self.pg_connected and self.event_repo.last_live_error is None)
        mongo_live_ok = bool(self.mongo_connected and self.mongo_repo.last_live_error is None)
        langsmith = get_langsmith_config_summary()
        return {
            "service_date": self.service_date,
            "data_mode": self.data_mode,
            "repository_selected": self.repository_name,
            "langsmith": langsmith,
            "slots_per_technician": SLOTS_PER_TECHNICIAN,
            "slot_windows": {k: f"{v[0]}-{v[1]}" for k, v in DAILY_SLOT_WINDOWS.items()},
            "services": [
                {
                    "name": "LangGraph Workflow Engine",
                    "status": "active",
                    "mode": (
                        "real_stategraph_postgres_saver"
                        if self.durable_checkpointing
                        else "real_stategraph_memorysaver"
                    ),
                    "checkpointer": self.checkpointer_name,
                    "durable_checkpointing": self.durable_checkpointing,
                    "error": self.checkpointer_error,
                    "detail": (
                        "Compiled StateGraph with conditional routing, interrupts, and durable PostgreSQL PostgresSaver checkpointer."
                        if self.durable_checkpointing
                        else (
                            f"Compiled StateGraph using MemorySaver fallback ({self.checkpointer_error})."
                            if self.checkpointer_error
                            else "Compiled StateGraph with conditional routing, interrupts, and MemorySaver checkpointer (offline/demo mode)."
                        )
                    ),
                },
                {
                    "name": "Scheduling Engine",
                    "status": "active",
                    "mode": "postgres_repository" if self.pg_connected else "in_memory_mock_repository",
                    "repository": self.repository_name,
                    "live_persistence_operational": pg_live_ok,
                    "fallback_active": not self.pg_connected,
                    "detail": (
                        "Deterministic Python engine backed by live PostgreSQL 16 (PostgresSchedulingRepository)."
                        if self.pg_connected
                        else "Deterministic Python engine using InMemorySchedulingRepository fallback."
                    ),
                },
                {
                    "name": "LLM Extraction",
                    "status": "active" if self.llm_mode.startswith("live:") else "fallback",
                    "mode": self.llm_mode,
                    "detail": (
                        f"Live structured extraction configured ({self.llm_mode})."
                        if self.llm_mode.startswith("live:")
                        else "No live LLM API key configured (OPENAI_API_KEY / GEMINI_API_KEY); using labeled deterministic demo extractor."
                    ),
                },
                {
                    "name": "PostgreSQL (Source of Truth)",
                    "status": "active" if pg_live_ok else ("error" if self.pg_connected and self.event_repo.last_live_error else ("port_open_not_connected" if pg_open else "unavailable")),
                    "mode": "live_postgres_repository" if pg_live_ok else ("in_memory_fallback" if pg_open else "port_closed"),
                    "port_open": pg_open,
                    "connection_ok": self.pg_connected,
                    "repository": self.repository_name,
                    "live_persistence_operational": pg_live_ok,
                    "fallback_active": not self.pg_connected,
                    "error": self.event_repo.last_live_error or self.pg_error,
                    "detail": (
                        f"Connected via SELECT 1 — {self.repository_name} active for bookings, holds, and call_responses."
                        if pg_live_ok
                        else (
                            f"PostgreSQL write error: {self.event_repo.last_live_error}"
                            if self.pg_connected and self.event_repo.last_live_error
                            else (
                                f"Port 5432 open, NOT connected (using InMemorySchedulingRepository). {self.pg_error or ''}".strip()
                                if pg_open
                                else "127.0.0.1:5432 closed. Using InMemorySchedulingRepository fallback."
                            )
                        )
                    ),
                },
                {
                    "name": "MongoDB (Logs & Handoffs)",
                    "status": "active" if mongo_live_ok else ("error" if self.mongo_connected and self.mongo_repo.last_live_error else ("port_open_not_connected" if mongo_open else "unavailable")),
                    "mode": "live_mongo_repository" if mongo_live_ok else ("in_memory_fallback" if mongo_open else "port_closed"),
                    "port_open": mongo_open,
                    "connection_ok": self.mongo_connected,
                    "repository": self.mongo_repository_name,
                    "live_persistence_operational": mongo_live_ok,
                    "fallback_active": not self.mongo_connected,
                    "error": self.mongo_repo.last_live_error or self.mongo_error,
                    "detail": (
                        "Connected via admin ping — MongoLogRepositories persisting and reloading transcripts, extracted_details, decision_logs, and human_handoffs."
                        if mongo_live_ok
                        else (
                            f"MongoDB write error: {self.mongo_repo.last_live_error}"
                            if self.mongo_connected and self.mongo_repo.last_live_error
                            else (
                                f"Port 27017 open, NOT connected (using _InMemoryMongoRepo). {self.mongo_error or ''}".strip()
                                if mongo_open
                                else "127.0.0.1:27017 closed. Using _InMemoryMongoRepo fallback."
                            )
                        )
                    ),
                },
                {
                    "name": "LangSmith Tracing",
                    "status": langsmith["status"],
                    "mode": langsmith["trace_mode"],
                    "configured": langsmith["configured"],
                    "enabled": langsmith["enabled"],
                    "verified": langsmith["verified"],
                    "endpoint": langsmith["endpoint"],
                    "error": langsmith["error"],
                    "last_verified_run_id": langsmith["last_verified_run_id"],
                    "last_verified_url": langsmith["last_verified_url"],
                    "detail": langsmith["detail"],
                },
                {
                    "name": "Voice / Telephony",
                    "status": "text_only_fallback",
                    "mode": "browser_web_speech_optional",
                    "detail": "No real telephony. Browser push-to-talk uses Web Speech API where supported with full text fallback.",
                },
            ],
            "schema_summary": {
                "postgres_tables": [
                    "customers (do_not_call BOOLEAN DEFAULT FALSE)",
                    "technicians (max_daily_slots = 4)",
                    "visits (scheduled/confirmed/held/cancelled/completed)",
                    "schedules (partial unique index on booked/held/in_progress/completed)",
                    "waiting_list (offer_expires_at, offered/promoted/expired/cancelled)",
                    "call_responses (multiple events per call_id)",
                ],
                "mongodb_collections": list(COLLECTION_VALIDATORS.keys()),
            },
            "trace_log": _json_safe(list(reversed(self.pipeline.trace_log[-25:]))),
            "orb_attribution": {
                "reference": "Reactive Orb by vladkolokolnikov",
                "license": "CC BY 4.0",
                "url": "https://app.spline.design/community/file/306ca2a5-d1ab-46ac-a27c-198575c82db0",
                "implementation": "Original real-time WebGL 3D SDF raymarched electric-blue AI core with orbiting gimbal rings, subtle particles, studio lighting, and mouse parallax (offline-safe, zero CDN fetch, Canvas 2D & reduced-motion fallbacks).",
            },
        }

    def get_overview(self, service_date: str | None = None) -> dict[str, Any]:
        target_date = service_date or self.service_date
        techs = self.repo.list_technicians(active_only=True)
        grid = self.engine.build_technician_schedule(target_date)
        all_slots = [s for slots in grid.values() for s in slots]
        customers = self.repo.list_customers()
        visits = list(self.repo.visits.values())
        waiting = self.repo.list_waiting_list(target_date)

        counts = {
            "total_capacity": len(techs) * SLOTS_PER_TECHNICIAN,
            "booked_slots": sum(1 for s in all_slots if s["status"] == "BOOKED"),
            "held_slots": sum(1 for s in all_slots if s["status"] == "HELD"),
            "open_slots": sum(1 for s in all_slots if s["status"] == "OPEN"),
            "completed_slots": sum(1 for s in all_slots if s["status"] == "COMPLETED"),
            "total_visits": len(visits),
            "confirmed_visits": sum(1 for v in visits if v["visit_status"] == "confirmed"),
            "cancelled_visits": sum(1 for v in visits if v["visit_status"] == "cancelled"),
            "waiting_total": len(waiting),
            "waiting_offered": sum(1 for w in waiting if w["waiting_status"] == "offered"),
            "open_handoffs": sum(1 for h in self.mongo_repo.handoffs.values() if h.get("status") == "open"),
            "do_not_call_count": sum(1 for c in customers.values() if c.get("do_not_call")),
            "total_calls_simulated": len(self.mongo_repo.transcripts),
            "total_call_events": len(self.event_repo.rows),
        }
        return {
            "service_date": target_date,
            "menu_prompt": MENU_PROMPT,
            "counts": counts,
            "integration": self.get_integration_status(),
            "recent_decisions": _json_safe(list(reversed(list(self.mongo_repo.decisions.values())[-6:]))),
        }

    def list_visits_view(self) -> dict[str, Any]:
        customers = self.repo.list_customers()
        tech_map = {t["technician_id"]: t["full_name"] for t in self.repo.list_technicians(active_only=False)}
        visits = []
        for v in sorted(self.repo.visits.values(), key=lambda x: x["visit_id"]):
            cust = customers.get(v["customer_id"], {})
            visits.append(
                {
                    **v,
                    "customer_name": cust.get("full_name", v["customer_id"]),
                    "phone_number": cust.get("phone_number"),
                    "preferred_language": cust.get("preferred_language", "en"),
                    "service_zone": cust.get("service_zone"),
                    "address_line": cust.get("address_line"),
                    "do_not_call": bool(cust.get("do_not_call", False)),
                    "technician_name": tech_map.get(v.get("technician_id") or "", "Unassigned"),
                }
            )
        return {
            "visits": _json_safe(visits),
            "schedule_audit": _json_safe(list(reversed(self.repo.schedules))),
        }

    def list_schedules_view(
        self,
        service_date: str | None = None,
        *,
        appliance_type: str | None = None,
        service_zone: str | None = None,
    ) -> dict[str, Any]:
        target_date = service_date or self.service_date
        techs = self.repo.list_technicians(active_only=True)
        grid = self.engine.build_technician_schedule(target_date)
        available = self.engine.get_available_slots(
            target_date,
            appliance_type=appliance_type or None,
            service_zone=service_zone or None,
        )
        return {
            "service_date": target_date,
            "technicians": _json_safe(techs),
            "grid": _json_safe(grid),
            "available_slots": _json_safe(available),
            "slot_windows": {k: f"{v[0]}-{v[1]}" for k, v in DAILY_SLOT_WINDOWS.items()},
        }

    def list_waiting_list_view(self, service_date: str | None = None) -> dict[str, Any]:
        target_date = service_date or self.service_date
        customers = self.repo.list_customers()
        entries = []
        for w in self.repo.list_waiting_list(target_date):
            cust = customers.get(w["customer_id"], {})
            entries.append(
                {
                    **w,
                    "customer_name": cust.get("full_name", w["customer_id"]),
                    "service_zone": cust.get("service_zone"),
                    "preferred_language": cust.get("preferred_language", "en"),
                    "do_not_call": bool(cust.get("do_not_call", False)),
                }
            )
        return {"service_date": target_date, "entries": _json_safe(entries)}

    def list_handoffs_view(self) -> dict[str, Any]:
        return {
            "handoffs": _json_safe(
                list(reversed(list(self.mongo_repo.handoffs.values())))
            )
        }

    def list_faq_kb_view(self) -> dict[str, Any]:
        return {"entries": _json_safe(load_faq_kb())}

    def query_faq(self, query: str, language: str = "en") -> dict[str, Any]:
        return _json_safe(answer_faq_question(query, language=language))

    def start_call(
        self,
        *,
        visit_id: str,
        menu_option: str | None = None,
        raw_transcript: str = "",
        preferred_language: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            call_id = f"CALL-UI-{uuid.uuid4().hex[:6].upper()}"
            thread_id = f"thread-{uuid.uuid4().hex[:8]}"
            res = self.pipeline.execute_customer_call(
                call_id=call_id,
                visit_id=visit_id,
                thread_id=thread_id,
                menu_option=menu_option if menu_option not in {"", None} else None,
                raw_transcript=raw_transcript or "",
                preferred_language=preferred_language or None,
            )
            payload = self._format_call_response(res)
            self.active_sessions[thread_id] = payload
            return payload

    def resume_call(self, *, thread_id: str, resume_value: Any) -> dict[str, Any]:
        with self._lock:
            res = self.pipeline.resume_customer_call(
                thread_id=thread_id,
                resume_value=resume_value,
            )
            payload = self._format_call_response(res)
            self.active_sessions[thread_id] = payload
            return payload

    def _format_call_response(self, res: dict[str, Any]) -> dict[str, Any]:
        state = res.get("state", {})
        tx_doc = self.mongo_repo.transcripts.get(state.get("call_id", ""), {})
        return _json_safe(
            {
                "status": res.get("status"),
                "thread_id": res.get("thread_id"),
                "call_id": state.get("call_id"),
                "visit_id": state.get("visit_id"),
                "customer_id": state.get("customer_id"),
                "current_stage": state.get("current_stage"),
                "call_response_type": state.get("call_response_type"),
                "language_detected": state.get("language_detected") or state.get("preferred_language"),
                "response_message": state.get("response_message"),
                "do_not_call_requested": state.get("do_not_call_requested", False),
                "requires_human_handoff": state.get("requires_human_handoff", False),
                "interrupt": res.get("interrupt"),
                "decision": res.get("decision") or state.get("decision"),
                "alternatives": res.get("alternatives", []),
                "extracted_info": state.get("extracted_info"),
                "safety_flags": state.get("safety_flags"),
                "call_events": state.get("call_events", []),
                "transcript_turns": state.get("transcript_turns", tx_doc.get("turns", [])),
                "audit_log": state.get("audit_log", []),
                "persistence_ok": res.get("persistence_ok"),
                "persistence_error": res.get("persistence_error"),
                "trace": res.get("trace"),
                "llm_mode": self.llm_mode,
            }
        )

    def perform_visit_action(
        self,
        *,
        visit_id: str,
        action: str,
        target_date: str | None = None,
        preferred_slot_code: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if action == "confirm":
                decision = self.engine.confirm_visit(visit_id)
                return _json_safe({"decision": decision, "alternatives": [], "moved": False})
            if action == "cancel":
                decision = self.engine.cancel_and_release_slot(visit_id)
                return _json_safe({"decision": decision, "alternatives": [], "moved": False})
            if action == "reschedule":
                if not preferred_slot_code:
                    raise ValueError("preferred_slot_code is required to reschedule.")
                out = self.engine.reschedule_visit(
                    visit_id,
                    target_date=target_date or self.service_date,
                    preferred_slot_code=preferred_slot_code,  # type: ignore[arg-type]
                )
                return _json_safe(out)
            if action == "do_not_call":
                visit = self.repo.get_visit(visit_id)
                if visit is None:
                    raise KeyError(f"Visit not found: {visit_id}")
                updated = self.repo.mark_customer_do_not_call(visit["customer_id"])
                return _json_safe(
                    {
                        "updated": updated,
                        "customer_id": visit["customer_id"],
                        "reason": f"Marked {visit['customer_id']} as do_not_call=TRUE.",
                    }
                )
            raise ValueError(f"Unsupported visit action: {action}")

    def process_waiting_list(self, service_date: str | None = None, ttl_minutes: int = 30) -> dict[str, Any]:
        with self._lock:
            results = self.engine.process_waiting_list(
                service_date or self.service_date,
                offer_ttl_minutes=ttl_minutes,
            )
            return _json_safe({"results": results})

    def act_on_waiting_list_offer(self, *, waiting_id: str, action: str) -> dict[str, Any]:
        with self._lock:
            if action == "accept":
                dec = self.engine.accept_waiting_list_offer(waiting_id)
                return _json_safe({"decision": dec})
            if action == "decline":
                dec = self.engine.decline_waiting_list_offer(waiting_id)
                return _json_safe({"decision": dec})
            raise ValueError(f"Unsupported waiting-list action '{action}'. Use 'accept' or 'decline'.")

    def expire_offers(self, service_date: str | None = None) -> dict[str, Any]:
        with self._lock:
            future_iso = datetime.now(timezone.utc).replace(year=2099).isoformat()
            decisions = self.engine.expire_stale_offers(
                service_date or self.service_date,
                now_iso=future_iso,
            )
            return _json_safe({"expired_count": len(decisions), "decisions": decisions})

    def resolve_handoff(
        self,
        *,
        handoff_id: str,
        status: str = "resolved",
        resolution_notes: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            if handoff_id not in self.mongo_repo.handoffs:
                raise KeyError(f"Handoff not found: {handoff_id}")
            doc = dict(self.mongo_repo.handoffs[handoff_id])
            doc["status"] = status
            doc["resolution_notes"] = resolution_notes
            doc["resolved_at"] = datetime.now(timezone.utc).isoformat()
            self.mongo_repo.upsert_handoff(doc)
            return _json_safe({"handoff": doc})
