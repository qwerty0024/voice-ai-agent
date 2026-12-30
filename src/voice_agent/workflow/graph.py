"""Coordinated LangGraph workflow for Phase 2 (Calling, Understanding, Safety, RAG, Handoff).

Important:
- Phase 3 (technician scheduling engine) is intentionally NOT implemented here.
- `build_workflow_graph()` compiles the real `langgraph.graph.StateGraph` with
  conditional routing, clarification loops, FAQ/RAG routing, `interrupt()`, and
  a `MemorySaver` checkpointer when `langgraph` is installed.
- `LocalWorkflowRunner` executes the exact same node functions, routing edges,
  in-memory checkpoints, and interrupt/resume flow so deterministic tests run
  even in environments where `langgraph` has not yet been installed.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from voice_agent.models.decision import AgentDecision, DecisionAction, EscalationReason
from voice_agent.models.safety import SafetySeverity
from voice_agent.rag.knowledge_base import answer_faq_question
from voice_agent.state.workflow_state import WorkflowState
from voice_agent.workflow.calling import handle_menu_response, utc_now_iso
from voice_agent.workflow.responses import get_response_message
from voice_agent.workflow.safety_guard import evaluate_entry_guard, evaluate_safety_guard
from voice_agent.workflow.understanding import (
    StructuredExtractorProtocol,
    understand_customer_message,
)


@dataclass
class WorkflowInterrupt:
    """Raised by `LocalWorkflowRunner` to mirror LangGraph's `interrupt()` pause."""

    thread_id: str
    node: str
    payload: dict[str, Any]
    checkpoint_state: dict[str, Any]


def faq_rag_node(state: dict[str, Any]) -> dict[str, Any]:
    """Answer grounded FAQ/pricing questions in customer language; escalate unsupported ones."""
    query = state.get("faq_query") or state.get("raw_transcript") or ""
    lang = state.get("language_detected") or state.get("preferred_language", "en")
    result = answer_faq_question(query, language=lang)
    turns = list(state.get("transcript_turns", []))

    if result.supported and result.answer:
        turns.append(
            {
                "speaker": "agent",
                "text": result.answer,
                "language": lang,
                "timestamp_iso": utc_now_iso(),
            }
        )
        return {
            "current_stage": "completed",
            "faq_query": query,
            "faq_supported": True,
            "faq_answer": result.answer,
            "faq_sources": result.sources,
            "transcript_turns": turns,
            "response_message": result.answer,
            "next_route": "end",
            "audit_log": [
                f"FAQ/RAG: answered from KB (score={result.score:.2f}, "
                f"sources={[s['id'] for s in result.sources]})"
            ],
        }

    lang = state.get("language_detected") or state.get("preferred_language", "en")
    msg_key = "repair_cost_unknown" if result.unknown_repair_cost else "faq_escalated"
    reason = (
        "Exact total repair cost is unknown before technician inspection; "
        "do not confuse inspection/service charge with total repair cost."
        if result.unknown_repair_cost
        else "FAQ question is not supported by the knowledge base; refusing to invent an answer."
    )
    decision = AgentDecision(
        action=DecisionAction.ESCALATE_TO_HUMAN,
        reason=reason,
        requires_human=True,
        escalation_reason=EscalationReason.LOW_EXTRACTION_CONFIDENCE,
        target_visit_id=state.get("visit_id"),
        evaluated_rules=[
            "rule_repair_cost_unknown_escalate"
            if result.unknown_repair_cost
            else "rule_faq_unsupported_escalate"
        ],
        customer_message_key=msg_key,
    )
    msg = get_response_message(msg_key, lang)
    turns.append(
        {
            "speaker": "agent",
            "text": msg,
            "language": lang,
            "timestamp_iso": utc_now_iso(),
        }
    )
    return {
        "current_stage": "human_handoff",
        "faq_query": query,
        "faq_supported": False,
        "faq_answer": None,
        "faq_sources": [],
        "transcript_turns": turns,
        "decision": decision,
        "requires_human_handoff": True,
        "response_message": msg,
        "next_route": "human_handoff",
        "audit_log": [f"FAQ/RAG: unsupported query (score={result.score:.2f}) -> human_handoff"],
    }


