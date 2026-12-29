"""Pydantic models for customer intent classification."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field


class CustomerIntent(str, Enum):
    """Supported customer intents captured across calling and detail collection."""

    CONFIRM = "confirm"
    RESCHEDULE = "reschedule"
    CANCEL = "cancel"
    REPORT_NEW_ISSUE = "report_new_issue"
    REQUEST_CALLBACK = "request_callback"
    REQUEST_HUMAN = "request_human"
    FAQ_QUESTION = "faq_question"
    DO_NOT_CALL = "do_not_call"
    SAFETY_EMERGENCY = "safety_emergency"
    UNKNOWN = "unknown"


class CustomerIntentResult(BaseModel):
    """Structured intent prediction with confidence and supporting evidence."""

    intent: CustomerIntent = Field(..., description="Primary classified customer intent.")
    confidence: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Model or rule confidence score in [0.0, 1.0].",
    )
    menu_option: str | None = Field(
        default=None,
        description="DTMF / deterministic menu option pressed by customer, if any.",
    )
    secondary_intent: CustomerIntent | None = Field(
        default=None,
        description="Optional secondary intent mentioned in the same utterance.",
    )
    rationale: str | None = Field(
        default=None,
        description="Short explanation or matched phrase supporting this intent.",
    )
