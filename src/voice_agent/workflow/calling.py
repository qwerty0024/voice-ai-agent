"""Deterministic calling workflow: 3-option menu, event logging, retries, and no-answer handling."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from voice_agent.models.intent import CustomerIntent
from voice_agent.workflow.responses import get_response_message

MENU_PROMPT: str = (
    "Welcome to Home Appliance Service. Please choose an option:\n"
    "  1 - Confirm your appointment\n"
    "  2 - Cancel your appointment\n"
    "  3 - Reschedule your appointment"
)

# Strict mapping for the three menu choices requested in Phase 2.
MENU_OPTIONS: dict[str, tuple[str, CustomerIntent]] = {
    "1": ("confirm", CustomerIntent.CONFIRM),
    "2": ("cancel", CustomerIntent.CANCEL),
    "3": ("reschedule", CustomerIntent.RESCHEDULE),
}


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def build_call_event(
    *,
    call_id: str,
    sequence_no: int,
    visit_id: str,
    customer_id: str,
    response_type: str,
    menu_option: str | None = None,
    language_detected: str | None = None,
    transcript_mongo_id: str | None = None,
) -> dict[str, Any]:
    """Build a call-response event dict matching PostgreSQL `call_responses` columns."""
    return {
        "call_id": call_id,
        "sequence_no": sequence_no,
        "visit_id": visit_id,
        "customer_id": customer_id,
        "menu_option": menu_option,
        "response_type": response_type,
        "language_detected": language_detected,
        "transcript_mongo_id": transcript_mongo_id,
        "recorded_at": utc_now_iso(),
    }


def _next_sequence_no(events: list[dict[str, Any]]) -> int:
    return len(events) + 1


def handle_menu_response(
    state: dict[str, Any],
    *,
    user_input: str | None = None,
) -> dict[str, Any]:
    """Process one deterministic menu/call-response step and record every event.

    Preserves `current_visit_status` unchanged on `no_answer`, `invalid_input`, and `retry`.
    """
    events = list(state.get("call_events", []))
    turns = list(state.get("transcript_turns", []))
    attempts = int(state.get("menu_attempts", 0))
    max_retries = int(state.get("max_menu_retries", 2))
    call_id = state["call_id"]
    visit_id = state["visit_id"]
    customer_id = state["customer_id"]
    lang = state.get("language_detected") or state.get("preferred_language", "en")

    # Determine raw input from explicit parameter, menu_option, or natural-language raw_transcript.
    if user_input is not None:
        raw_value: str | None = user_input
    elif state.get("menu_option") is not None:
        raw_value = state.get("menu_option")
    elif (state.get("raw_transcript") or "").strip():
        raw_value = state["raw_transcript"]
    else:
        raw_value = None
    cleaned = raw_value.strip() if isinstance(raw_value, str) else ""

    # Record the deterministic prompt turn once at the start of the call.
    if not turns:
        turns.append(
            {
                "speaker": "system",
                "text": MENU_PROMPT,
                "language": "en",
                "timestamp_iso": utc_now_iso(),
            }
        )

    # Case 1: No answer / timeout
    if raw_value is None or cleaned.lower() in {"no_answer", "timeout", ""}:
        response_type = "timeout" if cleaned.lower() == "timeout" else "no_answer"
        events.append(
            build_call_event(
                call_id=call_id,
                sequence_no=_next_sequence_no(events),
                visit_id=visit_id,
                customer_id=customer_id,
                menu_option="timeout",
                response_type=response_type,
                language_detected=lang,
            )
        )
        return {
            "current_stage": "no_answer_preserved",
            "menu_option": "timeout",
            "call_response_type": response_type,
            "call_events": events,
            "transcript_turns": turns,
            # Appointment status is explicitly preserved on no answer.
            "current_visit_status": state.get("current_visit_status", "scheduled"),
            "next_route": "no_answer_end",
            "response_message": get_response_message(
                "no_answer_preserved",
                lang,
                status=state.get("current_visit_status", "scheduled"),
            ),
            "audit_log": [
                f"Calling workflow: recorded {response_type} event "
                f"(status preserved as {state.get('current_visit_status', 'scheduled')})"
            ],
        }

    # Case 2: Valid menu option (1 = confirm, 2 = cancel, 3 = reschedule)
    if cleaned in MENU_OPTIONS:
        response_type, _intent = MENU_OPTIONS[cleaned]
        events.append(
            build_call_event(
                call_id=call_id,
                sequence_no=_next_sequence_no(events),
                visit_id=visit_id,
                customer_id=customer_id,
                menu_option=cleaned,
                response_type=response_type,
                language_detected=lang,
            )
        )
        turns.append(
            {
                "speaker": "customer",
                "text": cleaned,
                "language": lang,
                "timestamp_iso": utc_now_iso(),
            }
        )
        # Multi-turn rule:
        #   - If customer already supplied natural-language follow-up in `raw_transcript`,
        #     go straight to `detail_collection` so we extract & verify intent/details.
        #   - After pressing 1 (Confirm): ask about appliance problem, landmark, and preferred time.
        #   - After pressing 3 (Reschedule): collect rescheduling details.
        #   - After pressing 2 (Cancel): proceed to safety_check (completes unless hazard/DNC).
        has_transcript = bool((state.get("raw_transcript") or "").strip())
        if has_transcript:
            return {
                "current_stage": "detail_collection",
                "menu_option": cleaned,
                "initial_menu_choice": response_type,
                "call_response_type": response_type,
                "call_events": events,
                "transcript_turns": turns,
                "awaiting_follow_up": False,
                "next_route": "detail_collection",
                "audit_log": [
                    f"Calling workflow: valid menu option '{cleaned}' -> {response_type} "
                    "(with utterance -> detail_collection)"
                ],
            }

        if cleaned in {"1", "3"}:
            prompt_key = "confirm_follow_up" if cleaned == "1" else "reschedule_follow_up"
            follow_up_prompt = get_response_message(prompt_key, lang)
            return {
                "current_stage": "clarification",
                "menu_option": cleaned,
                "initial_menu_choice": response_type,
                "call_response_type": response_type,
                "call_events": events,
                "transcript_turns": turns,
                "awaiting_follow_up": True,
                "clarification_prompt": follow_up_prompt,
                "response_message": follow_up_prompt,
                "next_route": "clarification",
                "audit_log": [
                    f"Calling workflow: valid menu option '{cleaned}' -> {response_type}; "
                    "prompting customer for follow-up details (multi-turn)"
                ],
            }

        return {
            "current_stage": "calling",
            "menu_option": cleaned,
            "initial_menu_choice": response_type,
            "call_response_type": response_type,
            "call_events": events,
            "transcript_turns": turns,
            "awaiting_follow_up": False,
            "next_route": "safety_check",
            "audit_log": [
                f"Calling workflow: valid menu option '{cleaned}' -> {response_type}"
            ],
        }

    # Case 3: Single-digit invalid DTMF key (e.g., '4', '5', '7', '#', '*')
    if len(cleaned) == 1 and not cleaned.isalpha():
        attempts += 1
        events.append(
            build_call_event(
                call_id=call_id,
                sequence_no=_next_sequence_no(events),
                visit_id=visit_id,
                customer_id=customer_id,
                menu_option="invalid",
                response_type="invalid_input",
                language_detected=lang,
            )
        )
        turns.append(
            {
                "speaker": "customer",
                "text": cleaned,
                "language": lang,
                "timestamp_iso": utc_now_iso(),
            }
        )
        if attempts <= max_retries:
            events.append(
                build_call_event(
                    call_id=call_id,
                    sequence_no=_next_sequence_no(events),
                    visit_id=visit_id,
                    customer_id=customer_id,
                    menu_option=None,
                    response_type="retry",
                    language_detected=lang,
                )
            )
            return {
                "current_stage": "calling",
                "menu_option": "invalid",
                "call_response_type": "invalid_input",
                "menu_attempts": attempts,
                "call_events": events,
                "transcript_turns": turns,
                "response_message": get_response_message("invalid_menu", lang, choice=cleaned),
                "next_route": "retry_menu",
                "audit_log": [
                    f"Calling workflow: invalid key '{cleaned}', retry {attempts}/{max_retries}"
                ],
            }

        return {
            "current_stage": "human_handoff",
            "menu_option": "invalid",
            "call_response_type": "invalid_input",
            "menu_attempts": attempts,
            "call_events": events,
            "transcript_turns": turns,
            "requires_human_handoff": True,
            "next_route": "human_handoff",
            "response_message": (
                "We could not recognize your menu selection. Connecting you to a human agent."
            ),
            "audit_log": [
                f"Calling workflow: max invalid menu retries reached ({attempts}), escalating"
            ],
        }

    # Case 4: Natural-language utterance (English, Hindi, Hinglish, mixed) -> LLM extraction
    turns.append(
        {
            "speaker": "customer",
            "text": cleaned,
            "language": lang,
            "timestamp_iso": utc_now_iso(),
        }
    )
    return {
        "current_stage": "detail_collection",
        "raw_transcript": cleaned,
        "call_events": events,
        "transcript_turns": turns,
        "next_route": "detail_collection",
        "audit_log": ["Calling workflow: routed natural-language response to detail collection"],
    }
