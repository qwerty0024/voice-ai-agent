"""Shared LangGraph workflow state definition for the single coordinated graph.

The graph coordinates three specialized responsibilities (no autonomous agents):
  1. Calling workflow   -> deterministic menu and call-response handling
  2. Detail collection  -> multilingual LLM extraction into ExtractedCustomerInfo
  3. Decision workflow  -> deterministic Python scheduling and human escalation
"""

from __future__ import annotations

from operator import add
from typing import Annotated, Any, Literal, TypedDict

from voice_agent.config import SlotCode
from voice_agent.models.customer import ExtractedCustomerInfo
from voice_agent.models.decision import AgentDecision
from voice_agent.models.safety import SafetyFlags

WorkflowStage = Literal[
    "initialized",
    "calling",
    "detail_collection",
    "safety_check",
    "faq_rag",
    "clarification",
    "human_handoff",
    "decision",
    "completed",
    "escalated",
    "do_not_call_blocked",
    "no_answer_preserved",
    "failed",
]


class WorkflowState(TypedDict, total=False):
    """Shared state passed through all nodes of the LangGraph workflow."""

    # --- Identity & Correlation ---
    call_id: str
    visit_id: str
    customer_id: str
    current_stage: WorkflowStage

    # --- Existing Appointment Snapshot (loaded from PostgreSQL) ---
    current_scheduled_date: str
    current_slot_code: SlotCode
    current_technician_id: str | None
    current_visit_status: str
    preferred_language: str
    customer_do_not_call: bool

    # --- Calling Workflow (Deterministic Menu / Response Handling) ---
    menu_option: str | None
    initial_menu_choice: str | None
    call_response_type: str | None
    menu_attempts: int
    max_menu_retries: int
    awaiting_follow_up: bool
    do_not_call_requested: bool
    raw_transcript: str
    transcript_turns: list[dict[str, Any]]
    call_events: list[dict[str, Any]]
    language_detected: str | None
    transcript_mongo_id: str | None

    # --- Detail Collection (Multilingual LLM -> Structured Pydantic Output) ---
    extracted_info: ExtractedCustomerInfo | None
    safety_flags: SafetyFlags | None
    needs_clarification: bool
    clarification_attempts: int
    max_clarification_attempts: int
    clarification_prompt: str | None
    missing_fields: list[str]

    # --- FAQ / RAG Grounded Support ---
    faq_query: str | None
    faq_supported: bool | None
    faq_answer: str | None
    faq_sources: list[dict[str, Any]]

    # --- Decision Workflow (Deterministic Python Scheduling & Escalation) ---
    available_slots: list[dict[str, Any]]
    requested_slot_available: bool | None
    waiting_list_candidates: list[dict[str, Any]]
    decision: AgentDecision | None
    next_route: str | None
    response_message: str | None
    requires_human_handoff: bool
    handoff_id: str | None
    handoff_record: dict[str, Any] | None
    handoff_resolution: dict[str, Any] | None
    db_write_status: Literal["pending", "committed", "rolled_back", "skipped"]

    # --- Audit Trail & Error Tracking (Append-only reducers) ---
    audit_log: Annotated[list[str], add]
    errors: Annotated[list[str], add]


def create_initial_state(
    *,
    call_id: str,
    visit_id: str,
    customer_id: str,
    current_scheduled_date: str,
    current_slot_code: SlotCode,
    current_technician_id: str | None = None,
    current_visit_status: str = "scheduled",
    preferred_language: str = "en",
    customer_do_not_call: bool = False,
    raw_transcript: str = "",
) -> WorkflowState:
    """Create a clean, predictable initial state for a single call execution."""
    return WorkflowState(
        call_id=call_id,
        visit_id=visit_id,
        customer_id=customer_id,
        current_stage="initialized",
        current_scheduled_date=current_scheduled_date,
        current_slot_code=current_slot_code,
        current_technician_id=current_technician_id,
        current_visit_status=current_visit_status,
        preferred_language=preferred_language,
        customer_do_not_call=customer_do_not_call,
        menu_option=None,
        initial_menu_choice=None,
        call_response_type=None,
        menu_attempts=0,
        max_menu_retries=2,
        awaiting_follow_up=False,
        do_not_call_requested=False,
        raw_transcript=raw_transcript,
        transcript_turns=[],
        call_events=[],
        language_detected=None,
        transcript_mongo_id=None,
        extracted_info=None,
        safety_flags=None,
        needs_clarification=False,
        clarification_attempts=0,
        max_clarification_attempts=2,
        clarification_prompt=None,
        missing_fields=[],
        faq_query=None,
        faq_supported=None,
        faq_answer=None,
        faq_sources=[],
        available_slots=[],
        requested_slot_available=None,
        waiting_list_candidates=[],
        decision=None,
        next_route=None,
        response_message=None,
        requires_human_handoff=False,
        handoff_id=None,
        handoff_record=None,
        handoff_resolution=None,
        db_write_status="pending",
        audit_log=[f"Workflow initialized for call_id={call_id}, visit_id={visit_id}"],
        errors=[],
    )
