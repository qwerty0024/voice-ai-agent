"""Deterministic safety guard and priority router.

Priority order (strict):
  1. Persistent do-not-call block (`customer_do_not_call == True`)
  2. Live do-not-call opt-out request (`do_not_call_requested`, intent, or keywords)
  3. Urgent safety hazards (burning smell, smoke, sparks, gas leak, fire, shock)
  4. Unclear / low-confidence cases -> human review
  5. FAQ / RAG questions -> grounded KB retrieval
  6. Clarification loop -> missing/vague details
  7. Ready for Phase 3 decision/scheduling handoff
"""

from __future__ import annotations

import re
from typing import Any

from voice_agent.models.decision import AgentDecision, DecisionAction, EscalationReason
from voice_agent.models.intent import CustomerIntent
from voice_agent.models.safety import SafetyFlags, SafetyFlagType, SafetySeverity
from voice_agent.policies import can_place_automated_call, resolve_priority_route
from voice_agent.workflow.calling import build_call_event
from voice_agent.workflow.responses import get_response_message
from voice_agent.workflow.understanding import LOW_CONFIDENCE_THRESHOLD

# Deterministic multilingual keyword backstop (English + Hinglish + Hindi).
_DNC_PATTERNS = (
    r"\bdo\s+not\s+call\b",
    r"\bdon'?t\s+call\b",
    r"\bstop\s+calling\b",
    r"\bcall\s+mat\s+karo\b",
    r"\bcall\s+mat\s+karna\b",
    r"\bno\s+more\s+calls\b",
    r"कॉल मत कर",
    r"फोन मत कर",
)

_SAFETY_KEYWORD_MAP: tuple[tuple[str, SafetyFlagType, SafetySeverity], ...] = (
    (r"\bburning\s+smell\b", SafetyFlagType.BURNING_SMELL, SafetySeverity.CRITICAL),
    (r"\bjalne\s+ki\s+(boo|badbu|smell)\b", SafetyFlagType.BURNING_SMELL, SafetySeverity.CRITICAL),
    (r"जलने की बदबू|जलने की गंध", SafetyFlagType.BURNING_SMELL, SafetySeverity.CRITICAL),
    (r"\bsmoke\b|\bdhua\b|धुआं|धुआँ", SafetyFlagType.SMOKE_OR_FIRE, SafetySeverity.CRITICAL),
    (r"\bfire\b|\baag\b|आग", SafetyFlagType.SMOKE_OR_FIRE, SafetySeverity.CRITICAL),
    (r"\bspark(s|ing)?\b|चिंगारी", SafetyFlagType.ELECTRICAL_SPARK, SafetySeverity.CRITICAL),
    (r"\bgas\s+leak\b|गैस लीक", SafetyFlagType.GAS_LEAK, SafetySeverity.CRITICAL),
    (r"\belectric\s+shock\b|\bcurrent\s+lag\b|करंट लग", SafetyFlagType.ELECTRIC_SHOCK, SafetySeverity.CRITICAL),
    (r"\bshort\s+circuit\b", SafetyFlagType.SHORT_CIRCUIT, SafetySeverity.CRITICAL),
)


def detect_dnc_phrase(text: str) -> bool:
    """Deterministic backstop detecting opt-out requests even if the LLM misses them."""
    lowered = text.lower()
    return any(re.search(pattern, lowered) for pattern in _DNC_PATTERNS)


def detect_safety_hazards(text: str) -> SafetyFlags:
    """Deterministic multilingual safety hazard backstop."""
    lowered = text.lower()
    found_flags: list[SafetyFlagType] = []
    evidence: list[str] = []
    highest_severity = SafetySeverity.NONE

    for pattern, flag_type, severity in _SAFETY_KEYWORD_MAP:
        match = re.search(pattern, lowered)
        if match:
            if flag_type not in found_flags:
                found_flags.append(flag_type)
            evidence.append(match.group(0))
            if severity == SafetySeverity.CRITICAL:
                highest_severity = SafetySeverity.CRITICAL
            elif highest_severity == SafetySeverity.NONE:
                highest_severity = severity

    return SafetyFlags(
        has_safety_risk=bool(found_flags),
        flags=found_flags,
        severity=highest_severity,
        evidence_snippets=evidence,
        immediate_action_required=(highest_severity == SafetySeverity.CRITICAL),
    )


