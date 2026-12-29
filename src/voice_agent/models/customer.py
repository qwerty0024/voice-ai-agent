"""Pydantic model for multilingual LLM extraction into structured customer information."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from voice_agent.config import SlotCode
from voice_agent.models.appliance import ApplianceDetails
from voice_agent.models.intent import CustomerIntentResult
from voice_agent.models.safety import SafetyFlags

SupportedLanguage = Literal["en", "hi", "hinglish", "mr", "ta", "te", "kn", "bn", "other"]


class ExtractedCustomerInfo(BaseModel):
    """Target structured schema produced by the multilingual detail-collection LLM step."""

    customer_id: str | None = Field(default=None, description="Known PostgreSQL customer ID, if matched.")
    customer_name: str | None = Field(default=None, description="Customer name mentioned or confirmed.")
    phone_number: str | None = Field(default=None, description="Callback phone number, if updated.")
    language_detected: SupportedLanguage = Field(
        default="en",
        description="Primary language or code-mixed style detected in the transcript.",
    )
    intent_result: CustomerIntentResult = Field(
        ...,
        description="Classified intent and confidence for this conversation turn/call.",
    )
    appliance_details: ApplianceDetails | None = Field(
        default=None,
        description="Structured appliance and issue information, if discussed.",
    )
    preferred_date: date | None = Field(
        default=None,
        description="Customer's requested reschedule or service date, if stated.",
    )
    preferred_slot_code: SlotCode | None = Field(
        default=None,
        description="Preferred appointment slot (SLOT_1..SLOT_4), if stated.",
    )
    preferred_time_text: str | None = Field(
        default=None,
        description="Original time phrase uttered by the customer (e.g., 'shaam ko', '5 to 7 pm').",
    )
    is_vague_time: bool = Field(
        default=False,
        description="True when customer gave a non-specific time window needing clarification.",
    )
    landmark: str | None = Field(
        default=None,
        description="Nearby landmark mentioned by the customer for technician navigation.",
    )
    address_notes: str | None = Field(
        default=None,
        description="Landmark, gate code, or updated access instructions.",
    )
    faq_question: str | None = Field(
        default=None,
        description="Extracted FAQ or service-pricing question, if the customer asked one.",
    )
    safety_flags: SafetyFlags = Field(
        default_factory=SafetyFlags,
        description="Detected safety hazards requiring deterministic escalation.",
    )
    raw_summary_en: str = Field(
        ...,
        min_length=3,
        description="Concise normalized English summary of what the customer communicated.",
    )
    extraction_confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Overall confidence of structured extraction in [0.0, 1.0].",
    )
    needs_clarification: bool = Field(
        default=False,
        description="True when required details are missing or extraction confidence is low.",
    )
    missing_fields: list[str] = Field(
        default_factory=list,
        description="Names of fields still needed before deterministic scheduling can proceed.",
    )
