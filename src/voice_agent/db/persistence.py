"""Idempotent persistence interfaces for Phase 2 events, transcripts, extractions, and handoffs.

Important:
- PostgreSQL remains the source of truth for bookings and `call_responses`.
- MongoDB stores `transcripts`, `extracted_details`, and `human_handoffs`.
- Do NOT claim live database persistence is verified until tested against running
  PostgreSQL and MongoDB instances.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Protocol

from voice_agent.config import get_settings
from voice_agent.db.mongodb.collections import (
    DECISION_LOGS_COLLECTION,
    EXTRACTED_DETAILS_COLLECTION,
    HUMAN_HANDOFFS_COLLECTION,
    TRANSCRIPTS_COLLECTION,
)


class CallEventRepository(Protocol):
    """Persist structured calling workflow events into PostgreSQL `call_responses`."""

    def save_event(self, event: dict[str, Any]) -> None:
        ...

    def save_events(self, events: list[dict[str, Any]]) -> int:
        ...


class TranscriptRepository(Protocol):
    """Persist conversation transcripts into MongoDB `transcripts`."""

    def upsert_transcript(self, doc: dict[str, Any]) -> str:
        ...


class ExtractedDetailsRepository(Protocol):
    """Persist structured LLM extractions into MongoDB `extracted_details`."""

    def upsert_extracted_details(self, doc: dict[str, Any]) -> str:
        ...


class HumanHandoffRepository(Protocol):
    """Persist human escalation tickets into MongoDB `human_handoffs`."""

    def upsert_handoff(self, doc: dict[str, Any]) -> str:
        ...


class DecisionLogRepository(Protocol):
    """Persist scheduling/routing decision audit logs into MongoDB `decision_logs`."""

    def upsert_decision_log(self, doc: dict[str, Any]) -> str:
        ...


def _ensure_utc_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return datetime.now(timezone.utc)


class PostgresCallEventRepository:
    """Idempotent PostgreSQL repository for `call_responses` (lazy-imports `psycopg`)."""

    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn or get_settings().postgres_dsn

    def ping(self) -> bool:
        import psycopg

        with psycopg.connect(self.dsn, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                row = cur.fetchone()
                return bool(row and row[0] == 1)

    def list_events(self) -> list[dict[str, Any]]:
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT call_id, sequence_no, visit_id, customer_id, menu_option,
                           response_type, language_detected, transcript_mongo_id, recorded_at
                    FROM call_responses
                    ORDER BY recorded_at, call_id, sequence_no
                    """
                )
                rows = cur.fetchall()
        return [
            {
                "call_id": r[0],
                "sequence_no": int(r[1]),
                "visit_id": r[2],
                "customer_id": r[3],
                "menu_option": r[4],
                "response_type": r[5],
                "language_detected": r[6],
                "transcript_mongo_id": r[7],
                "recorded_at": r[8].isoformat() if r[8] else None,
            }
            for r in rows
        ]

    def save_event(self, event: dict[str, Any]) -> None:
        self.save_events([event])

    def save_events(self, events: list[dict[str, Any]]) -> int:
        if not events:
            return 0
        import psycopg

        inserted = 0
        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                for event in events:
                    # Idempotent guard: avoid duplicating the same (call_id, sequence_no) on retry.
                    cur.execute(
                        """
                        INSERT INTO call_responses (
                            call_id, sequence_no, visit_id, customer_id, menu_option,
                            response_type, language_detected, transcript_mongo_id, recorded_at
                        )
                        SELECT %s, %s, %s, %s, %s, %s, %s, %s, %s
                        WHERE NOT EXISTS (
                            SELECT 1 FROM call_responses
                            WHERE call_id = %s AND sequence_no = %s
                        )
                        """,
                        (
                            event["call_id"],
                            int(event["sequence_no"]),
                            event["visit_id"],
                            event["customer_id"],
                            event.get("menu_option"),
                            event["response_type"],
                            event.get("language_detected"),
                            event.get("transcript_mongo_id"),
                            _ensure_utc_datetime(event.get("recorded_at")),
                            event["call_id"],
                            int(event["sequence_no"]),
                        ),
                    )
                    inserted += cur.rowcount or 0
            conn.commit()
        return inserted


