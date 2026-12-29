"""Pydantic models for deterministic scheduling and escalation decisions."""

from __future__ import annotations

from datetime import date
from enum import Enum

from pydantic import BaseModel, Field

from voice_agent.config import SlotCode


class DecisionAction(str, Enum):
    """Finite set of actions emitted by the deterministic Decision Workflow."""

    CONFIRM_APPOINTMENT = "confirm_appointment"
    RESCHEDULE_APPOINTMENT = "reschedule_appointment"
    CANCEL_AND_RELEASE_SLOT = "cancel_and_release_slot"
    PROMOTE_WAITING_LIST = "promote_waiting_list"
    ADD_TO_WAITING_LIST = "add_to_waiting_list"
    REQUEST_CLARIFICATION = "request_clarification"
    SCHEDULE_CALLBACK = "schedule_callback"
    MARK_DO_NOT_CALL = "mark_do_not_call"
    ESCALATE_TO_HUMAN = "escalate_to_human"
    NO_ACTION = "no_action"


class EscalationReason(str, Enum):
    """Structured reason codes for human handoff / escalation."""

    SAFETY_HAZARD = "safety_hazard"
    LOW_EXTRACTION_CONFIDENCE = "low_extraction_confidence"
    NO_AVAILABLE_SLOTS = "no_available_slots"
    UNSUPPORTED_APPLIANCE = "unsupported_appliance"
    CUSTOMER_REQUESTED_HUMAN = "customer_requested_human"
    REPEATED_INVALID_MENU_INPUT = "repeated_invalid_menu_input"
    SLOT_CONFLICT_DETECTED = "slot_conflict_detected"
    SYSTEM_ERROR = "system_error"


class AgentDecision(BaseModel):
    """Output contract of the deterministic Python Decision Workflow."""

    action: DecisionAction = Field(..., description="Final deterministic action selected.")
    reason: str = Field(..., min_length=3, description="Human-readable rationale for the decision.")
    requires_human: bool = Field(
        default=False,
        description="True when a human handoff ticket must be created in MongoDB.",
    )
    escalation_reason: EscalationReason | None = Field(
        default=None,
        description="Structured escalation reason code when requires_human is True.",
    )
    target_visit_id: str | None = Field(
        default=None,
        description="Visit ID affected by this decision.",
    )
    assigned_technician_id: str | None = Field(
        default=None,
        description="Technician assigned for a confirmed/rescheduled/promoted visit.",
    )
    assigned_date: date | None = Field(
        default=None,
        description="Scheduled service date for the chosen slot.",
    )
    assigned_slot_code: SlotCode | None = Field(
        default=None,
        description="Chosen slot code (SLOT_1..SLOT_4).",
    )
    promoted_waiting_id: str | None = Field(
        default=None,
        description="Waiting-list entry promoted when a cancelled slot is released.",
    )
    evaluated_rules: list[str] = Field(
        default_factory=list,
        description="Ordered trace of deterministic rules evaluated to reach this decision.",
    )
    customer_message_key: str | None = Field(
        default=None,
        description="Template identifier for the deterministic response message to play/send later.",
    )
