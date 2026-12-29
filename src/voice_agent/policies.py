"""Pure Phase 1 guardrail policies (no LLM calls, no Phase 2 graph execution)."""

from __future__ import annotations

from typing import Any, Literal

from voice_agent.models.intent import CustomerIntent

PriorityRoute = Literal[
    "do_not_call_blocked",
    "do_not_call_opt_out",
    "safety_escalation",
    "standard_workflow",
]


def can_place_automated_call(customer_do_not_call: bool) -> bool:
    """Block future automated outbound calls when the customer opted out."""
    return not customer_do_not_call


def resolve_priority_route(state: dict[str, Any]) -> PriorityRoute:
    """Evaluate highest-priority deterministic routing guards.

    Do-not-call requests and persistent do-not-call flags ALWAYS take priority
    over every other route (including scheduling, rescheduling, and retries).
    """
    if state.get("customer_do_not_call", False):
        return "do_not_call_blocked"

    extracted = state.get("extracted_info")
    extracted_intent = extracted.intent_result.intent if extracted is not None else None
    if (
        state.get("do_not_call_requested", False)
        or state.get("call_response_type") == "do_not_call"
        or extracted_intent == CustomerIntent.DO_NOT_CALL
    ):
        return "do_not_call_opt_out"

    safety_flags = state.get("safety_flags")
    if safety_flags is not None and safety_flags.has_safety_risk:
        return "safety_escalation"

    return "standard_workflow"