def build_handoff_document(state: dict[str, Any]) -> dict[str, Any]:
    """Build a MongoDB `human_handoffs`-compatible escalation ticket."""
    decision: AgentDecision | None = state.get("decision")
    safety = state.get("safety_flags")

    if safety is not None and safety.severity == SafetySeverity.CRITICAL:
        severity = "critical"
        queue = "urgent_safety"
    elif safety is not None and safety.has_safety_risk:
        severity = "high"
        queue = "safety_review"
    elif state.get("faq_supported") is False:
        severity = "low"
        queue = "faq_support"
    else:
        severity = "medium"
        queue = "general_support"

    reason_code = (
        decision.escalation_reason.value
        if decision is not None and decision.escalation_reason is not None
        else "human_review_required"
    )
    summary = (
        decision.reason
        if decision is not None
        else "Conversation escalated to human reviewer during Phase 2 workflow."
    )
    handoff_id = state.get("handoff_id") or f"HO-{uuid.uuid4().hex[:8].upper()}"

    return {
        "handoff_id": handoff_id,
        "call_id": state["call_id"],
        "visit_id": state["visit_id"],
        "customer_id": state["customer_id"],
        "reason_code": reason_code,
        "severity": severity,
        "status": "open",
        "summary": summary,
        "safety_flags": safety.model_dump() if safety is not None else {},
        "assigned_queue": queue,
        "resolution_notes": None,
        "created_at": utc_now_iso(),
        "resolved_at": None,
    }


def build_transcript_document(state: dict[str, Any]) -> dict[str, Any]:
    """Build a MongoDB `transcripts`-compatible document from workflow state."""
    turns = list(state.get("transcript_turns", []))
    full_text = "\n".join(f"{t['speaker']}: {t['text']}" for t in turns)
    return {
        "call_id": state["call_id"],
        "visit_id": state["visit_id"],
        "customer_id": state["customer_id"],
        "language_detected": state.get("language_detected")
        or state.get("preferred_language", "en"),
        "full_transcript": full_text or state.get("raw_transcript", ""),
        "turns": turns,
        "call_metadata": {
            "current_stage": state.get("current_stage"),
            "menu_option": state.get("menu_option"),
            "call_response_type": state.get("call_response_type"),
            "do_not_call_requested": state.get("do_not_call_requested", False),
            "requires_human_handoff": state.get("requires_human_handoff", False),
            "event_count": len(state.get("call_events", [])),
        },
        "created_at": utc_now_iso(),
    }


def apply_clarification_payload(state: dict[str, Any], prompt: str) -> dict[str, Any]:
    """Record clarification prompt and increment attempts."""
    attempts = int(state.get("clarification_attempts", 0)) + 1
    turns = list(state.get("transcript_turns", []))
    turns.append(
        {
            "speaker": "agent",
            "text": prompt,
            "language": "en",
            "timestamp_iso": utc_now_iso(),
        }
    )
    return {
        "current_stage": "clarification",
        "clarification_attempts": attempts,
        "clarification_prompt": prompt,
        "response_message": prompt,
        "transcript_turns": turns,
        "audit_log": [f"Clarification loop: attempt {attempts} prompted customer"],
    }


def finalize_handoff_resume(
    handoff_doc: dict[str, Any],
    resolution: dict[str, Any],
) -> dict[str, Any]:
    """Merge a human reviewer's resume payload into the handoff document and state."""
    updated_doc = {
        **handoff_doc,
        "status": resolution.get("status", "resolved"),
        "resolution_notes": resolution.get("resolution_notes"),
        "resolved_at": utc_now_iso(),
    }
    return {
        "current_stage": "escalated",
        "requires_human_handoff": True,
        "handoff_id": updated_doc["handoff_id"],
        "handoff_record": updated_doc,
        "handoff_resolution": resolution,
        "next_route": "end",
        "audit_log": [
            f"Human handoff {updated_doc['handoff_id']} resumed with status={updated_doc['status']}"
        ],
    }


