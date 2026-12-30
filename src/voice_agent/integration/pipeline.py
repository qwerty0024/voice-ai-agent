"""Phase 4 connected end-to-end application pipeline.

Wires together (without rebuilding existing modules):
  - Phase 2 LangGraph workflow (`build_workflow_graph` + `MemorySaver` + `interrupt`/`Command`)
  - Phase 3 deterministic `SchedulingEngine` (confirm, cancel, reschedule, waiting list)
  - Idempotent persistence interfaces (`persist_workflow_artifacts`)
  - LangSmith tracing / error-recovery helper (`run_with_tracing_and_recovery`)
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from voice_agent.db.persistence import (
    CallEventRepository,
    DecisionLogRepository,
    ExtractedDetailsRepository,
    HumanHandoffRepository,
    TranscriptRepository,
    persist_workflow_artifacts,
)
from voice_agent.models.decision import AgentDecision, DecisionAction, EscalationReason
from voice_agent.observability import run_with_tracing_and_recovery
from voice_agent.scheduling.engine import SchedulingEngine
from voice_agent.state.workflow_state import create_initial_state
from voice_agent.workflow.calling import utc_now_iso
from voice_agent.workflow.graph import build_transcript_document, build_workflow_graph
from voice_agent.workflow.understanding import StructuredExtractorProtocol

VALID_OFFER_ACTIONS: frozenset[str] = frozenset({"accept", "decline"})


class VoiceAgentSystemPipeline:
    """Single coordinated Phase 4 pipeline connecting conversation, scheduling, and storage."""

    def __init__(
        self,
        *,
        scheduling_engine: SchedulingEngine,
        call_event_repo: CallEventRepository,
        transcript_repo: TranscriptRepository,
        handoff_repo: HumanHandoffRepository | None = None,
        extracted_repo: ExtractedDetailsRepository | None = None,
        decision_log_repo: DecisionLogRepository | None = None,
        extractor: StructuredExtractorProtocol | None = None,
        checkpointer: Any = None,
    ) -> None:
        self.scheduling_engine = scheduling_engine
        self.call_event_repo = call_event_repo
        self.transcript_repo = transcript_repo
        self.handoff_repo = handoff_repo
        self.extracted_repo = extracted_repo
        self.decision_log_repo = decision_log_repo
        self.checkpointer = checkpointer or MemorySaver()
        self.graph = build_workflow_graph(extractor=extractor, checkpointer=self.checkpointer)
        self.trace_log: list[dict[str, Any]] = []
        # Retains original correlation IDs per thread so resume failures never lose them.
        self._thread_context: dict[str, dict[str, str]] = {}

    def _build_extracted_doc(self, state: dict[str, Any]) -> dict[str, Any] | None:
        extracted = state.get("extracted_info")
        if extracted is None:
            return None
        return {
            "call_id": state["call_id"],
            "visit_id": state["visit_id"],
            "customer_id": state["customer_id"],
            "extracted_info": extracted.model_dump(mode="json"),
            "confidence_overall": float(extracted.extraction_confidence),
            "extraction_model": "configured_llm",
            "prompt_version": "v1",
            "needs_clarification": bool(extracted.needs_clarification),
            "created_at": utc_now_iso(),
        }

    def _build_decision_doc(
        self,
        state: dict[str, Any],
        decision: AgentDecision | None,
    ) -> dict[str, Any] | None:
        if decision is None:
            return None
        return {
            "call_id": state["call_id"],
            "visit_id": state["visit_id"],
            "customer_id": state["customer_id"],
            "action": decision.action.value,
            "reason": decision.reason,
            "requires_human": decision.requires_human,
            "assigned_technician_id": decision.assigned_technician_id,
            "assigned_slot_code": decision.assigned_slot_code,
            "assigned_date": str(decision.assigned_date) if decision.assigned_date else None,
            "evaluated_rules": list(decision.evaluated_rules),
            "decision_payload": decision.model_dump(mode="json"),
            "created_at": utc_now_iso(),
        }

    def _persist_all(
        self,
        state: dict[str, Any],
        decision: AgentDecision | None = None,
        handoff_override: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        persist_state = dict(state)
        if handoff_override is not None:
            persist_state["handoff_record"] = handoff_override
        return persist_workflow_artifacts(
            persist_state,
            call_event_repo=self.call_event_repo,
            transcript_repo=self.transcript_repo,
            handoff_repo=self.handoff_repo,
            extracted_repo=self.extracted_repo,
            decision_log_repo=self.decision_log_repo,
            transcript_doc=build_transcript_document(persist_state),
            extracted_doc=self._build_extracted_doc(persist_state),
            decision_doc=self._build_decision_doc(persist_state, decision),
        )

    def _apply_scheduling_outcome(self, state: dict[str, Any]) -> dict[str, Any]:
        """Connect completed Phase 2 outcome to Phase 3 `SchedulingEngine`."""
        decision: AgentDecision | None = state.get("decision")
        visit_id = state["visit_id"]
        customer_id = state["customer_id"]
        alternatives: list[dict[str, Any]] = []

        # 1) Do-not-call opt-out takes highest priority -> persist persistently
        if state.get("do_not_call_requested"):
            self.scheduling_engine.repo.mark_customer_do_not_call(customer_id)
            return {
                "scheduling_decision": decision,
                "alternatives": [],
                "moved": False,
            }

        # 2) Never run ordinary scheduling on blocked DNC, no_answer, safety, or escalated cases
        if state.get("current_stage") in {"do_not_call_blocked", "no_answer_preserved", "escalated"}:
            return {"scheduling_decision": decision, "alternatives": [], "moved": False}
        if state.get("requires_human_handoff"):
            return {"scheduling_decision": decision, "alternatives": [], "moved": False}

        # 3) Map final customer response type to deterministic scheduling operation
        response_type = state.get("call_response_type")
        extracted = state.get("extracted_info")
        if response_type == "confirm":
            decision = self.scheduling_engine.confirm_visit(visit_id)
        elif response_type == "cancel":
            decision = self.scheduling_engine.cancel_and_release_slot(visit_id)
        elif response_type == "reschedule" and extracted is not None and extracted.preferred_slot_code:
            target_date = (
                str(extracted.preferred_date)
                if extracted.preferred_date is not None
                else state["current_scheduled_date"]
            )
            outcome = self.scheduling_engine.reschedule_visit(
                visit_id,
                target_date=target_date,
                preferred_slot_code=extracted.preferred_slot_code,
                safety_flags=state.get("safety_flags"),
            )
            decision = outcome["decision"]
            alternatives = outcome["alternatives"]

        return {
            "scheduling_decision": decision,
            "alternatives": alternatives,
            "moved": bool(
                decision is not None and decision.action == DecisionAction.RESCHEDULE_APPOINTMENT
            ),
        }

    def execute_customer_call(
        self,
        *,
        call_id: str,
        visit_id: str,
        thread_id: str,
        menu_option: str | None = None,
        raw_transcript: str = "",
        preferred_language: str | None = None,
    ) -> dict[str, Any]:
        """Start a full integrated call workflow (LangGraph -> Scheduling -> Persistence)."""
        visit = self.scheduling_engine.repo.get_visit(visit_id)
        if visit is None:
            raise KeyError(f"Visit not found: {visit_id}")
        customers = self.scheduling_engine.repo.list_customers()
        cust = customers.get(visit["customer_id"], {})

        init_state = create_initial_state(
            call_id=call_id,
            visit_id=visit_id,
            customer_id=visit["customer_id"],
            current_scheduled_date=visit["scheduled_date"],
            current_slot_code=visit["slot_code"],
            current_technician_id=visit.get("technician_id"),
            current_visit_status=visit["visit_status"],
            preferred_language=preferred_language or cust.get("preferred_language", "en"),
            customer_do_not_call=bool(cust.get("do_not_call", False)),
            raw_transcript=raw_transcript,
        )
        if menu_option is not None:
            init_state["menu_option"] = menu_option

        self._thread_context[thread_id] = {
            "call_id": call_id,
            "visit_id": visit_id,
            "customer_id": visit["customer_id"],
        }
        config = {"configurable": {"thread_id": thread_id}}

        def _invoke() -> dict[str, Any]:
            return self.graph.invoke(init_state, config=config)

        def _recover(exc: Exception) -> dict[str, Any]:
            return {
                **init_state,
                "current_stage": "escalated",
                "requires_human_handoff": True,
                "decision": AgentDecision(
                    action=DecisionAction.ESCALATE_TO_HUMAN,
                    reason=f"Recovered from workflow error: {exc}",
                    requires_human=True,
                    escalation_reason=EscalationReason.SYSTEM_ERROR,
                    target_visit_id=visit_id,
                ),
                "errors": [str(exc)],
            }

        result_state, trace = run_with_tracing_and_recovery(
            "voice_agent.execute_customer_call",
            _invoke,
            fallback=_recover,
            metadata={"call_id": call_id, "visit_id": visit_id, "thread_id": thread_id},
            trace_log=self.trace_log,
        )
        return self._finalize_step(result_state, thread_id=thread_id, trace=trace)

    def resume_customer_call(
        self,
        *,
        thread_id: str,
        resume_value: Any,
    ) -> dict[str, Any]:
        """Resume a paused LangGraph thread (clarification or human handoff)."""
        config = {"configurable": {"thread_id": thread_id}}

        def _resume() -> dict[str, Any]:
            return self.graph.invoke(Command(resume=resume_value), config=config)

        def _recover(exc: Exception) -> dict[str, Any]:
            ctx = dict(self._thread_context.get(thread_id, {}))
            if not ctx:
                # After an app restart `_thread_context` is empty; read correlation IDs from durable checkpoint.
                try:
                    snap = self.graph.get_state(config)
                    vals = getattr(snap, "values", None) or {}
                    if isinstance(vals, dict):
                        for k in ("call_id", "visit_id", "customer_id"):
                            if vals.get(k):
                                ctx[k] = str(vals[k])
                except Exception:
                    pass
            orig_call_id = ctx.get("call_id", f"RECOVERY-{thread_id}")
            orig_visit_id = ctx.get("visit_id", "UNKNOWN")
            orig_customer_id = ctx.get("customer_id", "UNKNOWN")
            return {
                "call_id": orig_call_id,
                "visit_id": orig_visit_id,
                "customer_id": orig_customer_id,
                "current_stage": "escalated",
                "requires_human_handoff": True,
                "call_events": [],
                "transcript_turns": [],
                "decision": AgentDecision(
                    action=DecisionAction.ESCALATE_TO_HUMAN,
                    reason=f"Recovered from resume error: {exc}",
                    requires_human=True,
                    escalation_reason=EscalationReason.SYSTEM_ERROR,
                    target_visit_id=orig_visit_id,
                ),
                "errors": [str(exc)],
            }

        result_state, trace = run_with_tracing_and_recovery(
            "voice_agent.resume_customer_call",
            _resume,
            fallback=_recover,
            metadata={"thread_id": thread_id},
            trace_log=self.trace_log,
        )
        return self._finalize_step(result_state, thread_id=thread_id, trace=trace)

    def _finalize_step(
        self,
        result_state: dict[str, Any],
        *,
        thread_id: str,
        trace: dict[str, Any],
    ) -> dict[str, Any]:
        if "__interrupt__" in result_state:
            interrupt_payload = result_state["__interrupt__"][0].value
            handoff_doc = interrupt_payload.get("handoff")
            try:
                persisted = self._persist_all(
                    result_state,
                    decision=result_state.get("decision"),
                    handoff_override=handoff_doc,
                )
                return {
                    "status": "paused",
                    "thread_id": thread_id,
                    "interrupt": interrupt_payload,
                    "state": result_state,
                    "persisted": persisted,
                    "persistence_ok": True,
                    "persistence_error": None,
                    "trace": trace,
                }
            except Exception as exc:
                result_state["db_write_status"] = "failed"
                return {
                    "status": "persistence_failed",
                    "thread_id": thread_id,
                    "interrupt": interrupt_payload,
                    "state": result_state,
                    "persisted": None,
                    "persistence_ok": False,
                    "persistence_error": f"{type(exc).__name__}: {exc}",
                    "trace": trace,
                }

        sched_out = self._apply_scheduling_outcome(result_state)
        final_decision = sched_out["scheduling_decision"]
        try:
            persisted = self._persist_all(result_state, decision=final_decision)
            return {
                "status": "completed",
                "thread_id": thread_id,
                "state": result_state,
                "decision": final_decision,
                "alternatives": sched_out["alternatives"],
                "moved": sched_out["moved"],
                "persisted": persisted,
                "persistence_ok": True,
                "persistence_error": None,
                "trace": trace,
            }
        except Exception as exc:
            # Never report silent success when persistence fails.
            result_state["db_write_status"] = "failed"
            return {
                "status": "persistence_failed",
                "thread_id": thread_id,
                "state": result_state,
                "decision": final_decision,
                "alternatives": sched_out["alternatives"],
                "moved": sched_out["moved"],
                "persisted": None,
                "persistence_ok": False,
                "persistence_error": f"{type(exc).__name__}: {exc}",
                "trace": trace,
            }

    def run_waiting_list_offer_cycle(
        self,
        *,
        service_date: str,
        waiting_id: str,
        customer_action: str,
        offer_ttl_minutes: int = 30,
        offer_time_iso: str | None = None,
        response_time_iso: str | None = None,
    ) -> dict[str, Any]:
        """Deliver a waiting-list offer and handle ONLY explicit 'accept' or 'decline'."""
        if not isinstance(customer_action, str):
            raise ValueError(
                f"Invalid customer_action {customer_action!r}. Must be 'accept' or 'decline'."
            )
        action = customer_action.strip().lower()
        if action not in VALID_OFFER_ACTIONS:
            raise ValueError(
                f"Unsupported customer_action '{customer_action}'. "
                "Only 'accept' and 'decline' are allowed (never defaulting to accept)."
            )

        offers = self.scheduling_engine.process_waiting_list(
            service_date,
            offer_ttl_minutes=offer_ttl_minutes,
            now_iso=offer_time_iso,
        )
        offer = next((o for o in offers if o["waiting_id"] == waiting_id), None)
        if offer is None or offer["status"] != "offered":
            return {
                "status": offer["status"] if offer else "not_found",
                "offer": offer,
                "decision": offer["decision"] if offer else None,
            }

        if action == "accept":
            decision = self.scheduling_engine.accept_waiting_list_offer(
                waiting_id,
                now_iso=response_time_iso,
            )
        else:
            decision = self.scheduling_engine.decline_waiting_list_offer(
                waiting_id,
                now_iso=response_time_iso,
            )

        entry = self.scheduling_engine.repo.get_waiting_entry(waiting_id) or {}
        decision_doc = {
            "call_id": f"WL-{waiting_id}",
            "visit_id": decision.target_visit_id or entry.get("assigned_visit_id") or "PENDING",
            "customer_id": entry.get("customer_id", "UNKNOWN"),
            "action": decision.action.value,
            "reason": decision.reason,
            "requires_human": decision.requires_human,
            "assigned_technician_id": decision.assigned_technician_id,
            "assigned_slot_code": decision.assigned_slot_code,
            "assigned_date": str(decision.assigned_date) if decision.assigned_date else None,
            "evaluated_rules": list(decision.evaluated_rules),
            "created_at": utc_now_iso(),
        }
        if self.decision_log_repo is not None:
            self.decision_log_repo.upsert_decision_log(decision_doc)

        return {
            "status": entry.get("waiting_status"),
            "offer": offer,
            "decision": decision,
        }