class MongoLogRepositories:
    """Idempotent MongoDB repositories for transcripts, extracted details, and handoffs."""

    def __init__(self, uri: str | None = None, db_name: str | None = None) -> None:
        settings = get_settings()
        self.uri = uri or settings.mongodb_uri
        self.db_name = db_name or settings.mongodb_db

    def _get_client(self) -> Any:
        from pymongo import MongoClient

        return MongoClient(self.uri, serverSelectionTimeoutMS=3000)

    def ping(self) -> bool:
        client = self._get_client()
        try:
            res = client.admin.command("ping")
            return bool(res.get("ok") == 1)
        finally:
            client.close()

    def get_transcript(self, call_id: str) -> dict[str, Any] | None:
        client = self._get_client()
        try:
            doc = client[self.db_name][TRANSCRIPTS_COLLECTION].find_one(
                {"call_id": call_id}, {"_id": 0}
            )
            return dict(doc) if doc else None
        finally:
            client.close()

    def list_transcripts(self) -> list[dict[str, Any]]:
        client = self._get_client()
        try:
            docs = list(
                client[self.db_name][TRANSCRIPTS_COLLECTION]
                .find({}, {"_id": 0})
                .sort("created_at", 1)
            )
            return [dict(d) for d in docs]
        finally:
            client.close()

    def list_extracted_details(self) -> list[dict[str, Any]]:
        client = self._get_client()
        try:
            docs = list(
                client[self.db_name][EXTRACTED_DETAILS_COLLECTION]
                .find({}, {"_id": 0})
                .sort("created_at", 1)
            )
            return [dict(d) for d in docs]
        finally:
            client.close()

    def list_decision_logs(self) -> list[dict[str, Any]]:
        client = self._get_client()
        try:
            docs = list(
                client[self.db_name][DECISION_LOGS_COLLECTION]
                .find({}, {"_id": 0})
                .sort("created_at", 1)
            )
            return [dict(d) for d in docs]
        finally:
            client.close()

    def list_handoffs(self) -> list[dict[str, Any]]:
        client = self._get_client()
        try:
            docs = list(
                client[self.db_name][HUMAN_HANDOFFS_COLLECTION]
                .find({}, {"_id": 0})
                .sort("created_at", 1)
            )
            return [dict(d) for d in docs]
        finally:
            client.close()

    def get_handoff(self, handoff_id: str) -> dict[str, Any] | None:
        client = self._get_client()
        try:
            doc = client[self.db_name][HUMAN_HANDOFFS_COLLECTION].find_one(
                {"handoff_id": handoff_id}, {"_id": 0}
            )
            return dict(doc) if doc else None
        finally:
            client.close()

    def upsert_transcript(self, doc: dict[str, Any]) -> str:
        payload = {**doc, "created_at": _ensure_utc_datetime(doc.get("created_at"))}
        client = self._get_client()
        try:
            col = client[self.db_name][TRANSCRIPTS_COLLECTION]
            col.update_one(
                {"call_id": payload["call_id"]},
                {"$set": payload},
                upsert=True,
            )
            return str(payload["call_id"])
        finally:
            client.close()

    def upsert_extracted_details(self, doc: dict[str, Any]) -> str:
        payload = {**doc, "created_at": _ensure_utc_datetime(doc.get("created_at"))}
        prompt_version = payload.get("prompt_version", "v1")
        client = self._get_client()
        try:
            col = client[self.db_name][EXTRACTED_DETAILS_COLLECTION]
            col.update_one(
                {"call_id": payload["call_id"], "prompt_version": prompt_version},
                {"$set": payload},
                upsert=True,
            )
            return f"{payload['call_id']}:{prompt_version}"
        finally:
            client.close()

    def upsert_handoff(self, doc: dict[str, Any]) -> str:
        payload = {
            **doc,
            "created_at": _ensure_utc_datetime(doc.get("created_at")),
            "resolved_at": (
                _ensure_utc_datetime(doc["resolved_at"])
                if doc.get("resolved_at") is not None
                else None
            ),
        }
        client = self._get_client()
        try:
            col = client[self.db_name][HUMAN_HANDOFFS_COLLECTION]
            col.update_one(
                {"handoff_id": payload["handoff_id"]},
                {"$set": payload},
                upsert=True,
            )
            return str(payload["handoff_id"])
        finally:
            client.close()

    def upsert_decision_log(self, doc: dict[str, Any]) -> str:
        payload = {**doc, "created_at": _ensure_utc_datetime(doc.get("created_at"))}
        decision_key = payload.get("decision_id") or f"{payload['call_id']}:{payload['action']}"
        client = self._get_client()
        try:
            col = client[self.db_name][DECISION_LOGS_COLLECTION]
            col.update_one(
                {"call_id": payload["call_id"], "action": payload["action"]},
                {"$set": payload},
                upsert=True,
            )
            return str(decision_key)
        finally:
            client.close()


def persist_workflow_artifacts(
    state: dict[str, Any],
    *,
    call_event_repo: CallEventRepository,
    transcript_repo: TranscriptRepository,
    handoff_repo: HumanHandoffRepository | None = None,
    extracted_repo: ExtractedDetailsRepository | None = None,
    decision_log_repo: DecisionLogRepository | None = None,
    transcript_doc: dict[str, Any] | None = None,
    extracted_doc: dict[str, Any] | None = None,
    decision_doc: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Coordinate idempotent persistence across PostgreSQL and MongoDB interfaces."""
    events_saved = call_event_repo.save_events(list(state.get("call_events", [])))

    tx_id = None
    if transcript_doc is not None:
        tx_id = transcript_repo.upsert_transcript(transcript_doc)

    extracted_id = None
    if extracted_doc is not None and extracted_repo is not None:
        extracted_id = extracted_repo.upsert_extracted_details(extracted_doc)

    handoff_id = None
    handoff_record = state.get("handoff_record")
    if handoff_record is not None and handoff_repo is not None:
        handoff_id = handoff_repo.upsert_handoff(handoff_record)

    decision_id = None
    if decision_doc is not None and decision_log_repo is not None:
        decision_id = decision_log_repo.upsert_decision_log(decision_doc)

    return {
        "events_saved": events_saved,
        "transcript_id": tx_id,
        "extracted_id": extracted_id,
        "handoff_id": handoff_id,
        "decision_id": decision_id,
    }
