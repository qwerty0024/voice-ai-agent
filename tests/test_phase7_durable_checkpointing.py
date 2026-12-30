"""Phase 7 integration tests: Durable LangGraph PostgreSQL checkpointing.

Verifies that interrupted workflows (clarification and safety handoff) persist in
PostgreSQL, survive complete backend shutdown/recreation, resume cleanly with
`Command(resume=...)`, isolate concurrent threads, and fall back honestly to
`MemorySaver` in explicit offline/demo mode.
"""

from __future__ import annotations

import concurrent.futures
import sys
import unittest
import uuid
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_agent.config import get_settings
from voice_agent.db.postgres.init_checkpoints import CHECKPOINT_TABLES, init_checkpoint_tables
from voice_agent.integration import VoiceAgentSystemPipeline
from voice_agent.models import (
    CustomerIntent,
    CustomerIntentResult,
    ExtractedCustomerInfo,
    SafetyFlags,
    SafetyFlagType,
    SafetySeverity,
)
from voice_agent.scheduling import InMemorySchedulingRepository, SchedulingEngine
from voice_agent.workflow.graph import close_checkpointer, create_checkpointer


def _pg_ready() -> tuple[bool, str]:
    try:
        tables = init_checkpoint_tables()
        if set(CHECKPOINT_TABLES).issubset(set(tables)):
            return True, ""
        return False, f"Missing tables: {set(CHECKPOINT_TABLES) - set(tables)}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


_PG_OK, _PG_REASON = _pg_ready()


class _ScriptedLLM:
    def __init__(self, responses: list[ExtractedCustomerInfo]) -> None:
        self._responses = list(responses)

    def invoke(self, _messages):
        if not self._responses:
            raise RuntimeError("No scripted LLM response left")
        return self._responses.pop(0)


class _MemEventRepo:
    def __init__(self) -> None:
        self.rows: dict[tuple[str, int], dict] = {}

    def save_event(self, ev: dict) -> None:
        self.save_events([ev])

    def save_events(self, events: list[dict]) -> int:
        for ev in events:
            self.rows[(ev["call_id"], int(ev["sequence_no"]))] = dict(ev)
        return len(events)


class _MemMongoRepo:
    def __init__(self) -> None:
        self.transcripts: dict[str, dict] = {}
        self.extracted: dict[str, dict] = {}
        self.decisions: dict[str, dict] = {}
        self.handoffs: dict[str, dict] = {}

    def upsert_transcript(self, doc: dict) -> str:
        self.transcripts[doc["call_id"]] = dict(doc)
        return doc["call_id"]

    def upsert_extracted_details(self, doc: dict) -> str:
        key = f"{doc['call_id']}:{doc.get('prompt_version', 'v1')}"
        self.extracted[key] = dict(doc)
        return key

    def upsert_decision_log(self, doc: dict) -> str:
        key = f"{doc['call_id']}:{doc['action']}"
        self.decisions[key] = dict(doc)
        return key

    def upsert_handoff(self, doc: dict) -> str:
        self.handoffs[doc["handoff_id"]] = dict(doc)
        return doc["handoff_id"]


def _cleanup_threads(dsn: str, thread_ids: list[str]) -> None:
    import psycopg

    if not thread_ids:
        return
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            for tbl in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                cur.execute(f"DELETE FROM {tbl} WHERE thread_id = ANY(%s)", (thread_ids,))
        conn.commit()


class TestOfflineMemorySaverFallback(unittest.TestCase):
    """Always runs: verifies explicit offline/demo mode still uses MemorySaver."""

    def test_explicit_offline_mode_uses_memory_saver(self) -> None:
        from voice_agent.ui import VoiceAgentUIBackend

        backend = VoiceAgentUIBackend(force_in_memory=True)
        try:
            st = backend.get_integration_status()
            lg = {s["name"]: s for s in st["services"]}["LangGraph Workflow Engine"]
            self.assertEqual(lg["checkpointer"], "MemorySaver")
            self.assertFalse(lg["durable_checkpointing"])
            self.assertEqual(lg["mode"], "real_stategraph_memorysaver")
        finally:
            backend.close()


