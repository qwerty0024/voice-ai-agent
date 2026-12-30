"""Phase 4 end-to-end tests: real LangGraph + SchedulingEngine + Persistence + Tracing.

NOTE:
- Uses REAL compiled LangGraph (`build_workflow_graph` + `MemorySaver` + `Command(resume=...)`).
- Uses REAL `SchedulingEngine` (`InMemorySchedulingRepository` — NOT live PostgreSQL).
- Uses in-memory persistence test doubles (NOT live PostgreSQL / MongoDB).
- Uses deterministic scripted fake LLM (no live OpenAI API calls).
- Live PostgreSQL, MongoDB, and remote LangSmith tests are cleanly separated in
  `tests/test_phase4_live_services.py`.
"""

from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_agent.integration import VoiceAgentSystemPipeline
from voice_agent.models import (
    ApplianceDetails,
    ApplianceType,
    CustomerIntent,
    CustomerIntentResult,
    DecisionAction,
    EscalationReason,
    ExtractedCustomerInfo,
    SafetyFlags,
    SafetyFlagType,
    SafetySeverity,
)
from voice_agent.observability import get_langsmith_config_summary
from voice_agent.scheduling import InMemorySchedulingRepository, SchedulingEngine


class _ScriptedLLM:
    def __init__(self, responses: list[ExtractedCustomerInfo | Exception]) -> None:
        self._responses = list(responses)

    def invoke(self, _messages: Any) -> ExtractedCustomerInfo:
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _MockEventRepo:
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


class _MockMongoRepo:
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