def merge_safety_flags(existing: SafetyFlags | None, detected: SafetyFlags) -> SafetyFlags:
    """Combine LLM-extracted safety flags with deterministic keyword-detected flags."""
    if existing is None:
        return detected
    merged_flags = list(dict.fromkeys([*existing.flags, *detected.flags]))
    merged_evidence = list(dict.fromkeys([*existing.evidence_snippets, *detected.evidence_snippets]))
    severity = existing.severity
    if detected.severity == SafetySeverity.CRITICAL:
        severity = SafetySeverity.CRITICAL
    elif detected.severity == SafetySeverity.WARNING and severity == SafetySeverity.NONE:
        severity = SafetySeverity.WARNING
    return SafetyFlags(
        has_safety_risk=bool(merged_flags or existing.has_safety_risk or detected.has_safety_risk),
        flags=merged_flags,
        severity=severity,
        evidence_snippets=merged_evidence,
        immediate_action_required=(
            existing.immediate_action_required
            or detected.immediate_action_required
            or severity == SafetySeverity.CRITICAL
        ),
    )


def evaluate_entry_guard(state: dict[str, Any]) -> dict[str, Any]:
    """Block outbound automated calls immediately for persistent do-not-call customers."""
    if not can_place_automated_call(bool(state.get("customer_do_not_call", False))):
        decision = AgentDecision(
            action=DecisionAction.NO_ACTION,
            reason="Automated call blocked because customer has do_not_call = TRUE.",
            requires_human=False,
            target_visit_id=state.get("visit_id"),
            evaluated_rules=["guard_persistent_do_not_call"],
            customer_message_key="do_not_call_blocked",
        )
        return {
            "current_stage": "do_not_call_blocked",
            "decision": decision,
            "next_route": "end",
            "response_message": get_response_message(
                "do_not_call_blocked",
                state.get("preferred_language", "en"),
            ),
            "audit_log": ["Entry guard: blocked outbound call (customer_do_not_call=True)"],
        }
    return {
        "current_stage": "calling",
        "next_route": "calling",
        "audit_log": ["Entry guard: customer eligible for automated call"],
    }


