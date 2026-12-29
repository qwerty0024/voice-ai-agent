"""Phase 2 workflow tests using deterministic fake LLM responses (OFFLINE / MOCK TESTS).

NOTE: All tests in this file run WITHOUT live PostgreSQL, MongoDB, or OpenAI.
Real LangGraph `StateGraph` tests live in `tests/test_langgraph_real.py`.

The 8 original assignment scenarios are explicitly identified as `test_scenario_1_*`
through `test_scenario_8_*`.
"""

from __future__ import annotations

import os
import sys
import unittest
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_agent.db.mongodb.collections import COLLECTION_VALIDATORS
from voice_agent.db.persistence import persist_workflow_artifacts
from voice_agent.models import (
    ApplianceDetails,
    ApplianceType,
    CustomerIntent,
    CustomerIntentResult,
    DecisionAction,
    EscalationReason,
    ExtractedCustomerInfo,
    IssueSeverity,
    SafetyFlags,
    SafetyFlagType,
    SafetySeverity,
)
from voice_agent.rag import answer_faq_question
from voice_agent.state import create_initial_state
from voice_agent.workflow import (
    MENU_PROMPT,
    LocalWorkflowRunner,
    WorkflowInterrupt,
    build_langchain_extractor,
    build_transcript_document,
    get_response_message,
    handle_menu_response,
    is_vague_time_phrase,
)


class FakeMultilingualLLM:
    """Deterministic fake LangChain structured-output runnable for tests."""

    def __init__(self, responses: list[ExtractedCustomerInfo]) -> None:
        self._responses = list(responses)
        self.calls: list[Any] = []

    def invoke(self, input_messages: Any) -> ExtractedCustomerInfo:
        self.calls.append(input_messages)
        if not self._responses:
            raise AssertionError("FakeMultilingualLLM ran out of scripted responses.")
        return self._responses.pop(0)


class InMemoryCallEventRepo:
    """Test double mirroring PostgreSQL idempotent `(call_id, sequence_no)` writes."""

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


class InMemoryMongoRepo:
    """Test double mirroring MongoDB idempotent upsert writes."""

    def __init__(self) -> None:
        self.transcripts: dict[str, dict[str, Any]] = {}
        self.handoffs: dict[str, dict[str, Any]] = {}

    def upsert_transcript(self, doc: dict[str, Any]) -> str:
        self.transcripts[doc["call_id"]] = dict(doc)
        return doc["call_id"]

    def upsert_handoff(self, doc: dict[str, Any]) -> str:
        self.handoffs[doc["handoff_id"]] = dict(doc)
        return doc["handoff_id"]


