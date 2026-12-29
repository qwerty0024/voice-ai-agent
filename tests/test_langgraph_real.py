"""Real LangGraph `build_workflow_graph()` integration tests.

These tests exercise the actual compiled `langgraph.graph.StateGraph` with
`MemorySaver` checkpointing, conditional routing, clarification interrupt/resume,
human handoff interrupt/resume, and multi-turn state preservation.

They run automatically once `langgraph` is installed (`pip install -r requirements.txt`).
"""

from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from voice_agent.models import (
    CustomerIntent,
    CustomerIntentResult,
    ExtractedCustomerInfo,
    SafetyFlags,
    SafetyFlagType,
    SafetySeverity,
)
from voice_agent.state import create_initial_state
from voice_agent.workflow import build_workflow_graph


class _FakeExtractor:
    def __init__(self, responses: list[ExtractedCustomerInfo]) -> None:
        self._responses = list(responses)

    def invoke(self, _messages):
        return self._responses.pop(0)


class TestRealLangGraphWorkflow(unittest.TestCase):
    """Validates the actual compiled LangGraph workflow returned by `build_workflow_graph()`."""

    def test_multi_turn_confirm_then_cancel_with_interrupt_resume(self) -> None:
        extractor = _FakeExtractor(
            [
                ExtractedCustomerInfo(
                    language_detected="en",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.CANCEL, confidence=0.95),
                    raw_summary_en="Customer will not be home after confirming.",
                    extraction_confidence=0.95,
                )
            ]
        )
        graph = build_workflow_graph(extractor=extractor, checkpointer=MemorySaver())
        config = {"configurable": {"thread_id": "real-lg-multi-turn"}}
        init = create_initial_state(
            call_id="CALL-LG-1",
            visit_id="VISIT-001",
            customer_id="CUST-001",
            current_scheduled_date="2026-12-30",
            current_slot_code="SLOT_1",
        )
        init["menu_option"] = "1"

        paused = graph.invoke(init, config=config)
        self.assertIn("__interrupt__", paused)
        self.assertEqual(paused["initial_menu_choice"], "confirm")

        resumed = graph.invoke(Command(resume="Actually, I will not be home"), config=config)
        self.assertEqual(resumed["current_stage"], "completed")
        self.assertEqual(resumed["call_response_type"], "cancel")
        self.assertEqual([e["response_type"] for e in resumed["call_events"]], ["confirm", "cancel"])

    def test_urgent_safety_human_handoff_interrupt_resume(self) -> None:
        extractor = _FakeExtractor(
            [
                ExtractedCustomerInfo(
                    language_detected="hi",
                    intent_result=CustomerIntentResult(intent=CustomerIntent.RESCHEDULE, confidence=0.92),
                    safety_flags=SafetyFlags(
                        flags=[SafetyFlagType.BURNING_SMELL],
                        severity=SafetySeverity.CRITICAL,
                    ),
                    raw_summary_en="Burning smell reported from AC.",
                    extraction_confidence=0.92,
                )
            ]
        )
        graph = build_workflow_graph(extractor=extractor, checkpointer=MemorySaver())
        config = {"configurable": {"thread_id": "real-lg-safety"}}
        init = create_initial_state(
            call_id="CALL-LG-2",
            visit_id="VISIT-002",
            customer_id="CUST-002",
            current_scheduled_date="2026-12-30",
            current_slot_code="SLOT_2",
            raw_transcript="AC से जलने की बदबू आ रही है",
        )

        paused = graph.invoke(init, config=config)
        self.assertIn("__interrupt__", paused)

        resumed = graph.invoke(
            Command(resume={"status": "resolved", "resolution_notes": "Escalated to safety desk."}),
            config=config,
        )
        self.assertEqual(resumed["current_stage"], "escalated")
        self.assertEqual(resumed["handoff_record"]["status"], "resolved")

    def test_vague_time_clarification_loop_with_checkpointing(self) -> None:
        extractor = _FakeExtractor(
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
                    preferred_time_text="SLOT_3",
                    raw_summary_en="Selected exact slot SLOT_3.",
                    extraction_confidence=0.96,
                ),
            ]
        )
        graph = build_workflow_graph(extractor=extractor, checkpointer=MemorySaver())
        config = {"configurable": {"thread_id": "real-lg-clarify"}}
        init = create_initial_state(
            call_id="CALL-LG-3",
            visit_id="VISIT-003",
            customer_id="CUST-003",
            current_scheduled_date="2026-12-30",
            current_slot_code="SLOT_3",
            raw_transcript="Come sometime after lunch, maybe",
        )

        paused = graph.invoke(init, config=config)
        self.assertIn("__interrupt__", paused)

        resumed = graph.invoke(Command(resume="SLOT_3 (14:30-16:30)"), config=config)
        self.assertEqual(resumed["current_stage"], "completed")
        self.assertEqual(resumed["extracted_info"].preferred_slot_code, "SLOT_3")


if __name__ == "__main__":
    unittest.main()