def evaluate_safety_guard(state: dict[str, Any]) -> dict[str, Any]:
    """Apply strict priority guard: do-not-call -> safety hazard -> unclear -> FAQ -> clarify."""
    transcript = state.get("raw_transcript") or ""
    lang = state.get("language_detected") or state.get("preferred_language", "en")
    dnc_keyword_hit = detect_dnc_phrase(transcript)
    dnc_requested = bool(state.get("do_not_call_requested", False) or dnc_keyword_hit)

    keyword_safety = detect_safety_hazards(transcript)
    merged_safety = merge_safety_flags(state.get("safety_flags"), keyword_safety)

    probe_state = {
        **state,
        "do_not_call_requested": dnc_requested,
        "safety_flags": merged_safety,
    }
    priority = resolve_priority_route(probe_state)

    # 1) Do-not-call (persistent or live request) ALWAYS wins.
    if priority in {"do_not_call_blocked", "do_not_call_opt_out"}:
        events = list(state.get("call_events", []))
        if priority == "do_not_call_opt_out":
            events.append(
                build_call_event(
                    call_id=state["call_id"],
                    sequence_no=len(events) + 1,
                    visit_id=state["visit_id"],
                    customer_id=state["customer_id"],
                    response_type="do_not_call",
                    language_detected=state.get("language_detected"),
                )
            )
        decision = AgentDecision(
            action=DecisionAction.MARK_DO_NOT_CALL,
            reason="Customer requested do-not-call; takes highest priority over all routing.",
            requires_human=False,
            target_visit_id=state.get("visit_id"),
            evaluated_rules=["rule_do_not_call_highest_priority"],
            customer_message_key="do_not_call_confirmed",
        )
        return {
            "current_stage": "completed",
            "do_not_call_requested": True,
            "safety_flags": merged_safety,
            "call_events": events,
            "decision": decision,
            "requires_human_handoff": False,
            "next_route": "end",
            "response_message": get_response_message("do_not_call_confirmed", lang),
            "audit_log": [f"Safety guard: {priority} (highest priority, halting scheduling)"],
        }

    # 2) Urgent safety hazard -> block ordinary scheduling and escalate to human handoff.
    if priority == "safety_escalation":
        decision = AgentDecision(
            action=DecisionAction.ESCALATE_TO_HUMAN,
            reason=(
                "Urgent appliance safety hazard detected "
                f"({', '.join(f.value for f in merged_safety.flags) or 'hazard'}). "
                "Ordinary scheduling is blocked."
            ),
            requires_human=True,
            escalation_reason=EscalationReason.SAFETY_HAZARD,
            target_visit_id=state.get("visit_id"),
            evaluated_rules=["rule_do_not_call_check", "rule_safety_hazard_block_scheduling"],
            customer_message_key="urgent_safety_escalation",
        )
        return {
            "current_stage": "human_handoff",
            "safety_flags": merged_safety,
            "decision": decision,
            "requires_human_handoff": True,
            "next_route": "human_handoff",
            "response_message": get_response_message("urgent_safety_escalation", lang),
            "audit_log": [
                f"Safety guard: CRITICAL/WARNING hazard detected ({merged_safety.flags}); "
                "blocked ordinary scheduling -> human_handoff"
            ],
        }

    extracted = state.get("extracted_info")
    # 3) Explicit human request or very low confidence / unknown intent -> human review
    updated_events = list(state.get("call_events", []))
    updated_response_type = state.get("call_response_type")
    if extracted is not None:
        intent = extracted.intent_result.intent
        confidence = extracted.extraction_confidence

        # Multi-turn intent change detection:
        # e.g., customer pressed 1 (confirm), then said "Actually, I will not be home" (cancel/reschedule).
        intent_to_event = {
            CustomerIntent.CONFIRM: "confirm",
            CustomerIntent.CANCEL: "cancel",
            CustomerIntent.RESCHEDULE: "reschedule",
        }
        if intent in intent_to_event and intent_to_event[intent] != updated_response_type:
            new_type = intent_to_event[intent]
            updated_response_type = new_type
            updated_events.append(
                build_call_event(
                    call_id=state["call_id"],
                    sequence_no=len(updated_events) + 1,
                    visit_id=state["visit_id"],
                    customer_id=state["customer_id"],
                    menu_option=state.get("menu_option"),
                    response_type=new_type,
                    language_detected=lang,
                )
            )

        if intent == CustomerIntent.REQUEST_HUMAN:
            return {
                "current_stage": "human_handoff",
                "safety_flags": merged_safety,
                "requires_human_handoff": True,
                "next_route": "human_handoff",
                "decision": AgentDecision(
                    action=DecisionAction.ESCALATE_TO_HUMAN,
                    reason="Customer explicitly requested a human agent.",
                    requires_human=True,
                    escalation_reason=EscalationReason.CUSTOMER_REQUESTED_HUMAN,
                    target_visit_id=state.get("visit_id"),
                    evaluated_rules=["rule_customer_requested_human"],
                ),
                "audit_log": ["Safety guard: customer requested human -> human_handoff"],
            }

        if intent == CustomerIntent.FAQ_QUESTION:
            return {
                "current_stage": "faq_rag",
                "safety_flags": merged_safety,
                "next_route": "faq_rag",
                "faq_query": extracted.faq_question or transcript,
                "audit_log": ["Safety guard: routed FAQ/price question to grounded RAG"],
            }

        if (
            intent == CustomerIntent.UNKNOWN
            or confidence < LOW_CONFIDENCE_THRESHOLD
        ):
            return {
                "current_stage": "human_handoff",
                "safety_flags": merged_safety,
                "requires_human_handoff": True,
                "next_route": "human_handoff",
                "decision": AgentDecision(
                    action=DecisionAction.ESCALATE_TO_HUMAN,
                    reason=f"Unclear request (intent={intent.value}, confidence={confidence:.2f}).",
                    requires_human=True,
                    escalation_reason=EscalationReason.LOW_EXTRACTION_CONFIDENCE,
                    target_visit_id=state.get("visit_id"),
                    evaluated_rules=["rule_low_confidence_escalate"],
                ),
                "audit_log": [
                    f"Safety guard: unclear request (intent={intent.value}, conf={confidence:.2f}) "
                    "-> human_handoff"
                ],
            }

        # Phase 3 scheduling interface hook:
        # When Phase 3 reports `requested_slot_available = False`, escalate cleanly
        # instead of double-booking or pretending the slot is confirmed.
        if (
            intent == CustomerIntent.RESCHEDULE
            and state.get("requested_slot_available") is False
            and extracted.preferred_slot_code is not None
        ):
            decision = AgentDecision(
                action=DecisionAction.ESCALATE_TO_HUMAN,
                reason=(
                    f"Requested slot {extracted.preferred_slot_code} is full "
                    "(Phase 3 scheduling interface handoff)."
                ),
                requires_human=True,
                escalation_reason=EscalationReason.NO_AVAILABLE_SLOTS,
                target_visit_id=state.get("visit_id"),
                evaluated_rules=["rule_requested_slot_full_handoff"],
                customer_message_key="slot_full_handoff",
            )
            return {
                "current_stage": "human_handoff",
                "safety_flags": merged_safety,
                "call_events": updated_events,
                "call_response_type": updated_response_type,
                "requires_human_handoff": True,
                "decision": decision,
                "next_route": "human_handoff",
                "response_message": get_response_message(
                    "slot_full_handoff",
                    lang,
                    slot=extracted.preferred_slot_code,
                ),
                "audit_log": [
                    f"Safety guard: requested slot {extracted.preferred_slot_code} is full -> human_handoff"
                ],
            }

    # 4) Missing details or vague time -> clarification loop
    if state.get("needs_clarification", False):
        clar_attempts = int(state.get("clarification_attempts", 0))
        max_clar = int(state.get("max_clarification_attempts", 2))
        if clar_attempts >= max_clar:
            return {
                "current_stage": "human_handoff",
                "safety_flags": merged_safety,
                "call_events": updated_events,
                "call_response_type": updated_response_type,
                "requires_human_handoff": True,
                "next_route": "human_handoff",
                "decision": AgentDecision(
                    action=DecisionAction.ESCALATE_TO_HUMAN,
                    reason="Clarification retry limit reached.",
                    requires_human=True,
                    escalation_reason=EscalationReason.LOW_EXTRACTION_CONFIDENCE,
                    target_visit_id=state.get("visit_id"),
                    evaluated_rules=["rule_clarification_exhausted"],
                ),
                "audit_log": ["Safety guard: max clarification attempts reached -> human_handoff"],
            }
        return {
            "current_stage": "clarification",
            "safety_flags": merged_safety,
            "call_events": updated_events,
            "call_response_type": updated_response_type,
            "next_route": "clarification",
            "audit_log": ["Safety guard: missing/vague info -> clarification loop"],
        }

    # 5) Otherwise Phase 2 understanding is complete (ready for Phase 3 scheduling).
    intent_note = (
        f"intent_updated_to={updated_response_type}"
        if updated_response_type != state.get("call_response_type")
        else f"response_type={updated_response_type}"
    )
    return {
        "current_stage": "completed",
        "safety_flags": merged_safety,
        "call_events": updated_events,
        "call_response_type": updated_response_type,
        "next_route": "complete",
        "audit_log": [
            f"Safety guard: passed ({intent_note}); Phase 2 complete (Phase 3 scheduling deferred)"
        ],
    }
