"""Single multilingual LangChain LLM extraction step into structured Pydantic output.

Supports English, Hindi (Devanagari), Romanized Hindi (Hinglish), and mixed-language
customer responses. Never hardcodes API keys; accepts an injected runnable LLM for
deterministic tests.
"""

from __future__ import annotations

import os
import re
from typing import Any, Protocol

from voice_agent.models.customer import ExtractedCustomerInfo
from voice_agent.models.intent import CustomerIntent
from voice_agent.workflow.responses import get_response_message

LOW_CONFIDENCE_THRESHOLD: float = 0.65

MULTILINGUAL_EXTRACTION_SYSTEM_PROMPT = """You are a multilingual information extraction assistant for Home Appliance Service.
Extract structured customer appointment details from English, Hindi (Devanagari),
Romanized Hindi (Hinglish), or mixed-language text.

Rules:
- Populate `intent_result` accurately (confirm, cancel, reschedule, faq_question, do_not_call, safety_emergency, request_human, report_new_issue, request_callback, unknown).
- Extract `appliance_details` (appliance type, problem/issue summary, symptoms) if mentioned.
- Extract `landmark` (and `address_notes`) if mentioned.
- Extract `preferred_date`, `preferred_slot_code` (SLOT_1 09:00-11:00, SLOT_2 11:30-13:30, SLOT_3 14:30-16:30, SLOT_4 17:00-19:00), and `preferred_time_text`.
- Set `is_vague_time=True` if the customer gave an imprecise time (e.g., "shaam ko", "kal subah kabhi bhi", "evening", "later", "anytime") without an exact slot window.
- Set `safety_flags` whenever the customer mentions burning smell, smoke, sparks, fire, gas leak, electric shock, or short circuit (in ANY language, e.g., "jalne ki boo", "dhua", "spark", "current lag raha hai").
- Do NOT invent missing details or prices. List missing required fields in `missing_fields`.
"""

# Vague time expressions across English, Hindi, and Romanized Hindi (Hinglish).
_VAGUE_TIME_PATTERNS = (
    r"\banytime\b",
    r"\bsometime\b",
    r"\blater\b",
    r"\bwhenever\b",
    r"\bmaybe\s+(morning|afternoon|evening)\b",
    r"\b(morning|afternoon|evening)\b",
    r"\b(after|before)\s+(lunch|dinner|breakfast)\b",
    r"\bshaam(\s+ko)?\b",
    r"\bsubah(\s+ko)?\b",
    r"\bdopahar(\s+ko)?\b",
    r"\braat(\s+ko)?\b",
    r"\blunch\s+ke\s+baad\b",
    r"\bkabhi\s+bhi\b",
    r"\bbaad\s+mein\b",
    r"शाम",
    r"सुबह",
    r"दोपहर",
    r"कभी भी",
)


class StructuredExtractorProtocol(Protocol):
    """Protocol implemented by LangChain structured-output runnables or fake test LLMs."""

    def invoke(self, input_messages: Any) -> ExtractedCustomerInfo:
        ...


def is_vague_time_phrase(text: str | None) -> bool:
    """Detect non-specific English/Hindi/Hinglish time phrases when no slot code is known."""
    if not text:
        return False
    lowered = text.lower()
    # Explicit clock windows (e.g. "5 to 7", "17:00", "slot 4") are NOT vague.
    if re.search(r"\b(slot[_\s]?[1-4]|\d{1,2}:\d{2}|\d{1,2}\s*(to|-)\s*\d{1,2})\b", lowered):
        return False
    return any(re.search(pattern, lowered) for pattern in _VAGUE_TIME_PATTERNS)


def build_langchain_extractor(
    model_name: str | None = None,
    provider: str | None = None,
) -> StructuredExtractorProtocol:
    """Lazily construct a real LangChain structured-output extractor.

    Reads provider/model/credentials strictly from environment variables (never hardcoded):
      - `VOICE_AGENT_LLM_PROVIDER` (default: `openai`)
      - `VOICE_AGENT_LLM_MODEL` (default: `gpt-4o-mini`)
      - `OPENAI_API_KEY` (required when provider is `openai`)
    """
    chosen_provider = (provider or os.getenv("VOICE_AGENT_LLM_PROVIDER", "openai")).strip().lower()
    if chosen_provider != "openai":
        raise RuntimeError(
            f"Unsupported VOICE_AGENT_LLM_PROVIDER='{chosen_provider}'. "
            "Supported provider in Phase 2 is 'openai'. "
            "Inject a custom fake/adapter extractor for tests."
        )

    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "Missing OPENAI_API_KEY environment variable. Set it in `.env` "
            "(never hardcode API keys) or inject a fake LLM extractor for tests."
        )

    try:
        from langchain_openai import ChatOpenAI
    except ImportError as exc:
        raise RuntimeError(
            "langchain-openai is not installed. Run `pip install -r requirements.txt`."
        ) from exc

    chosen_model = model_name or os.getenv("VOICE_AGENT_LLM_MODEL", "gpt-4o-mini")
    llm = ChatOpenAI(model=chosen_model, temperature=0.0)
    return llm.with_structured_output(ExtractedCustomerInfo)