# --- Conditional edge routing functions (shared by StateGraph & LocalWorkflowRunner) ---

def route_after_entry_guard(state: dict[str, Any]) -> str:
    return "end" if state.get("next_route") == "end" else "calling"


def route_after_calling(state: dict[str, Any]) -> str:
    return state.get("next_route", "safety_check")


def route_after_safety_guard(state: dict[str, Any]) -> str:
    route = state.get("next_route", "complete")
    if route in {"end", "complete"}:
        return "end"
    return route


def route_after_faq(state: dict[str, Any]) -> str:
    return "human_handoff" if state.get("next_route") == "human_handoff" else "end"


# --- Real LangGraph builder (requires `langgraph` package installed) ---

def create_checkpointer(
    *,
    use_postgres: bool = False,
    postgres_dsn: str | None = None,
    auto_setup: bool = True,
) -> Any:
    """Return a LangGraph checkpointer (`MemorySaver` for tests/offline, `PostgresSaver` for durable prod).

    When `use_postgres=True`, opens a `psycopg_pool.ConnectionPool` configured with
    `autocommit=True` and `prepare_threshold=0` as required by `PostgresSaver`, runs
    `saver.setup()` idempotently when `auto_setup=True`, and attaches the pool so
    callers can release it cleanly via `close_checkpointer(checkpointer)`.
    """
    if not use_postgres:
        from langgraph.checkpoint.memory import MemorySaver

        return MemorySaver()

    try:
        from langgraph.checkpoint.postgres import PostgresSaver
    except ImportError as exc:
        raise RuntimeError(
            "Durable PostgreSQL checkpointing requires `langgraph-checkpoint-postgres`. "
            "Install it in production or use `use_postgres=False` (MemorySaver) for tests."
        ) from exc

    try:
        from psycopg_pool import ConnectionPool
    except ImportError as exc:
        raise RuntimeError(
            "Durable PostgreSQL checkpointing requires `psycopg-pool`. "
            "Install it with `pip install -r requirements.txt`."
        ) from exc

    from voice_agent.config import get_settings

    dsn = postgres_dsn or get_settings().postgres_dsn
    pool = ConnectionPool(
        conninfo=dsn,
        max_size=10,
        open=True,
        kwargs={"autocommit": True, "prepare_threshold": 0},
    )
    try:
        saver = PostgresSaver(pool)
        if auto_setup:
            saver.setup()
        # Attach pool reference for deterministic cleanup on shutdown/reset.
        setattr(saver, "_voice_agent_pool", pool)
        return saver
    except Exception:
        pool.close()
        raise


def close_checkpointer(checkpointer: Any) -> None:
    """Safely close any connection pool attached to a PostgreSQL checkpointer."""
    pool = getattr(checkpointer, "_voice_agent_pool", None)
    if pool is not None:
        try:
            pool.close()
        except Exception:
            pass
        setattr(checkpointer, "_voice_agent_pool", None)