class TestPhase2Workflow(unittest.TestCase):
    """Offline mock tests for Phase 2 multi-turn calling, understanding, RAG, and safety."""

    def _base_state(self, **overrides: Any) -> dict[str, Any]:
        base = create_initial_state(
            call_id="CALL-P2-001",
            visit_id="VISIT-001",
            customer_id="CUST-001",
            current_scheduled_date="2026-12-30",
            current_slot_code="SLOT_1",
            current_technician_id="TECH-001",
            current_visit_status="scheduled",
            preferred_language="en",
        )
        base.update(overrides)
        return dict(base)

    # ------------------------------------------------------------------
    # 8 ORIGINAL ASSIGNMENT SCENARIOS (explicitly identifiable)
    # ------------------------------------------------------------------

    def test_scenario_1_press_1_confirm_then_follow_up_details(self) -> None:
        """Press 1 does NOT complete immediately; asks problem, landmark, preferred time."""
        self.assertIn("1 - Confirm", MENU_PROMPT)
        self.assertIn("2 - Cancel", MENU_PROMPT)
        self.assertIn("3 - Reschedule", MENU_PROMPT)

        fake_llm = FakeMultilingualLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.CONFIRM, confidence=0.97),
                    appliance_details=ApplianceDetails(
                        appliance_type=ApplianceType.AC,
                        issue_description="Not cooling well",
                        severity=IssueSeverity.MEDIUM,
                    ),
                    landmark="Opposite Green Park Metro",
                    preferred_slot_code="SLOT_1",
                    preferred_time_text="9 to 11 am",
                    raw_summary_en="Confirmed AC visit at SLOT_1 opposite Green Park Metro.",
                    extraction_confidence=0.97,
                )
            ]
        )
        runner = LocalWorkflowRunner(extractor=fake_llm)
        paused = runner.run(self._base_state(menu_option="1"), thread_id="s1-confirm")

        # Must pause to collect follow-up details (NOT marked completed immediately)
        self.assertIsInstance(paused, WorkflowInterrupt)
        self.assertEqual(paused.node, "clarification")
        self.assertIn("appliance problem", paused.payload["prompt"].lower())
        self.assertIn("landmark", paused.payload["prompt"].lower())
        self.assertIn("preferred time", paused.payload["prompt"].lower())

        # Customer answers in turn 2
        final = runner.resume(
            thread_id="s1-confirm",
            interrupt_node="clarification",
            resume_value="AC not cooling well, opposite Green Park Metro, 9 to 11 am works.",
        )
        self.assertIsInstance(final, dict)
        self.assertEqual(final["current_stage"], "completed")
        self.assertEqual(final["call_response_type"], "confirm")
        self.assertEqual(final["extracted_info"].landmark, "Opposite Green Park Metro")
        # All previous turns preserved
        self.assertGreaterEqual(len(final["transcript_turns"]), 4)

    def test_scenario_2_press_1_then_actually_not_home_updates_intent(self) -> None:
        """Press 1, then 'Actually, I will not be home' -> updates intent & preserves history."""
        fake_llm = FakeMultilingualLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.CANCEL, confidence=0.95),
                    raw_summary_en="Customer changed mind after confirming; will not be home.",
                    extraction_confidence=0.95,
                )
            ]
        )
        runner = LocalWorkflowRunner(extractor=fake_llm)
        paused = runner.run(self._base_state(menu_option="1"), thread_id="s2-change-mind")
        self.assertIsInstance(paused, WorkflowInterrupt)
        self.assertEqual(paused.checkpoint_state["initial_menu_choice"], "confirm")

        final = runner.resume(
            thread_id="s2-change-mind",
            interrupt_node="clarification",
            resume_value="Actually, I will not be home",
        )
        self.assertIsInstance(final, dict)
        self.assertEqual(final["current_stage"], "completed")
        # Intent updated from confirm -> cancel
        self.assertEqual(final["call_response_type"], "cancel")
        # Both events preserved in call_events audit history
        event_types = [e["response_type"] for e in final["call_events"]]
        self.assertEqual(event_types, ["confirm", "cancel"])
        # Original wording preserved verbatim in transcript
        customer_texts = [t["text"] for t in final["transcript_turns"] if t["speaker"] == "customer"]
        self.assertIn("Actually, I will not be home", customer_texts)

    def test_scenario_3_press_2_cancel_appointment(self) -> None:
        """Press 2 records cancellation and completes."""
        runner = LocalWorkflowRunner()
        result = runner.run(self._base_state(menu_option="2"), thread_id="s3-cancel")
        self.assertIsInstance(result, dict)
        self.assertEqual(result["call_response_type"], "cancel")
        self.assertEqual(result["current_stage"], "completed")
        self.assertEqual(result["call_events"][0]["menu_option"], "2")

    def test_scenario_4_press_3_reschedule_collect_details(self) -> None:
        """Press 3 pauses to collect rescheduling details instead of completing immediately."""
        fake_llm = FakeMultilingualLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="hinglish",
                    intent_result=CustomerIntentResult(
                        intent=CustomerIntent.RESCHEDULE,
                        confidence=0.95,
                    ),
                    preferred_date=date(2026, 12, 31),
                    preferred_slot_code="SLOT_4",
                    preferred_time_text="5 to 7 pm",
                    landmark="Near Metro Gate 2",
                    raw_summary_en="Reschedule to SLOT_4 on 2026-12-31 near Metro Gate 2.",
                    extraction_confidence=0.95,
                )
            ]
        )
        runner = LocalWorkflowRunner(extractor=fake_llm)
        paused = runner.run(self._base_state(menu_option="3"), thread_id="s4-resched")
        self.assertIsInstance(paused, WorkflowInterrupt)
        self.assertEqual(paused.node, "clarification")
        self.assertIn("SLOT_4", paused.payload["prompt"])

        final = runner.resume(
            thread_id="s4-resched",
            interrupt_node="clarification",
            resume_value="Kal 5 to 7 pm mein shift kar do, Metro Gate 2 ke paas hai",
        )
        self.assertIsInstance(final, dict)
        self.assertEqual(final["current_stage"], "completed")
        self.assertEqual(final["extracted_info"].preferred_slot_code, "SLOT_4")
        self.assertEqual(final["extracted_info"].landmark, "Near Metro Gate 2")

    def test_scenario_5_vague_time_after_lunch_maybe(self) -> None:
        """'Come sometime after lunch, maybe' must be detected as vague and trigger clarification."""
        self.assertTrue(is_vague_time_phrase("Come sometime after lunch, maybe"))
        self.assertTrue(is_vague_time_phrase("kal shaam ko kabhi bhi"))
        self.assertTrue(is_vague_time_phrase("शाम को"))
        self.assertFalse(is_vague_time_phrase("5 to 7 pm"))

        fake_llm = FakeMultilingualLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(
                        intent=CustomerIntent.RESCHEDULE,
                        confidence=0.90,
                    ),
                    preferred_time_text="sometime after lunch, maybe",
                    raw_summary_en="Customer wants technician sometime after lunch.",
                    extraction_confidence=0.90,
                ),
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(
                        intent=CustomerIntent.RESCHEDULE,
                        confidence=0.96,
                    ),
                    preferred_date=date(2026, 12, 31),
                    preferred_slot_code="SLOT_3",
                    preferred_time_text="SLOT_3 (14:30-16:30)",
                    raw_summary_en="Customer confirmed exact slot SLOT_3.",
                    extraction_confidence=0.96,
                ),
            ]
        )
        runner = LocalWorkflowRunner(extractor=fake_llm)
        first = runner.run(
            self._base_state(raw_transcript="Come sometime after lunch, maybe"),
            thread_id="s5-after-lunch",
        )
        self.assertIsInstance(first, WorkflowInterrupt)
        self.assertEqual(first.node, "clarification")
        self.assertTrue(first.checkpoint_state["extracted_info"].is_vague_time)

        resumed = runner.resume(
            thread_id="s5-after-lunch",
            interrupt_node="clarification",
            resume_value="Okay, SLOT_3 (14:30-16:30)",
        )
        self.assertIsInstance(resumed, dict)
        self.assertEqual(resumed["current_stage"], "completed")
        self.assertEqual(resumed["extracted_info"].preferred_slot_code, "SLOT_3")

    def test_scenario_6_request_slot_already_full_phase3_handoff(self) -> None:
        """When Phase 3 signals requested_slot_available=False, escalate cleanly instead of booking."""
        fake_llm = FakeMultilingualLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(
                        intent=CustomerIntent.RESCHEDULE,
                        confidence=0.95,
                    ),
                    preferred_date=date(2026, 12, 30),
                    preferred_slot_code="SLOT_2",
                    preferred_time_text="11:30-13:30",
                    raw_summary_en="Customer requested SLOT_2 which is already full.",
                    extraction_confidence=0.95,
                )
            ]
        )
        runner = LocalWorkflowRunner(extractor=fake_llm)
        paused = runner.run(
            self._base_state(
                raw_transcript="Please move my visit to SLOT_2 (11:30-13:30)",
                requested_slot_available=False,
            ),
            thread_id="s6-slot-full",
        )
        self.assertIsInstance(paused, WorkflowInterrupt)
        self.assertEqual(paused.node, "human_handoff")
        self.assertEqual(
            paused.payload["handoff"]["reason_code"],
            EscalationReason.NO_AVAILABLE_SLOTS.value,
        )
        self.assertIn("SLOT_2", paused.checkpoint_state["response_message"])

    def test_scenario_7_how_much_will_repair_cost_vs_inspection_fee(self) -> None:
        """Never confuse inspection/service charge with unknown total repair cost."""
        # Inspection charge IS supported
        insp = answer_faq_question("What is the AC inspection charge?")
        self.assertTrue(insp.supported)
        self.assertIn("INR 299", insp.answer or "")
        self.assertFalse(insp.unknown_repair_cost)

        # Total repair cost is NOT known before inspection -> must escalate
        repair = answer_faq_question("How much will the repair cost?")
        self.assertFalse(repair.supported)
        self.assertTrue(repair.escalation_required)
        self.assertTrue(repair.unknown_repair_cost)
        self.assertIsNone(repair.answer)

        fake_llm = FakeMultilingualLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(
                        intent=CustomerIntent.FAQ_QUESTION,
                        confidence=0.94,
                    ),
                    faq_question="How much will the repair cost?",
                    raw_summary_en="Customer asked for exact total repair cost.",
                    extraction_confidence=0.94,
                )
            ]
        )
        runner = LocalWorkflowRunner(extractor=fake_llm)
        paused = runner.run(
            self._base_state(raw_transcript="How much will the repair cost?"),
            thread_id="s7-repair-cost",
        )
        self.assertIsInstance(paused, WorkflowInterrupt)
        self.assertEqual(paused.node, "human_handoff")
        self.assertIn("inspection", paused.checkpoint_state["response_message"].lower())
        self.assertNotIn("INR 299", paused.checkpoint_state["response_message"])

    def test_scenario_8_urgent_burning_smell_blocks_scheduling_and_handoffs(self) -> None:
        """Urgent burning smell in Hindi blocks ordinary scheduling and triggers human handoff."""
        fake_llm = FakeMultilingualLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="hi",
                    intent_result=CustomerIntentResult(
                        intent=CustomerIntent.RESCHEDULE,
                        confidence=0.93,
                    ),
                    appliance_details=ApplianceDetails(
                        appliance_type=ApplianceType.AC,
                        issue_description="Burning smell coming from indoor unit",
                        severity=IssueSeverity.CRITICAL,
                        symptoms=["burning smell"],
                    ),
                    safety_flags=SafetyFlags(
                        flags=[SafetyFlagType.BURNING_SMELL],
                        severity=SafetySeverity.CRITICAL,
                        evidence_snippets=["जलने की बदबू"],
                    ),
                    raw_summary_en="Customer reports burning smell from AC.",
                    extraction_confidence=0.93,
                )
            ]
        )
        runner = LocalWorkflowRunner(extractor=fake_llm)
        paused = runner.run(
            self._base_state(raw_transcript="AC से जलने की बदबू आ रही है"),
            thread_id="s8-burning-smell",
        )
        self.assertIsInstance(paused, WorkflowInterrupt)
        self.assertEqual(paused.node, "human_handoff")
        handoff = paused.payload["handoff"]
        self.assertEqual(handoff["severity"], "critical")
        self.assertEqual(handoff["assigned_queue"], "urgent_safety")
        self.assertEqual(handoff["reason_code"], EscalationReason.SAFETY_HAZARD.value)
        # Response is localized in Hindi
        self.assertIn("तत्काल सुरक्षा", paused.checkpoint_state["response_message"])

        # Resume after human reviewer handles urgent safety case
        final = runner.resume(
            thread_id="s8-burning-smell",
            interrupt_node="human_handoff",
            resume_value={"status": "resolved", "resolution_notes": "Advised MCB off; dispatched senior tech."},
        )
        self.assertIsInstance(final, dict)
        self.assertEqual(final["current_stage"], "escalated")
        self.assertEqual(final["handoff_record"]["status"], "resolved")

    # ------------------------------------------------------------------
    # Additional Phase 2 regression & edge-case tests
    # ------------------------------------------------------------------

    def test_invalid_key_retries_record_every_event(self) -> None:
        state = self._base_state(call_id="CALL-RETRY-1")
        state.update(handle_menu_response(state, user_input="9"))
        self.assertEqual(state["next_route"], "retry_menu")
        state.update(handle_menu_response(state, user_input="5"))
        self.assertEqual(state["next_route"], "retry_menu")
        state.update(handle_menu_response(state, user_input="2"))
        self.assertEqual(state["call_response_type"], "cancel")

        recorded_types = [e["response_type"] for e in state["call_events"]]
        self.assertEqual(
            recorded_types,
            ["invalid_input", "retry", "invalid_input", "retry", "cancel"],
        )

    def test_no_answer_preserves_appointment_status(self) -> None:
        runner = LocalWorkflowRunner()
        result = runner.run(
            self._base_state(menu_option=None, current_visit_status="scheduled"),
            thread_id="t-no-answer",
        )
        self.assertIsInstance(result, dict)
        self.assertEqual(result["current_stage"], "no_answer_preserved")
        self.assertEqual(result["current_visit_status"], "scheduled")
        self.assertEqual(result["call_events"][0]["response_type"], "no_answer")

    def test_do_not_call_blocks_and_overrides(self) -> None:
        runner = LocalWorkflowRunner()
        blocked = runner.run(
            self._base_state(customer_do_not_call=True, menu_option="1"),
            thread_id="t-dnc-blocked",
        )
        self.assertIsInstance(blocked, dict)
        self.assertEqual(blocked["current_stage"], "do_not_call_blocked")
        self.assertEqual(blocked["decision"].action, DecisionAction.NO_ACTION)

        fake_llm = FakeMultilingualLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="hinglish",
                    intent_result=CustomerIntentResult(
                        intent=CustomerIntent.DO_NOT_CALL,
                        confidence=0.99,
                    ),
                    safety_flags=SafetyFlags(
                        flags=[SafetyFlagType.BURNING_SMELL],
                        severity=SafetySeverity.CRITICAL,
                    ),
                    raw_summary_en="Customer demanded no more calls.",
                    extraction_confidence=0.99,
                )
            ]
        )
        runner2 = LocalWorkflowRunner(extractor=fake_llm)
        opted_out = runner2.run(
            self._base_state(raw_transcript="Mujhe dobara call mat karo, stop calling"),
            thread_id="t-dnc-live",
        )
        self.assertIsInstance(opted_out, dict)
        self.assertTrue(opted_out["do_not_call_requested"])
        self.assertEqual(opted_out["decision"].action, DecisionAction.MARK_DO_NOT_CALL)
        # Response localized in Hinglish
        self.assertIn("do-not-call", opted_out["response_message"].lower())

    def test_multilingual_responses_and_llm_env_validation(self) -> None:
        self.assertIn("confirm karne", get_response_message("confirm_follow_up", "hinglish").lower())
        self.assertIn("पुष्टि", get_response_message("confirm_follow_up", "hi"))
        self.assertIn("Thank you for confirming", get_response_message("confirm_follow_up", "en"))

        with patch.dict(os.environ, {"VOICE_AGENT_LLM_PROVIDER": "unknown_provider"}, clear=False):
            with self.assertRaises(RuntimeError):
                build_langchain_extractor()

        with patch.dict(
            os.environ,
            {"VOICE_AGENT_LLM_PROVIDER": "openai", "OPENAI_API_KEY": ""},
            clear=False,
        ):
            with self.assertRaises(RuntimeError):
                build_langchain_extractor()

    def test_persistence_interface_is_idempotent_with_mocks(self) -> None:
        """Mock repository test — does NOT test live PostgreSQL or MongoDB."""
        fake_llm = FakeMultilingualLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.UNKNOWN, confidence=0.3),
                    raw_summary_en="Unclear utterance.",
                    extraction_confidence=0.3,
                )
            ]
        )
        runner = LocalWorkflowRunner(extractor=fake_llm)
        paused = runner.run(
            self._base_state(raw_transcript="maybe later not sure"),
            thread_id="t-persist-mock",
        )
        self.assertIsInstance(paused, WorkflowInterrupt)

        tx_doc = build_transcript_document(paused.checkpoint_state)
        for field in COLLECTION_VALIDATORS["transcripts"]["$jsonSchema"]["required"]:
            self.assertIn(field, tx_doc)

        event_repo = InMemoryCallEventRepo()
        mongo_repo = InMemoryMongoRepo()

        paused.checkpoint_state["call_events"] = [
            {
                "call_id": "CALL-P2-001",
                "sequence_no": 1,
                "visit_id": "VISIT-001",
                "customer_id": "CUST-001",
                "menu_option": None,
                "response_type": "invalid_input",
            }
        ]
        first_save = persist_workflow_artifacts(
            paused.checkpoint_state,
            call_event_repo=event_repo,
            transcript_repo=mongo_repo,
            handoff_repo=mongo_repo,
            transcript_doc=tx_doc,
        )
        second_save = persist_workflow_artifacts(
            paused.checkpoint_state,
            call_event_repo=event_repo,
            transcript_repo=mongo_repo,
            handoff_repo=mongo_repo,
            transcript_doc=tx_doc,
        )
        self.assertEqual(first_save["events_saved"], 1)
        self.assertEqual(second_save["events_saved"], 0)
        self.assertEqual(len(mongo_repo.transcripts), 1)
        self.assertEqual(len(mongo_repo.handoffs), 1)


if __name__ == "__main__":
    unittest.main()
