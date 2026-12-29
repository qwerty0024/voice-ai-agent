"""Generate one real successful trace and one real failed trace in LangSmith.

Prerequisites (set in local `.env` — NEVER paste keys in chat):
    LANGSMITH_TRACING=true
    LANGSMITH_API_KEY=<your-langsmith-api-key>
    LANGSMITH_PROJECT=voice_agent-voice-scheduler

Run:
    $env:PYTHONPATH = "src"
    .\\.venv\\Scripts\\python.exe -B scripts\\generate_langsmith_traces.py
"""

from __future__ import annotations

import uuid
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from voice_agent.models import CustomerIntent, CustomerIntentResult, ExtractedCustomerInfo
from voice_agent.observability import configure_langsmith_env, is_langsmith_enabled
from voice_agent.state import create_initial_state
from voice_agent.workflow import build_workflow_graph


class _FakeConfirmLLM:
    def invoke(self, _messages: Any) -> ExtractedCustomerInfo:
        return ExtractedCustomerInfo(
            language_detected="en",
            intent_result=CustomerIntentResult(intent=CustomerIntent.CONFIRM, confidence=0.98),
            raw_summary_en="Mock confirmation for LangSmith success trace.",
            extraction_confidence=0.98,
        )


class _FailingLLM:
    def invoke(self, _messages: Any) -> ExtractedCustomerInfo:
        raise RuntimeError("Controlled workflow failure for LangSmith error trace verification.")


def main() -> None:
    summary = configure_langsmith_env()
    if not is_langsmith_enabled():
        print("BLOCKED: LangSmith remote tracing is not configured.")
        print(f"  tracing_flag={summary['tracing_flag']}")
        print(f"  api_key_configured={summary['api_key_configured']}")
        print(f"  project={summary['project']}")
        print("Set LANGSMITH_TRACING=true and LANGSMITH_API_KEY in `.env` and re-run.")
        raise SystemExit(1)

    from langsmith import Client
    from langsmith.run_helpers import traceable

    project = summary["project"]
    success_run_id = uuid.uuid4()
    failure_run_id = uuid.uuid4()

    @traceable(name="voice_agent.confirm_workflow.success", project_name=project)
    def run_success() -> dict[str, Any]:
        graph = build_workflow_graph(extractor=_FakeConfirmLLM(), checkpointer=MemorySaver())
        cfg = {"configurable": {"thread_id": f"ls-ok-{success_run_id.hex[:8]}"}}
        init = create_initial_state(
            call_id=f"LS-OK-{success_run_id.hex[:6].upper()}",
            visit_id="VISIT-001",
            customer_id="CUST-001",
            current_scheduled_date="2026-12-30",
            current_slot_code="SLOT_1",
            current_technician_id="TECH-001",
        )
        init["menu_option"] = "1"
        paused = graph.invoke(init, config=cfg)
        assert "__interrupt__" in paused
        return graph.invoke(Command(resume="Confirmed, AC not cooling, near metro."), config=cfg)

    @traceable(name="voice_agent.workflow.controlled_failure", project_name=project)
    def run_failure() -> dict[str, Any]:
        graph = build_workflow_graph(extractor=_FailingLLM(), checkpointer=MemorySaver())
        cfg = {"configurable": {"thread_id": f"ls-fail-{failure_run_id.hex[:8]}"}}
        init = create_initial_state(
            call_id=f"LS-FAIL-{failure_run_id.hex[:6].upper()}",
            visit_id="VISIT-002",
            customer_id="CUST-002",
            current_scheduled_date="2026-12-30",
            current_slot_code="SLOT_2",
            current_technician_id="TECH-001",
            raw_transcript="Trigger controlled extraction failure.",
        )
        return graph.invoke(init, config=cfg)

    ok_res = run_success(langsmith_extra={"run_id": success_run_id})
    print("SUCCESS_TRACE_ID:", str(success_run_id))
    print("SUCCESS_STAGE:", ok_res["current_stage"])

    try:
        run_failure(langsmith_extra={"run_id": failure_run_id})
    except RuntimeError as exc:
        print("FAILURE_TRACE_ID:", str(failure_run_id))
        print("FAILURE_ERROR:", f"{type(exc).__name__}: {exc}")

    client = Client()
    for label, rid in (("SUCCESS", success_run_id), ("FAILURE", failure_run_id)):
        try:
            url = client.get_run_url(run=client.read_run(rid))
            print(f"{label}_URL:", url)
        except Exception as exc:
            print(f"{label}_URL_PENDING:", f"{type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