def build_extraction_messages(transcript: str, preferred_language: str = "en") -> list[dict[str, str]]:
    """Build standard LangChain-compatible chat messages for the single extraction call."""
    return [
        {"role": "system", "content": MULTILINGUAL_EXTRACTION_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"Preferred language hint: {preferred_language}\n"
                f"Customer message: {transcript}"
            ),
        },
    ]


def apply_post_extraction_checks(
    extracted: ExtractedCustomerInfo,
    raw_transcript: str,
) -> ExtractedCustomerInfo:
    """Apply deterministic missing-field and vague-time checks on top of LLM output."""
    missing = list(extracted.missing_fields)
    is_vague = extracted.is_vague_time

    time_text = extracted.preferred_time_text or raw_transcript
    if (
        extracted.intent_result.intent == CustomerIntent.RESCHEDULE
        and extracted.preferred_slot_code is None
    ):
        if is_vague_time_phrase(time_text):
            is_vague = True
        if "preferred_slot_code" not in missing:
            missing.append("preferred_slot_code")

    if extracted.intent_result.intent == CustomerIntent.REPORT_NEW_ISSUE:
        if extracted.appliance_details is None and "appliance_details" not in missing:
            missing.append("appliance_details")

    needs_clarification = (
        extracted.needs_clarification
        or is_vague
        or len(missing) > 0
        or extracted.extraction_confidence < LOW_CONFIDENCE_THRESHOLD
    )

    return extracted.model_copy(
        update={
            "is_vague_time": is_vague,
            "missing_fields": missing,
            "needs_clarification": needs_clarification,
        }
    )


def understand_customer_message(
    state: dict[str, Any],
    *,
    extractor: StructuredExtractorProtocol | None = None,
) -> dict[str, Any]:
    """Run the single multilingual LLM extraction step and update shared workflow state."""
    transcript = (state.get("raw_transcript") or "").strip()
    if not transcript:
        return {
            "current_stage": "detail_collection",
            "needs_clarification": True,
            "missing_fields": ["customer_response"],
            "clarification_prompt": "Could you please repeat your request or choose 1, 2, or 3?",
            "audit_log": ["Understanding: empty transcript, flagged for clarification"],
        }

    runnable = extractor if extractor is not None else build_langchain_extractor()
    messages = build_extraction_messages(
        transcript=transcript,
        preferred_language=state.get("preferred_language", "en"),
    )
    raw_extracted = runnable.invoke(messages)
    if not isinstance(raw_extracted, ExtractedCustomerInfo):
        raw_extracted = ExtractedCustomerInfo.model_validate(raw_extracted)

    checked = apply_post_extraction_checks(raw_extracted, transcript)
    is_dnc = checked.intent_result.intent == CustomerIntent.DO_NOT_CALL
    faq_query = (
        checked.faq_question or transcript
        if checked.intent_result.intent == CustomerIntent.FAQ_QUESTION
        else None
    )

    clarification_prompt = None
    if checked.needs_clarification and not is_dnc and not checked.safety_flags.has_safety_risk:
        if checked.is_vague_time:
            clarification_prompt = get_response_message("clarify_slot", checked.language_detected)
        elif checked.missing_fields:
            clarification_prompt = get_response_message(
                "clarify_missing",
                checked.language_detected,
                fields=", ".join(checked.missing_fields),
            )
        else:
            clarification_prompt = get_response_message("clarify_generic", checked.language_detected)

    return {
        "current_stage": "detail_collection",
        "extracted_info": checked,
        "safety_flags": checked.safety_flags,
        "language_detected": checked.language_detected,
        "do_not_call_requested": bool(state.get("do_not_call_requested", False) or is_dnc),
        "needs_clarification": checked.needs_clarification,
        "missing_fields": checked.missing_fields,
        "clarification_prompt": clarification_prompt,
        "faq_query": faq_query,
        "audit_log": [
            f"Understanding: intent={checked.intent_result.intent.value}, "
            f"lang={checked.language_detected}, vague_time={checked.is_vague_time}, "
            f"safety_risk={checked.safety_flags.has_safety_risk}, "
            f"needs_clarification={checked.needs_clarification}"
        ],
    }