@unittest.skipUnless(_PG_OK, f"PostgreSQL checkpointer unavailable: {_PG_REASON}")
class TestDurablePostgresCheckpointing(unittest.TestCase):
    """Live PostgreSQL 16 tests for LangGraph PostgresSaver."""

    def setUp(self) -> None:
        self.dsn = get_settings().postgres_dsn
        self._created_threads: list[str] = []

    def tearDown(self) -> None:
        _cleanup_threads(self.dsn, self._created_threads)

    def _new_pipeline(self, llm_responses: list[ExtractedCustomerInfo]) -> tuple[VoiceAgentSystemPipeline, object]:
        cp = create_checkpointer(use_postgres=True, postgres_dsn=self.dsn, auto_setup=True)
        repo = InMemorySchedulingRepository(seed_mock_data=True)
        engine = SchedulingEngine(repo)
        pipeline = VoiceAgentSystemPipeline(
            scheduling_engine=engine,
            call_event_repo=_MemEventRepo(),
            transcript_repo=_MemMongoRepo(),
            handoff_repo=_MemMongoRepo(),
            extracted_repo=_MemMongoRepo(),
            decision_log_repo=_MemMongoRepo(),
            extractor=_ScriptedLLM(llm_responses),
            checkpointer=cp,
        )
        return pipeline, cp

    def test_checkpoint_tables_initialized_idempotently(self) -> None:
        tables = init_checkpoint_tables(self.dsn)
        for required in CHECKPOINT_TABLES:
            self.assertIn(required, tables)

    def test_clarification_interrupt_survives_restart_and_preserves_state(self) -> None:
        thread_id = f"p7-clarify-{uuid.uuid4().hex[:8]}"
        call_id = f"CALL-P7-{uuid.uuid4().hex[:6].upper()}"
        self._created_threads.append(thread_id)

        # Process 1: start call -> vague time triggers interrupt() -> close checkpointer
        p1, cp1 = self._new_pipeline(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.RESCHEDULE, confidence=0.92),
                    preferred_time_text="after lunch maybe",
                    is_vague_time=True,
                    raw_summary_en="Customer gave vague time.",
                    extraction_confidence=0.92,
                )
            ]
        )
        try:
            paused = p1.execute_customer_call(
                call_id=call_id,
                visit_id="VISIT-001",
                thread_id=thread_id,
                raw_transcript="Come sometime after lunch, maybe",
            )
            self.assertEqual(paused["status"], "paused")
            self.assertEqual(paused["interrupt"]["type"], "clarification")
        finally:
            close_checkpointer(cp1)

        # Process 2 (simulated full restart): fresh pipeline & checkpointer, empty _thread_context
        p2, cp2 = self._new_pipeline(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.CANCEL, confidence=0.97),
                    raw_summary_en="Customer changed mind and cancelled.",
                    extraction_confidence=0.97,
                )
            ]
        )
        try:
            resumed = p2.resume_customer_call(
                thread_id=thread_id,
                resume_value="Actually, I will not be home, please cancel.",
            )
            self.assertEqual(resumed["status"], "completed")
            self.assertEqual(resumed["state"]["call_id"], call_id)
            self.assertEqual(resumed["state"]["visit_id"], "VISIT-001")
            self.assertEqual(resumed["state"]["customer_id"], "CUST-001")
            self.assertEqual(resumed["decision"].action.value, "cancel_and_release_slot")
            # Original turn + resumed turn preserved across restart
            turn_texts = [t["text"] for t in resumed["state"]["transcript_turns"]]
            self.assertTrue(any("after lunch" in txt for txt in turn_texts))
            self.assertTrue(any("will not be home" in txt for txt in turn_texts))
        finally:
            close_checkpointer(cp2)

    def test_safety_handoff_interrupt_survives_restart(self) -> None:
        thread_id = f"p7-safety-{uuid.uuid4().hex[:8]}"
        call_id = f"CALL-P7S-{uuid.uuid4().hex[:6].upper()}"
        self._created_threads.append(thread_id)

        p1, cp1 = self._new_pipeline(
            [
                ExtractedCustomerInfo(
                    language_detected="hi",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.SAFETY_EMERGENCY, confidence=0.99),
                    safety_flags=SafetyFlags(
                        has_safety_risk=True,
                        flags=[SafetyFlagType.BURNING_SMELL],
                        severity=SafetySeverity.CRITICAL,
                        evidence_snippets=["जलने की बदबू"],
                        immediate_action_required=True,
                    ),
                    raw_summary_en="Customer reported burning smell.",
                    extraction_confidence=0.99,
                )
            ]
        )
        try:
            paused = p1.execute_customer_call(
                call_id=call_id,
                visit_id="VISIT-002",
                thread_id=thread_id,
                raw_transcript="AC से जलने की बदबू आ रही है",
            )
            self.assertEqual(paused["status"], "paused")
            self.assertEqual(paused["interrupt"]["handoff"]["reason_code"], "safety_hazard")
        finally:
            close_checkpointer(cp1)

        p2, cp2 = self._new_pipeline([])
        try:
            resumed = p2.resume_customer_call(
                thread_id=thread_id,
                resume_value={"resolution_notes": "Safety team contacted customer."},
            )
            self.assertEqual(resumed["status"], "completed")
            self.assertEqual(resumed["state"]["call_id"], call_id)
            self.assertEqual(resumed["state"]["visit_id"], "VISIT-002")
            self.assertEqual(resumed["state"]["current_stage"], "escalated")
            self.assertEqual(resumed["state"]["handoff_record"]["status"], "resolved")
        finally:
            close_checkpointer(cp2)

    def test_concurrent_threads_remain_isolated(self) -> None:
        t1 = f"p7-conc-a-{uuid.uuid4().hex[:8]}"
        t2 = f"p7-conc-b-{uuid.uuid4().hex[:8]}"
        c1 = f"CALL-CA-{uuid.uuid4().hex[:5].upper()}"
        c2 = f"CALL-CB-{uuid.uuid4().hex[:5].upper()}"
        self._created_threads.extend([t1, t2])

        cp = create_checkpointer(use_postgres=True, postgres_dsn=self.dsn, auto_setup=True)
        try:
            def _run_pair(thread_id: str, call_id: str, visit_id: str, first_text: str, second_intent: CustomerIntent):
                repo = InMemorySchedulingRepository(seed_mock_data=True)
                p = VoiceAgentSystemPipeline(
                    scheduling_engine=SchedulingEngine(repo),
                    call_event_repo=_MemEventRepo(),
                    transcript_repo=_MemMongoRepo(),
                    extractor=_ScriptedLLM(
                        [
                            ExtractedCustomerInfo(
                                language_detected="en",
                                intent_result=CustomerIntentResult(intent=CustomerIntent.RESCHEDULE, confidence=0.9),
                                is_vague_time=True,
                                raw_summary_en=first_text,
                                extraction_confidence=0.9,
                            ),
                            ExtractedCustomerInfo(
                                language_detected="en",
                                intent_result=CustomerIntentResult(intent=second_intent, confidence=0.96),
                                raw_summary_en=f"Resolved {second_intent.value}",
                                extraction_confidence=0.96,
                            ),
                        ]
                    ),
                    checkpointer=cp,
                )
                paused = p.execute_customer_call(
                    call_id=call_id,
                    visit_id=visit_id,
                    thread_id=thread_id,
                    raw_transcript=first_text,
                )
                self.assertEqual(paused["status"], "paused")
                return p.resume_customer_call(thread_id=thread_id, resume_value=f"Final for {call_id}")

            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_run_pair, t1, c1, "VISIT-001", "maybe later A", CustomerIntent.CONFIRM)
                f2 = pool.submit(_run_pair, t2, c2, "VISIT-003", "maybe later B", CustomerIntent.CANCEL)
                r1, r2 = f1.result(), f2.result()

            self.assertEqual(r1["state"]["call_id"], c1)
            self.assertEqual(r1["state"]["visit_id"], "VISIT-001")
            self.assertEqual(r1["decision"].action.value, "confirm_appointment")

            self.assertEqual(r2["state"]["call_id"], c2)
            self.assertEqual(r2["state"]["visit_id"], "VISIT-003")
            self.assertEqual(r2["decision"].action.value, "cancel_and_release_slot")
        finally:
            close_checkpointer(cp)


if __name__ == "__main__":
    unittest.main()