class TestPhase4EndToEndWorkflows(unittest.TestCase):
    """All 9 end-to-end workflows + LangSmith trace success/failure recovery."""

    def _make_pipeline(self, llm_responses: list[ExtractedCustomerInfo | Exception] | None = None):
        repo = InMemorySchedulingRepository(seed_mock_data=True)
        engine = SchedulingEngine(repo)
        events = _MockEventRepo()
        mongo = _MockMongoRepo()
        pipeline = VoiceAgentSystemPipeline(
            scheduling_engine=engine,
            call_event_repo=events,
            transcript_repo=mongo,
            handoff_repo=mongo,
            extracted_repo=mongo,
            decision_log_repo=mongo,
            extractor=_ScriptedLLM(llm_responses or []),
        )
        return pipeline, repo, events, mongo

    # 1. Customer confirms and provides appliance details
    def test_e2e_1_confirm_with_appliance_details(self) -> None:
        pipeline, repo, events, mongo = self._make_pipeline(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.CONFIRM, confidence=0.97),
                    appliance_details=ApplianceDetails(
                        appliance_type=ApplianceType.AC,
                        issue_description="Blowing warm air",
                    ),
                    landmark="Near Green Park Metro",
                    preferred_slot_code="SLOT_1",
                    raw_summary_en="Confirmed AC visit near Green Park Metro.",
                    extraction_confidence=0.97,
                )
            ]
        )
        paused = pipeline.execute_customer_call(
            call_id="E2E-1",
            visit_id="VISIT-001",
            thread_id="e2e-1",
            menu_option="1",
        )
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["trace"]["status"], "success")

        final = pipeline.resume_customer_call(
            thread_id="e2e-1",
            resume_value="AC blowing warm air, near Green Park Metro, 9-11 am works.",
        )
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["decision"].action, DecisionAction.CONFIRM_APPOINTMENT)
        self.assertEqual(repo.get_visit("VISIT-001")["visit_status"], "confirmed")
        # Idempotent persistence: exactly 1 transcript, 1 extracted doc, 1 event, 1 decision
        self.assertEqual(len(mongo.transcripts), 1)
        self.assertEqual(len(mongo.extracted), 1)
        self.assertEqual(len(events.rows), 1)
        self.assertEqual(len(mongo.decisions), 1)

    # 2. Customer cancels and releases appointment
    def test_e2e_2_cancel_and_release_appointment(self) -> None:
        pipeline, repo, events, mongo = self._make_pipeline()
        final = pipeline.execute_customer_call(
            call_id="E2E-2",
            visit_id="VISIT-001",
            thread_id="e2e-2",
            menu_option="2",
        )
        self.assertEqual(final["decision"].action, DecisionAction.CANCEL_AND_RELEASE_SLOT)
        self.assertEqual(repo.get_visit("VISIT-001")["visit_status"], "cancelled")
        released = [s for s in repo.schedules if s["visit_id"] == "VISIT-001"]
        self.assertEqual(released[0]["schedule_status"], "released")
        self.assertIsNotNone(released[0]["released_at"])
        self.assertEqual(len(events.rows), 1)
        self.assertEqual(len(mongo.decisions), 1)

    # 3. Customer reschedules successfully
    def test_e2e_3_reschedule_successfully(self) -> None:
        # VISIT-005 (Washing Machine, South, TECH-002 SLOT_1) -> TECH-002 SLOT_4 (open)
        pipeline, repo, _events, _mongo = self._make_pipeline(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.RESCHEDULE, confidence=0.96),
                    preferred_date=date(2026, 12, 30),
                    preferred_slot_code="SLOT_4",
                    preferred_time_text="5 to 7 pm",
                    raw_summary_en="Reschedule to SLOT_4.",
                    extraction_confidence=0.96,
                )
            ]
        )
        paused = pipeline.execute_customer_call(
            call_id="E2E-3",
            visit_id="VISIT-005",
            thread_id="e2e-3",
            menu_option="3",
        )
        self.assertEqual(paused["status"], "paused")
        final = pipeline.resume_customer_call(
            thread_id="e2e-3",
            resume_value="Move to SLOT_4 (5 to 7 pm) today please",
        )
        self.assertTrue(final["moved"])
        self.assertEqual(final["decision"].action, DecisionAction.RESCHEDULE_APPOINTMENT)
        self.assertEqual(repo.get_visit("VISIT-005")["slot_code"], "SLOT_4")

    # 4. Customer requests unavailable slot (keeps original + returns alternatives)
    def test_e2e_4_request_unavailable_slot(self) -> None:
        pipeline, repo, _events, _mongo = self._make_pipeline(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.RESCHEDULE, confidence=0.95),
                    preferred_date=date(2026, 12, 30),
                    preferred_slot_code="SLOT_2",
                    raw_summary_en="Requested full SLOT_2.",
                    extraction_confidence=0.95,
                )
            ]
        )
        final = pipeline.execute_customer_call(
            call_id="E2E-4",
            visit_id="VISIT-005",
            thread_id="e2e-4",
            raw_transcript="Please move my appointment to SLOT_2",
        )
        self.assertFalse(final["moved"])
        self.assertEqual(final["decision"].action, DecisionAction.REQUEST_CLARIFICATION)
        self.assertEqual(len(final["alternatives"]), 1)
        self.assertEqual(final["alternatives"][0]["slot_code"], "SLOT_4")
        # Original booking untouched
        self.assertEqual(repo.get_visit("VISIT-005")["slot_code"], "SLOT_1")

    # 5. Waiting-list customer receives and accepts an offer
    def test_e2e_5_waiting_list_offer_accepted(self) -> None:
        pipeline, repo, _events, mongo = self._make_pipeline()
        out = pipeline.run_waiting_list_offer_cycle(
            service_date="2026-12-30",
            waiting_id="WAIT-001",
            customer_action="accept",
            offer_time_iso="2026-12-29T10:00:00+00:00",
            response_time_iso="2026-12-29T10:10:00+00:00",
        )
        self.assertEqual(out["status"], "promoted")
        self.assertEqual(out["decision"].action, DecisionAction.PROMOTE_WAITING_LIST)
        self.assertEqual(repo.get_waiting_entry("WAIT-001")["waiting_status"], "promoted")
        self.assertEqual(len(mongo.decisions), 1)

    # 6. Waiting-list offer expires (hold released + history preserved)
    def test_e2e_6_waiting_list_offer_expires(self) -> None:
        pipeline, repo, _events, _mongo = self._make_pipeline()
        out = pipeline.run_waiting_list_offer_cycle(
            service_date="2026-12-30",
            waiting_id="WAIT-001",
            customer_action="accept",
            offer_ttl_minutes=30,
            offer_time_iso="2026-12-29T10:00:00+00:00",
            response_time_iso="2026-12-29T10:45:00+00:00",
        )
        self.assertEqual(out["status"], "expired")
        self.assertEqual(out["decision"].action, DecisionAction.NO_ACTION)
        released = [s for s in repo.schedules if s["schedule_status"] == "released"]
        self.assertEqual(len(released), 1)
        self.assertIsNotNone(released[0]["released_at"])

    # 7. Customer reports burning smell (blocks scheduling + creates human handoff)
    def test_e2e_7_burning_smell_escalates_and_persists_handoff(self) -> None:
        pipeline, repo, _events, mongo = self._make_pipeline(
            [
                ExtractedCustomerInfo(
                    language_detected="hi",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.RESCHEDULE, confidence=0.93),
                    safety_flags=SafetyFlags(
                        flags=[SafetyFlagType.BURNING_SMELL],
                        severity=SafetySeverity.CRITICAL,
                    ),
                    raw_summary_en="AC burning smell emergency.",
                    extraction_confidence=0.93,
                )
            ]
        )
        paused = pipeline.execute_customer_call(
            call_id="E2E-7",
            visit_id="VISIT-001",
            thread_id="e2e-7",
            raw_transcript="AC से जलने की बदबू आ रही है",
        )
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["interrupt"]["handoff"]["severity"], "critical")
        self.assertEqual(len(mongo.handoffs), 1)
        # Original booking NOT modified by ordinary scheduling
        self.assertEqual(repo.get_visit("VISIT-001")["visit_status"], "scheduled")

    # 8. Customer requests no further calls (persisted + blocks future automated calls)
    def test_e2e_8_do_not_call_persisted_and_blocks_future_call(self) -> None:
        pipeline, repo, events, _mongo = self._make_pipeline(
            [
                ExtractedCustomerInfo(
                    language_detected="hinglish",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.DO_NOT_CALL, confidence=0.99),
                    raw_summary_en="Customer opted out of automated calls.",
                    extraction_confidence=0.99,
                )
            ]
        )
        final = pipeline.execute_customer_call(
            call_id="E2E-8A",
            visit_id="VISIT-001",
            thread_id="e2e-8a",
            raw_transcript="Call mat karo, do not call again",
        )
        self.assertEqual(final["decision"].action, DecisionAction.MARK_DO_NOT_CALL)
        self.assertTrue(repo.list_customers()["CUST-001"]["do_not_call"])

        # Future automated call is immediately blocked
        blocked = pipeline.execute_customer_call(
            call_id="E2E-8B",
            visit_id="VISIT-001",
            thread_id="e2e-8b",
            menu_option="1",
        )
        self.assertEqual(blocked["state"]["current_stage"], "do_not_call_blocked")
        self.assertEqual(blocked["decision"].action, DecisionAction.NO_ACTION)
        # No new call event logged for the blocked call
        e2e_8b_events = [e for e in events.rows.values() if e["call_id"] == "E2E-8B"]
        self.assertEqual(e2e_8b_events, [])

    # 9. Customer asks unsupported repair-cost question
    def test_e2e_9_unsupported_repair_cost_escalates(self) -> None:
        pipeline, _repo, _events, mongo = self._make_pipeline(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.FAQ_QUESTION, confidence=0.94),
                    faq_question="How much will the repair cost?",
                    raw_summary_en="Asked exact repair cost.",
                    extraction_confidence=0.94,
                )
            ]
        )
        paused = pipeline.execute_customer_call(
            call_id="E2E-9",
            visit_id="VISIT-001",
            thread_id="e2e-9",
            raw_transcript="How much will the repair cost?",
        )
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["interrupt"]["type"], "human_handoff")
        self.assertEqual(len(mongo.handoffs), 1)
        self.assertEqual(
            paused["state"]["decision"].action,
            DecisionAction.ESCALATE_TO_HUMAN,
        )

    # LangSmith trace success + intentional failure + safe recovery
    def test_tracing_records_success_and_intentional_failure_recovery(self) -> None:
        summary = get_langsmith_config_summary()
        self.assertIn("api_key_configured", summary)
        self.assertNotIn("api_key", summary)  # Never expose secret value

        pipeline, _repo, _events, _mongo = self._make_pipeline(
            [RuntimeError("Intentional simulated LLM failure for LangSmith trace test")]
        )
        # Success trace
        pipeline.execute_customer_call(
            call_id="TRACE-OK",
            visit_id="VISIT-001",
            thread_id="trace-ok",
            menu_option="2",
        )
        # Failed trace -> recovered safely into human escalation
        failed = pipeline.execute_customer_call(
            call_id="TRACE-FAIL",
            visit_id="VISIT-002",
            thread_id="trace-fail",
            raw_transcript="Trigger intentional LLM failure",
        )
        self.assertEqual(failed["trace"]["status"], "error")
        self.assertTrue(failed["trace"]["recovered"])
        self.assertEqual(failed["trace"]["error_type"], "RuntimeError")
        self.assertEqual(failed["decision"].escalation_reason, EscalationReason.SYSTEM_ERROR)

        statuses = [t["status"] for t in pipeline.trace_log]
        self.assertEqual(statuses, ["success", "error"])
        # Explicitly distinguish local structured logs from active remote LangSmith traces
        expected_mode = (
            "remote_langsmith" if summary["remote_upload_active"] else "local_structured_log"
        )
        self.assertTrue(
            all(t["trace_mode"] == expected_mode for t in pipeline.trace_log)
        )

    def test_waiting_list_rejects_invalid_empty_and_unexpected_actions(self) -> None:
        pipeline, repo, _events, _mongo = self._make_pipeline()
        for bad_action in ("", "   ", "maybe", "confirm", "unknown", None):
            with self.assertRaises(ValueError):
                pipeline.run_waiting_list_offer_cycle(
                    service_date="2026-12-30",
                    waiting_id="WAIT-001",
                    customer_action=bad_action,  # type: ignore[arg-type]
                )
        # No slot was accidentally held or promoted by invalid actions
        self.assertEqual(repo.get_waiting_entry("WAIT-001")["waiting_status"], "waiting")
        held = [s for s in repo.schedules if s["schedule_status"] == "held"]
        self.assertEqual(held, [])

    def test_resume_failure_preserves_original_ids(self) -> None:
        pipeline, _repo, _events, _mongo = self._make_pipeline(
            [RuntimeError("Simulated failure during resume extraction")]
        )
        paused = pipeline.execute_customer_call(
            call_id="CALL-ORIG-999",
            visit_id="VISIT-001",
            thread_id="thread-orig-999",
            menu_option="1",
        )
        self.assertEqual(paused["status"], "paused")

        # Force resume graph invoke to raise directly to exercise _recover()
        from unittest.mock import patch

        with patch.object(pipeline.graph, "invoke", side_effect=RuntimeError("Boom on resume")):
            recovered = pipeline.resume_customer_call(
                thread_id="thread-orig-999",
                resume_value="Ac not cooling",
            )
        self.assertEqual(recovered["trace"]["status"], "error")
        self.assertTrue(recovered["trace"]["recovered"])
        self.assertEqual(recovered["state"]["call_id"], "CALL-ORIG-999")
        self.assertEqual(recovered["state"]["visit_id"], "VISIT-001")
        self.assertEqual(recovered["state"]["customer_id"], "CUST-001")

    def test_persistence_failure_is_visible_not_silent_success(self) -> None:
        repo = InMemorySchedulingRepository(seed_mock_data=True)
        engine = SchedulingEngine(repo)

        class _FailingEventRepo:
            def save_event(self, _event: dict[str, Any]) -> None:
                raise ConnectionError("PostgreSQL connection refused")

            def save_events(self, _events: list[dict[str, Any]]) -> int:
                raise ConnectionError("PostgreSQL connection refused")

        pipeline = VoiceAgentSystemPipeline(
            scheduling_engine=engine,
            call_event_repo=_FailingEventRepo(),
            transcript_repo=_MockMongoRepo(),
            extractor=_ScriptedLLM([]),
        )
        res = pipeline.execute_customer_call(
            call_id="CALL-PERSIST-FAIL",
            visit_id="VISIT-001",
            thread_id="t-persist-fail",
            menu_option="2",
        )
        self.assertEqual(res["status"], "persistence_failed")
        self.assertFalse(res["persistence_ok"])
        self.assertIn("ConnectionError", res["persistence_error"])
        self.assertEqual(res["state"]["db_write_status"], "failed")

    def test_checkpointer_factory_memory_default_and_postgres_requirement(self) -> None:
        from unittest.mock import patch
        from langgraph.checkpoint.memory import MemorySaver
        from voice_agent.workflow.graph import create_checkpointer

        cp = create_checkpointer(use_postgres=False)
        self.assertIsInstance(cp, MemorySaver)

        # Simulate missing `langgraph-checkpoint-postgres` package to verify clear RuntimeError.
        with patch.dict(sys.modules, {"langgraph.checkpoint.postgres": None}):
            with self.assertRaises(RuntimeError) as ctx:
                create_checkpointer(use_postgres=True, postgres_dsn="postgresql://u:p@localhost/db")
            self.assertIn("langgraph-checkpoint-postgres", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