def build_workflow_graph(
    *,
    extractor: StructuredExtractorProtocol | None = None,
    checkpointer: Any = None,
) -> Any:
    """Compile the real LangGraph `StateGraph` with checkpointer and `interrupt()` support."""
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import interrupt

    def _entry_guard(state: WorkflowState) -> dict[str, Any]:
        return evaluate_entry_guard(dict(state))

    def _calling(state: WorkflowState) -> dict[str, Any]:
        return handle_menu_response(dict(state))

    def _understand(state: WorkflowState) -> dict[str, Any]:
        return understand_customer_message(dict(state), extractor=extractor)

    def _safety_guard(state: WorkflowState) -> dict[str, Any]:
        return evaluate_safety_guard(dict(state))

    def _faq_rag(state: WorkflowState) -> dict[str, Any]:
        return faq_rag_node(dict(state))

    def _clarification(state: WorkflowState) -> dict[str, Any]:
        prompt = state.get("clarification_prompt") or "Could you please clarify your request?"
        updates = apply_clarification_payload(dict(state), prompt)
        user_reply = interrupt({"type": "clarification", "prompt": prompt})
        turns = list(updates["transcript_turns"])
        turns.append(
            {
                "speaker": "customer",
                "text": str(user_reply),
                "language": state.get("language_detected") or "en",
                "timestamp_iso": utc_now_iso(),
            }
        )
        return {
            **updates,
            "raw_transcript": str(user_reply),
            "transcript_turns": turns,
            "needs_clarification": False,
        }

    def _human_handoff(state: WorkflowState) -> dict[str, Any]:
        handoff_doc = build_handoff_document(dict(state))
        resolution = interrupt({"type": "human_handoff", "handoff": handoff_doc})
        res_dict = resolution if isinstance(resolution, dict) else {"resolution_notes": str(resolution)}
        return finalize_handoff_resume(handoff_doc, res_dict)

    graph = StateGraph(WorkflowState)
    graph.add_node("entry_guard", _entry_guard)
    graph.add_node("calling", _calling)
    graph.add_node("detail_collection", _understand)
    graph.add_node("safety_check", _safety_guard)
    graph.add_node("faq_rag", _faq_rag)
    graph.add_node("clarification", _clarification)
    graph.add_node("human_handoff", _human_handoff)

    graph.add_edge(START, "entry_guard")
    graph.add_conditional_edges(
        "entry_guard",
        route_after_entry_guard,
        {"calling": "calling", "end": END},
    )
    graph.add_conditional_edges(
        "calling",
        route_after_calling,
        {
            "detail_collection": "detail_collection",
            "clarification": "clarification",
            "safety_check": "safety_check",
            "human_handoff": "human_handoff",
            "retry_menu": END,
            "no_answer_end": END,
        },
    )
    graph.add_edge("detail_collection", "safety_check")
    graph.add_conditional_edges(
        "safety_check",
        route_after_safety_guard,
        {
            "faq_rag": "faq_rag",
            "clarification": "clarification",
            "human_handoff": "human_handoff",
            "end": END,
        },
    )
    graph.add_conditional_edges(
        "faq_rag",
        route_after_faq,
        {"human_handoff": "human_handoff", "end": END},
    )
    # Clarification loops back through detail_collection -> safety_check.
    graph.add_edge("clarification", "detail_collection")
    graph.add_edge("human_handoff", END)

    return graph.compile(checkpointer=checkpointer or MemorySaver())


# --- Deterministic local runner mirroring StateGraph + MemorySaver + interrupt/resume ---

