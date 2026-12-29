r"""Generate real LangSmith traces (1 success + 1 controlled error) when configured.

Usage:
    $env:PYTHONPATH = "src"
    $env:LANGSMITH_TRACING = "true"
    $env:LANGSMITH_PROJECT = "voice_agent-voice-ai-agent"
    # Ensure LANGSMITH_API_KEY is set in your local environment (never commit it)
    .\.venv\Scripts\python.exe scripts/run_langsmith_traces.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from langgraph.checkpoint.memory import MemorySaver

from voice_agent.models import CustomerIntent, CustomerIntentResult, ExtractedCustomerInfo
from voice_agent.observability import get_langsmith_config_summary, run_with_tracing_and_recovery
from voice_agent.state import create_initial_state
from voice_agent.workflow import build_workflow_graph


class _DemoConfirmLLM:
    def invoke(self, _messages):
        return ExtractedCustomerInfo(
            customer_id="CUST-001",
            language_detected="en",
            intent_result=CustomerIntentResult(intent=CustomerIntent.CONFIRM, confidence=0.98, menu_option="1"),
            raw_summary_en="Customer confirmed tomorrow's appointment.",
            extraction_confidence=0.98,
        )


def main() -> int:
    cfg = get_langsmith_config_summary()
    print("LangSmith config summary:", json.dumps(cfg, indent=2))
    if not cfg["remote_upload_active"]:
        print(
            "\nBLOCKED: Remote LangSmith tracing is NOT active. "
            "Set LANGSMITH_TRACING=true and LANGSMITH_API_KEY in your local environment and re-run."
        )
        return 2

    graph = build_workflow_graph(extractor=_DemoConfirmLLM(), checkpointer=MemorySaver())
    traces: list[dict] = []

    # 1. Successful customer confirmation workflow
    def _success_run():
        state = create_initial_state(
            call_id="TRACE-OK-001",
            visit_id="VISIT-001",
            customer_id="CUST-001",
            current_scheduled_date="2026-12-30",
            current_slot_code="SLOT_1",
            current_technician_id="TECH-001",
            current_visit_status="scheduled",
            menu_option="1",
            raw_transcript="Yes, I confirm tomorrow morning slot.",
        )
        return graph.invoke(state, config={"configurable": {"thread_id": "langsmith-ok-001"}})

    _, ok_trace = run_with_tracing_and_recovery(
        "voice_agent_confirm_success",
        _success_run,
        fallback=lambda exc: {"error": str(exc)},
        metadata={"scenario": "customer_confirmation", "trace_kind": "success"},
        trace_log=traces,
    )

    # 2. Controlled failed workflow producing an actual error trace
    def _failed_run():
        raise RuntimeError("Controlled assignment test error: simulated downstream persistence failure")

    _, err_trace = run_with_tracing_and_recovery(
        "voice_agent_controlled_failure",
        _failed_run,
        fallback=lambda exc: {"recovered": True, "error_type": type(exc).__name__},
        metadata={"scenario": "controlled_failure", "trace_kind": "error"},
        trace_log=traces,
    )

    print("\nRecorded trace metadata (check LangSmith UI for cloud run IDs and shareable URLs):")
    print(json.dumps([ok_trace, err_trace], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
