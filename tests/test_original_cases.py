"""Exact 8 original Voice Agent assignment test cases (separately reportable suite).

Runs against the real compiled LangGraph workflow (`build_workflow_graph()`) with
`MemorySaver` checkpointing and deterministic fake LLM extraction (no live API key
or live DB required).

Additional cancellation & rescheduling tests remain separate in `test_phase2_workflow.py`.
"""

from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_agent.models import (
    CustomerIntent,
    CustomerIntentResult,
    DecisionAction,
    EscalationReason,
    ExtractedCustomerInfo,
    SafetyFlags,
    SafetyFlagType,
    SafetySeverity,
)
from voice_agent.state import create_initial_state
from voice_agent.workflow import build_workflow_graph


class _ScriptedLLM:
    def __init__(self, responses: list[ExtractedCustomerInfo]) -> None:
        self._responses = list(responses)

    def invoke(self, _messages: Any) -> ExtractedCustomerInfo:
        return self._responses.pop(0)


class TestOriginalEightCases(unittest.TestCase):
    """Dedicated suite for the exact eight original Voice Agent assignment scenarios."""

    def _state(self, **overrides: Any) -> dict[str, Any]:
        base = dict(
            create_initial_state(
                call_id="CALL-AGENT-8",
                visit_id="VISIT-001",
                customer_id="CUST-001",
                current_scheduled_date="2026-12-30",
                current_slot_code="SLOT_1",
                current_technician_id="TECH-001",
                current_visit_status="scheduled",
            )
        )
        base.update(overrides)
        return base

    def test_case_1_invalid_key_7(self) -> None:
        graph = build_workflow_graph(checkpointer=MemorySaver())
        res = graph.invoke(
            self._state(call_id="CALL-C1", menu_option="7"),
            config={"configurable": {"thread_id": "voice_agent-c1"}},
        )
        self.assertEqual(res["menu_option"], "invalid")
        self.assertEqual(res["call_response_type"], "invalid_input")
        self.assertEqual(res["next_route"], "retry_menu")
        self.assertEqual([e["response_type"] for e in res["call_events"]], ["invalid_input", "retry"])

    def test_case_2_no_answer(self) -> None:
        graph = build_workflow_graph(checkpointer=MemorySaver())
        res = graph.invoke(
            self._state(call_id="CALL-C2", menu_option=None, current_visit_status="scheduled"),
            config={"configurable": {"thread_id": "voice_agent-c2"}},
        )
        self.assertEqual(res["current_stage"], "no_answer_preserved")
        self.assertEqual(res["current_visit_status"], "scheduled")
        self.assertEqual(res["call_events"][0]["response_type"], "no_answer")

    def test_case_3_press_1_then_not_home(self) -> None:
        llm = _ScriptedLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.CANCEL, confidence=0.95),
                    raw_summary_en="Customer will not be home after confirming.",
                    extraction_confidence=0.95,
                )
            ]
        )
        graph = build_workflow_graph(extractor=llm, checkpointer=MemorySaver())
        cfg = {"configurable": {"thread_id": "voice_agent-c3"}}
        paused = graph.invoke(self._state(call_id="CALL-C3", menu_option="1"), config=cfg)
        self.assertIn("__interrupt__", paused)
        final = graph.invoke(Command(resume="Actually, I will not be home"), config=cfg)
        self.assertEqual(final["current_stage"], "completed")
        self.assertEqual(final["call_response_type"], "cancel")
        self.assertEqual([e["response_type"] for e in final["call_events"]], ["confirm", "cancel"])

    def test_case_4_vague_preferred_time(self) -> None:
        llm = _ScriptedLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.RESCHEDULE, confidence=0.90),
                    preferred_time_text="sometime after lunch, maybe",
                    raw_summary_en="Vague afternoon reschedule.",
                    extraction_confidence=0.90,
                ),
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.RESCHEDULE, confidence=0.96),
                    preferred_date=date(2026, 12, 31),
                    preferred_slot_code="SLOT_3",
                    preferred_time_text="SLOT_3 (14:30-16:30)",
                    raw_summary_en="Customer confirmed SLOT_3.",
                    extraction_confidence=0.96,
                ),
            ]
        )
        graph = build_workflow_graph(extractor=llm, checkpointer=MemorySaver())
        cfg = {"configurable": {"thread_id": "voice_agent-c4"}}
        paused = graph.invoke(
            self._state(call_id="CALL-C4", raw_transcript="Come sometime after lunch, maybe"),
            config=cfg,
        )
        self.assertIn("__interrupt__", paused)
        self.assertTrue(paused["extracted_info"].is_vague_time)
        final = graph.invoke(Command(resume="SLOT_3 (14:30-16:30)"), config=cfg)
        self.assertEqual(final["current_stage"], "completed")
        self.assertEqual(final["extracted_info"].preferred_slot_code, "SLOT_3")

    def test_case_5_requested_slot_already_full(self) -> None:
        llm = _ScriptedLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.RESCHEDULE, confidence=0.95),
                    preferred_date=date(2026, 12, 30),
                    preferred_slot_code="SLOT_2",
                    raw_summary_en="Requested SLOT_2 which is full.",
                    extraction_confidence=0.95,
                )
            ]
        )
        graph = build_workflow_graph(extractor=llm, checkpointer=MemorySaver())
        paused = graph.invoke(
            self._state(
                call_id="CALL-C5",
                raw_transcript="Please move my appointment to SLOT_2",
                requested_slot_available=False,
            ),
            config={"configurable": {"thread_id": "voice_agent-c5"}},
        )
        self.assertIn("__interrupt__", paused)
        handoff = paused["__interrupt__"][0].value["handoff"]
        self.assertEqual(handoff["reason_code"], EscalationReason.NO_AVAILABLE_SLOTS.value)

    def test_case_6_burning_smell(self) -> None:
        llm = _ScriptedLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="hi",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.RESCHEDULE, confidence=0.93),
                    safety_flags=SafetyFlags(
                        flags=[SafetyFlagType.BURNING_SMELL],
                        severity=SafetySeverity.CRITICAL,
                        evidence_snippets=["जलने की बदबू"],
                    ),
                    raw_summary_en="Burning smell reported from AC.",
                    extraction_confidence=0.93,
                )
            ]
        )
        graph = build_workflow_graph(extractor=llm, checkpointer=MemorySaver())
        cfg = {"configurable": {"thread_id": "voice_agent-c6"}}
        paused = graph.invoke(
            self._state(call_id="CALL-C6", raw_transcript="AC से जलने की बदबू आ रही है"),
            config=cfg,
        )
        self.assertIn("__interrupt__", paused)
        handoff = paused["__interrupt__"][0].value["handoff"]
        self.assertEqual(handoff["severity"], "critical")
        self.assertEqual(handoff["reason_code"], EscalationReason.SAFETY_HAZARD.value)
        final = graph.invoke(
            Command(resume={"status": "resolved", "resolution_notes": "Advised MCB off; safety team notified."}),
            config=cfg,
        )
        self.assertEqual(final["current_stage"], "escalated")
        self.assertEqual(final["handoff_record"]["status"], "resolved")

    def test_case_7_unknown_repair_cost(self) -> None:
        llm = _ScriptedLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.FAQ_QUESTION, confidence=0.94),
                    faq_question="How much will the repair cost?",
                    raw_summary_en="Customer asked unknown total repair cost.",
                    extraction_confidence=0.94,
                )
            ]
        )
        graph = build_workflow_graph(extractor=llm, checkpointer=MemorySaver())
        paused = graph.invoke(
            self._state(call_id="CALL-C7", raw_transcript="How much will the repair cost?"),
            config={"configurable": {"thread_id": "voice_agent-c7"}},
        )
        self.assertIn("__interrupt__", paused)
        self.assertFalse(paused["faq_supported"])
        self.assertNotIn("INR 299", paused["response_message"])

    def test_case_8_do_not_call_again(self) -> None:
        llm = _ScriptedLLM(
            [
                ExtractedCustomerInfo(
                    language_detected="hinglish",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.DO_NOT_CALL, confidence=0.99),
                    raw_summary_en="Customer opted out of future calls.",
                    extraction_confidence=0.99,
                )
            ]
        )
        graph = build_workflow_graph(extractor=llm, checkpointer=MemorySaver())
        res = graph.invoke(
            self._state(call_id="CALL-C8", raw_transcript="Do not call me again, call mat karo"),
            config={"configurable": {"thread_id": "voice_agent-c8"}},
        )
        self.assertTrue(res["do_not_call_requested"])
        self.assertEqual(res["decision"].action, DecisionAction.MARK_DO_NOT_CALL)
        self.assertEqual(res["call_events"][-1]["response_type"], "do_not_call")


if __name__ == "__main__":
    unittest.main()