def _merge_state(state: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    """Merge node update into state respecting append-only `audit_log` and `errors` reducers."""
    merged = dict(state)
    for key, value in update.items():
        if key in {"audit_log", "errors"}:
            merged[key] = [*merged.get(key, []), *value]
        else:
            merged[key] = value
    return merged


class LocalWorkflowRunner:
    """In-memory runner executing the exact same nodes, routes, checkpoints, and interrupts.

    Used for offline deterministic tests and demos when `langgraph` is not yet installed.
    """

    def __init__(self, *, extractor: StructuredExtractorProtocol | None = None) -> None:
        self.extractor = extractor
        self.checkpoints: dict[str, dict[str, Any]] = {}

    def run(
        self,
        initial_state: dict[str, Any],
        *,
        thread_id: str,
    ) -> dict[str, Any] | WorkflowInterrupt:
        state = dict(initial_state)
        self.checkpoints[thread_id] = state
        return self._drive(thread_id=thread_id, state=state, start_node="entry_guard")

    def resume(
        self,
        *,
        thread_id: str,
        resume_value: Any,
        interrupt_node: str,
    ) -> dict[str, Any] | WorkflowInterrupt:
        if thread_id not in self.checkpoints:
            raise KeyError(f"No checkpoint found for thread_id={thread_id}")
        state = dict(self.checkpoints[thread_id])

        if interrupt_node == "clarification":
            turns = list(state.get("transcript_turns", []))
            turns.append(
                {
                    "speaker": "customer",
                    "text": str(resume_value),
                    "language": state.get("language_detected") or "en",
                    "timestamp_iso": utc_now_iso(),
                }
            )
            state = _merge_state(
                state,
                {
                    "raw_transcript": str(resume_value),
                    "transcript_turns": turns,
                    "needs_clarification": False,
                    "audit_log": ["Clarification resumed with customer follow-up"],
                },
            )
            self.checkpoints[thread_id] = state
            return self._drive(thread_id=thread_id, state=state, start_node="detail_collection")

        if interrupt_node == "human_handoff":
            handoff_doc = state.get("handoff_record") or build_handoff_document(state)
            res_dict = (
                resume_value
                if isinstance(resume_value, dict)
                else {"resolution_notes": str(resume_value)}
            )
            state = _merge_state(state, finalize_handoff_resume(handoff_doc, res_dict))
            self.checkpoints[thread_id] = state
            return state

        raise ValueError(f"Unsupported interrupt node: {interrupt_node}")

    def _drive(
        self,
        *,
        thread_id: str,
        state: dict[str, Any],
        start_node: str,
    ) -> dict[str, Any] | WorkflowInterrupt:
        node: str | None = start_node
        guard = 0
        while node is not None:
            guard += 1
            if guard > 25:
                raise RuntimeError("Workflow loop guard exceeded 25 transitions.")

            if node == "entry_guard":
                state = _merge_state(state, evaluate_entry_guard(state))
                self.checkpoints[thread_id] = state
                next_step = route_after_entry_guard(state)
                node = None if next_step == "end" else next_step

            elif node == "calling":
                state = _merge_state(state, handle_menu_response(state))
                self.checkpoints[thread_id] = state
                next_step = route_after_calling(state)
                node = None if next_step in {"retry_menu", "no_answer_end"} else next_step

            elif node == "detail_collection":
                state = _merge_state(
                    state,
                    understand_customer_message(state, extractor=self.extractor),
                )
                self.checkpoints[thread_id] = state
                node = "safety_check"

            elif node == "safety_check":
                state = _merge_state(state, evaluate_safety_guard(state))
                self.checkpoints[thread_id] = state
                next_step = route_after_safety_guard(state)
                node = None if next_step == "end" else next_step

            elif node == "faq_rag":
                state = _merge_state(state, faq_rag_node(state))
                self.checkpoints[thread_id] = state
                next_step = route_after_faq(state)
                node = None if next_step == "end" else next_step

            elif node == "clarification":
                prompt = state.get("clarification_prompt") or "Could you please clarify your request?"
                state = _merge_state(state, apply_clarification_payload(state, prompt))
                self.checkpoints[thread_id] = state
                return WorkflowInterrupt(
                    thread_id=thread_id,
                    node="clarification",
                    payload={"type": "clarification", "prompt": prompt},
                    checkpoint_state=state,
                )

            elif node == "human_handoff":
                handoff_doc = build_handoff_document(state)
                state = _merge_state(
                    state,
                    {
                        "current_stage": "human_handoff",
                        "handoff_id": handoff_doc["handoff_id"],
                        "handoff_record": handoff_doc,
                    },
                )
                self.checkpoints[thread_id] = state
                return WorkflowInterrupt(
                    thread_id=thread_id,
                    node="human_handoff",
                    payload={"type": "human_handoff", "handoff": handoff_doc},
                    checkpoint_state=state,
                )

            else:
                raise ValueError(f"Unknown workflow node: {node}")

        return state
