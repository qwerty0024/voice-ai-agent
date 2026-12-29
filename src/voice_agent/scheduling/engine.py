"""Deterministic Python technician scheduling engine (Phase 3).

Simple rules (no autonomous LLM decisions):
  1. Never schedule an urgent safety hazard or unclear/low-confidence case.
  2. Respect active technician status, appliance skill, and service zone.
  3. Allow at most one blocking booking (`booked`, `held`, `in_progress`, `completed`)
     per `(technician_id, service_date, slot_code)`.
  4. On cancellation: mark `visits` cancelled, mark `schedules` released with `released_at`,
     preserve audit history, and DO NOT auto-assign the freed slot.
  5. On waiting list: process by priority (`urgent` > `high` > `normal` > `low`) then
     FIFO order; only OFFER available slots. Confirm the booking ONLY after the
     customer accepts.
  6. On reschedule: check availability first; if full, keep original booking and return
     alternatives; if moving, update inside an atomic transaction with rollback on error.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from voice_agent.config import ALL_SLOT_CODES, DAILY_SLOT_WINDOWS, SlotCode
from voice_agent.models.decision import AgentDecision, DecisionAction, EscalationReason
from voice_agent.models.safety import SafetyFlags
from voice_agent.models.status import SLOT_BLOCKING_SCHEDULE_STATUSES, VisitStatus, validate_visit_transition
from voice_agent.scheduling.repositories import SchedulingRepository, SlotAlreadyBookedError
from voice_agent.workflow.safety_guard import detect_safety_hazards

DEFAULT_OFFER_TTL_MINUTES: int = 30

PRIORITY_RANK: dict[str, int] = {
    "urgent": 0,
    "high": 1,
    "normal": 2,
    "low": 3,
}

_BLOCKING_VALUES = frozenset(s.value for s in SLOT_BLOCKING_SCHEDULE_STATUSES)


class SchedulingEngine:
    """Deterministic scheduling engine backed by a `SchedulingRepository`."""

    def __init__(self, repo: SchedulingRepository) -> None:
        self.repo = repo

    def get_available_slots(
        self,
        service_date: str,
        *,
        appliance_type: str | None = None,
        service_zone: str | None = None,
        preferred_slot_code: SlotCode | None = None,
    ) -> list[dict[str, Any]]:
        """Return all open technician-slots matching skill, zone, and optional preferred slot."""
        occupied: set[tuple[str, str]] = {
            (s["technician_id"], s["slot_code"])
            for s in self.repo.list_schedules_for_date(service_date)
            if s["schedule_status"] in _BLOCKING_VALUES
        }

        available: list[dict[str, Any]] = []
        for tech in self.repo.list_technicians(active_only=True):
            if appliance_type and appliance_type not in tech["skills"]:
                continue
            if service_zone and service_zone not in tech["service_zones"]:
                continue
            for slot_code in ALL_SLOT_CODES:
                if preferred_slot_code is not None and slot_code != preferred_slot_code:
                    continue
                if (tech["technician_id"], slot_code) in occupied:
                    continue
                start_time, end_time = DAILY_SLOT_WINDOWS[slot_code]
                available.append(
                    {
                        "technician_id": tech["technician_id"],
                        "technician_name": tech["full_name"],
                        "scheduled_date": service_date,
                        "slot_code": slot_code,
                        "time_window": f"{start_time}-{end_time}",
                        "skills": list(tech["skills"]),
                        "service_zones": list(tech["service_zones"]),
                    }
                )
        return available

    def build_technician_schedule(self, service_date: str) -> dict[str, list[dict[str, Any]]]:
        """Generate a complete technician-wise 4-slot daily schedule grid."""
        customers = self.repo.list_customers()
        active_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for sched in self.repo.list_schedules_for_date(service_date):
            if sched["schedule_status"] in _BLOCKING_VALUES:
                active_by_key[(sched["technician_id"], sched["slot_code"])] = sched

        grid: dict[str, list[dict[str, Any]]] = {}
        for tech in self.repo.list_technicians(active_only=True):
            tid = tech["technician_id"]
            slots: list[dict[str, Any]] = []
            for slot_code in ALL_SLOT_CODES:
                start_time, end_time = DAILY_SLOT_WINDOWS[slot_code]
                sched = active_by_key.get((tid, slot_code))
                if sched is None:
                    slots.append(
                        {
                            "slot_code": slot_code,
                            "time_window": f"{start_time}-{end_time}",
                            "status": "OPEN",
                            "visit_id": None,
                            "customer_name": None,
                            "appliance_type": None,
                            "service_zone": None,
                        }
                    )
                else:
                    visit = self.repo.get_visit(sched["visit_id"]) or {}
                    cust = customers.get(visit.get("customer_id", ""), {})
                    slots.append(
                        {
                            "slot_code": slot_code,
                            "time_window": f"{start_time}-{end_time}",
                            "status": sched["schedule_status"].upper(),
                            "visit_id": sched["visit_id"],
                            "visit_status": visit.get("visit_status"),
                            "customer_name": cust.get("full_name"),
                            "appliance_type": visit.get("appliance_type"),
                            "service_zone": cust.get("service_zone"),
                        }
                    )
            grid[tid] = slots
        return grid

    def decide_for_safety_or_unclear(
        self,
        visit_id: str,
        *,
        safety_flags: SafetyFlags | None = None,
        needs_clarification: bool = False,
        confidence: float = 1.0,
    ) -> AgentDecision | None:
        """Gatekeeper: never allow urgent safety hazards or unclear cases to schedule."""
        if safety_flags is not None and safety_flags.has_safety_risk:
            hazards = ", ".join(f.value for f in safety_flags.flags) or "hazard"
            return AgentDecision(
                action=DecisionAction.ESCALATE_TO_HUMAN,
                reason=f"Blocked ordinary scheduling due to urgent safety hazard ({hazards}).",
                requires_human=True,
                escalation_reason=EscalationReason.SAFETY_HAZARD,
                target_visit_id=visit_id,
                evaluated_rules=["rule_safety_blocks_scheduling"],
            )
        if needs_clarification or confidence < 0.65:
            return AgentDecision(
                action=DecisionAction.ESCALATE_TO_HUMAN,
                reason=f"Escalated unclear request to human review (confidence={confidence:.2f}).",
                requires_human=True,
                escalation_reason=EscalationReason.LOW_EXTRACTION_CONFIDENCE,
                target_visit_id=visit_id,
                evaluated_rules=["rule_unclear_escalates_to_human"],
            )
        return None

    def confirm_visit(self, visit_id: str) -> AgentDecision:
        """Confirm an existing scheduled visit while keeping its slot locked."""
        visit = self.repo.get_visit(visit_id)
        if visit is None:
            return AgentDecision(
                action=DecisionAction.ESCALATE_TO_HUMAN,
                reason=f"Visit {visit_id} not found for confirmation.",
                requires_human=True,
                escalation_reason=EscalationReason.SYSTEM_ERROR,
                target_visit_id=visit_id,
                evaluated_rules=["rule_visit_exists"],
            )
        current = VisitStatus(visit["visit_status"])
        if not validate_visit_transition(current, VisitStatus.CONFIRMED):
            return AgentDecision(
                action=DecisionAction.NO_ACTION,
                reason=f"Cannot confirm visit {visit_id} from terminal/invalid status '{current.value}'.",
                target_visit_id=visit_id,
                evaluated_rules=["rule_valid_status_transition"],
            )
        self.repo.confirm_visit_tx(visit_id)
        return AgentDecision(
            action=DecisionAction.CONFIRM_APPOINTMENT,
            reason=f"Confirmed {visit_id} with {visit['technician_id']} at {visit['slot_code']}.",
            target_visit_id=visit_id,
            assigned_technician_id=visit["technician_id"],
            assigned_date=date.fromisoformat(visit["scheduled_date"]),
            assigned_slot_code=visit["slot_code"],
            evaluated_rules=["rule_valid_status_transition", "rule_confirm_keeps_slot_locked"],
        )

    def cancel_and_release_slot(self, visit_id: str) -> AgentDecision:
        """Cancel a visit, release its slot with audit history, and do NOT auto-reassign."""
        visit = self.repo.get_visit(visit_id)
        if visit is None:
            return AgentDecision(
                action=DecisionAction.ESCALATE_TO_HUMAN,
                reason=f"Visit {visit_id} not found for cancellation.",
                requires_human=True,
                escalation_reason=EscalationReason.SYSTEM_ERROR,
                target_visit_id=visit_id,
                evaluated_rules=["rule_visit_exists"],
            )
        current = VisitStatus(visit["visit_status"])
        if not validate_visit_transition(current, VisitStatus.CANCELLED):
            return AgentDecision(
                action=DecisionAction.NO_ACTION,
                reason=f"Cannot cancel visit {visit_id} from status '{current.value}'.",
                target_visit_id=visit_id,
                evaluated_rules=["rule_valid_status_transition"],
            )
        self.repo.cancel_and_release_slot_tx(visit_id)
        return AgentDecision(
            action=DecisionAction.CANCEL_AND_RELEASE_SLOT,
            reason=(
                f"Cancelled {visit_id} and released {visit['technician_id']} {visit['slot_code']} "
                "with audit history preserved (no auto-reassignment)."
            ),
            target_visit_id=visit_id,
            evaluated_rules=[
                "rule_valid_status_transition",
                "rule_release_slot_preserve_audit",
                "rule_no_auto_reassignment",
            ],
        )

    def process_waiting_list(
        self,
        service_date: str,
        *,
        offer_ttl_minutes: int = DEFAULT_OFFER_TTL_MINUTES,
        now_iso: str | None = None,
    ) -> list[dict[str, Any]]:
        """Process waiting-list customers by priority + FIFO and HOLD offered slots.

        - Ordinary `priority == 'urgent'` only raises queue priority.
        - Actual **safety emergencies** (burning smell, smoke, sparks, gas leak, etc.)
          NEVER receive an ordinary slot offer and escalate to human review.
        - Offered slots are temporarily marked `held` in `schedules` so no other
          customer can receive or double-book the same slot.
        - An offer expires after `offer_ttl_minutes` unless accepted.
        """
        customers = self.repo.list_customers()
        entries = [
            w for w in self.repo.list_waiting_list(service_date) if w["waiting_status"] == "waiting"
        ]
        entries.sort(key=lambda w: (PRIORITY_RANK.get(w["priority"], 99), w.get("created_at", "")))

        results: list[dict[str, Any]] = []

        for entry in entries:
            cust = customers.get(entry["customer_id"], {})
            zone = cust.get("service_zone")
            appliance = entry["appliance_type"]
            preferred_slot = entry.get("preferred_slot_code")

            # Respect do-not-call customers: never place automated offer call.
            if cust.get("do_not_call", False):
                results.append(
                    {
                        "waiting_id": entry["waiting_id"],
                        "customer_name": cust.get("full_name"),
                        "priority": entry["priority"],
                        "status": "blocked_do_not_call",
                        "offered_slot": None,
                        "decision": AgentDecision(
                            action=DecisionAction.NO_ACTION,
                            reason=f"Skipped automated offer for {entry['waiting_id']} (do_not_call=TRUE).",
                            evaluated_rules=["rule_do_not_call_blocks_offer"],
                        ),
                    }
                )
                continue

            # Distinguish ordinary waiting-list priority from actual safety emergencies.
            detected_safety = detect_safety_hazards(entry.get("issue_summary", ""))
            entry_safety = entry.get("safety_flags")
            has_safety_emergency = detected_safety.has_safety_risk or (
                isinstance(entry_safety, SafetyFlags) and entry_safety.has_safety_risk
            )
            if has_safety_emergency:
                results.append(
                    {
                        "waiting_id": entry["waiting_id"],
                        "customer_name": cust.get("full_name"),
                        "priority": entry["priority"],
                        "status": "escalated_safety",
                        "offered_slot": None,
                        "decision": AgentDecision(
                            action=DecisionAction.ESCALATE_TO_HUMAN,
                            reason=(
                                f"Escalated {entry['waiting_id']} to human review: safety emergency "
                                "is distinct from ordinary waiting-list priority."
                            ),
                            requires_human=True,
                            escalation_reason=EscalationReason.SAFETY_HAZARD,
                            evaluated_rules=["rule_safety_emergency_blocks_waiting_list_offer"],
                        ),
                    }
                )
                continue

            # Try preferred slot first, then any open skill+zone-compatible slot.
            candidates = (
                self.get_available_slots(
                    service_date,
                    appliance_type=appliance,
                    service_zone=zone,
                    preferred_slot_code=preferred_slot,
                )
                if preferred_slot
                else []
            )
            if not candidates:
                candidates = self.get_available_slots(
                    service_date,
                    appliance_type=appliance,
                    service_zone=zone,
                )

            picked = candidates[0] if candidates else None

            if picked is None:
                results.append(
                    {
                        "waiting_id": entry["waiting_id"],
                        "customer_name": cust.get("full_name"),
                        "priority": entry["priority"],
                        "status": "waiting",
                        "offered_slot": None,
                        "decision": AgentDecision(
                            action=DecisionAction.ADD_TO_WAITING_LIST,
                            reason=(
                                f"No open slot matches {appliance} in {zone} zone "
                                f"for {entry['waiting_id']} ({entry['priority']})."
                            ),
                            evaluated_rules=["rule_skill_zone_match", "rule_no_open_slot"],
                        ),
                    }
                )
                continue

            try:
                held_entry = self.repo.hold_waiting_list_offer_tx(
                    entry["waiting_id"],
                    offered_technician_id=picked["technician_id"],
                    offered_date=service_date,
                    offered_slot_code=picked["slot_code"],
                    ttl_minutes=offer_ttl_minutes,
                    now_iso=now_iso,
                )
            except SlotAlreadyBookedError as exc:
                results.append(
                    {
                        "waiting_id": entry["waiting_id"],
                        "customer_name": cust.get("full_name"),
                        "priority": entry["priority"],
                        "status": "waiting",
                        "offered_slot": None,
                        "decision": AgentDecision(
                            action=DecisionAction.ADD_TO_WAITING_LIST,
                            reason=f"Slot hold conflict for {entry['waiting_id']}; kept waiting ({exc}).",
                            evaluated_rules=["rule_hold_slot_prevents_collision"],
                        ),
                    }
                )
                continue

            results.append(
                {
                    "waiting_id": entry["waiting_id"],
                    "customer_name": cust.get("full_name"),
                    "priority": entry["priority"],
                    "status": "offered",
                    "offered_slot": picked,
                    "offer_expires_at": held_entry.get("offer_expires_at"),
                    "decision": AgentDecision(
                        action=DecisionAction.NO_ACTION,
                        reason=(
                            f"Temporarily held & offered {picked['technician_id']} {picked['slot_code']} "
                            f"({picked['time_window']}) to {entry['waiting_id']} — awaiting acceptance."
                        ),
                        assigned_technician_id=picked["technician_id"],
                        assigned_date=date.fromisoformat(service_date),
                        assigned_slot_code=picked["slot_code"],
                        evaluated_rules=[
                            "rule_priority_fifo_order",
                            "rule_skill_zone_match",
                            "rule_temporary_slot_hold",
                            "rule_offer_requires_customer_acceptance",
                        ],
                    ),
                }
            )
        return results

    def accept_waiting_list_offer(
        self,
        waiting_id: str,
        *,
        service_date: str | None = None,
        technician_id: str | None = None,
        slot_code: SlotCode | None = None,
        now_iso: str | None = None,
    ) -> AgentDecision:
        """Atomically convert a valid held offer into a confirmed appointment."""
        entry = self.repo.get_waiting_entry(waiting_id)
        if entry is None:
            return AgentDecision(
                action=DecisionAction.ESCALATE_TO_HUMAN,
                reason=f"Waiting-list entry {waiting_id} not found.",
                requires_human=True,
                escalation_reason=EscalationReason.SYSTEM_ERROR,
                evaluated_rules=["rule_waiting_entry_exists"],
            )
        if entry["waiting_status"] != "offered":
            return AgentDecision(
                action=DecisionAction.NO_ACTION,
                reason=(
                    f"Waiting-list entry {waiting_id} must be 'offered' before acceptance "
                    f"(is '{entry['waiting_status']}')."
                ),
                evaluated_rules=["rule_offer_before_accept"],
            )

        target_date = service_date or entry.get("offered_date") or entry["preferred_date"]
        target_tech = technician_id or entry.get("offered_technician_id")
        target_slot = slot_code or entry.get("offered_slot_code")

        try:
            visit = self.repo.accept_waiting_list_offer_tx(waiting_id, now_iso=now_iso)
        except TimeoutError as exc:
            return AgentDecision(
                action=DecisionAction.NO_ACTION,
                reason=f"Offer expired and hold released for {waiting_id} ({exc}).",
                evaluated_rules=["rule_offer_expired_release_hold"],
            )
        except SlotAlreadyBookedError as exc:
            return AgentDecision(
                action=DecisionAction.ESCALATE_TO_HUMAN,
                reason=f"Could not accept {waiting_id}: slot conflict or already handled ({exc}).",
                requires_human=True,
                escalation_reason=EscalationReason.SLOT_CONFLICT_DETECTED,
                evaluated_rules=["rule_prevent_double_booking"],
            )

        return AgentDecision(
            action=DecisionAction.PROMOTE_WAITING_LIST,
            reason=(
                f"Customer accepted held offer; atomically confirmed {visit['visit_id']} "
                f"with {target_tech} at {target_slot}."
            ),
            target_visit_id=visit["visit_id"],
            assigned_technician_id=target_tech,
            assigned_date=date.fromisoformat(target_date),
            assigned_slot_code=target_slot,
            promoted_waiting_id=waiting_id,
            evaluated_rules=["rule_atomic_hold_to_confirmed", "rule_prevent_double_booking"],
        )

    def decline_waiting_list_offer(
        self,
        waiting_id: str,
        *,
        now_iso: str | None = None,
    ) -> AgentDecision:
        """Release a declined offer's hold and preserve audit history."""
        entry = self.repo.get_waiting_entry(waiting_id)
        if entry is None:
            return AgentDecision(
                action=DecisionAction.ESCALATE_TO_HUMAN,
                reason=f"Waiting-list entry {waiting_id} not found.",
                requires_human=True,
                escalation_reason=EscalationReason.SYSTEM_ERROR,
            )
        if entry["waiting_status"] != "offered":
            return AgentDecision(
                action=DecisionAction.NO_ACTION,
                reason=f"Waiting-list entry {waiting_id} has no active offer to decline.",
            )
        self.repo.release_waiting_list_offer_tx(
            waiting_id,
            final_waiting_status="cancelled",
            now_iso=now_iso,
        )
        return AgentDecision(
            action=DecisionAction.CANCEL_AND_RELEASE_SLOT,
            reason=(
                f"Customer declined offer for {waiting_id}; released hold on "
                f"{entry.get('offered_technician_id')} {entry.get('offered_slot_code')} "
                "with audit history preserved."
            ),
            evaluated_rules=["rule_decline_releases_hold_preserves_audit"],
        )

    def expire_stale_offers(
        self,
        service_date: str,
        *,
        now_iso: str | None = None,
    ) -> list[AgentDecision]:
        """Release every waiting-list offer whose `offer_expires_at <= now`."""
        now_dt = (
            datetime.fromisoformat(now_iso.replace("Z", "+00:00"))
            if now_iso
            else datetime.now(timezone.utc)
        )
        decisions: list[AgentDecision] = []
        for entry in self.repo.list_waiting_list(service_date):
            if entry["waiting_status"] != "offered":
                continue
            expires_at = entry.get("offer_expires_at")
            if not expires_at:
                continue
            if now_dt >= datetime.fromisoformat(expires_at.replace("Z", "+00:00")):
                self.repo.release_waiting_list_offer_tx(
                    entry["waiting_id"],
                    final_waiting_status="expired",
                    now_iso=now_dt.isoformat(),
                )
                decisions.append(
                    AgentDecision(
                        action=DecisionAction.CANCEL_AND_RELEASE_SLOT,
                        reason=(
                            f"Offer expired for {entry['waiting_id']}; released hold on "
                            f"{entry.get('offered_technician_id')} {entry.get('offered_slot_code')} "
                            "with audit history preserved."
                        ),
                        evaluated_rules=["rule_offer_expired_release_hold"],
                    )
                )
        return decisions

    def reschedule_visit(
        self,
        visit_id: str,
        *,
        target_date: str,
        preferred_slot_code: SlotCode,
        safety_flags: SafetyFlags | None = None,
        fail_after_release: bool = False,
    ) -> dict[str, Any]:
        """Check availability first, offer alternatives if full, and roll back on error."""
        gate = self.decide_for_safety_or_unclear(visit_id, safety_flags=safety_flags)
        if gate is not None:
            return {"decision": gate, "alternatives": [], "moved": False}

        visit = self.repo.get_visit(visit_id)
        if visit is None:
            return {
                "decision": AgentDecision(
                    action=DecisionAction.ESCALATE_TO_HUMAN,
                    reason=f"Visit {visit_id} not found for rescheduling.",
                    requires_human=True,
                    escalation_reason=EscalationReason.SYSTEM_ERROR,
                    target_visit_id=visit_id,
                ),
                "alternatives": [],
                "moved": False,
            }

        customers = self.repo.list_customers()
        zone = customers.get(visit["customer_id"], {}).get("service_zone")
        appliance = visit["appliance_type"]

        matching = self.get_available_slots(
            target_date,
            appliance_type=appliance,
            service_zone=zone,
            preferred_slot_code=preferred_slot_code,
        )
        if not matching:
            alternatives = self.get_available_slots(
                target_date,
                appliance_type=appliance,
                service_zone=zone,
            )
            return {
                "decision": AgentDecision(
                    action=DecisionAction.REQUEST_CLARIFICATION,
                    reason=(
                        f"Requested slot {preferred_slot_code} is full for {appliance} in {zone}; "
                        f"kept original booking {visit['technician_id']} {visit['slot_code']} "
                        f"and found {len(alternatives)} alternative(s)."
                    ),
                    target_visit_id=visit_id,
                    assigned_technician_id=visit["technician_id"],
                    assigned_date=date.fromisoformat(visit["scheduled_date"]),
                    assigned_slot_code=visit["slot_code"],
                    evaluated_rules=[
                        "rule_check_availability_first",
                        "rule_preserve_original_if_full",
                        "rule_offer_alternatives",
                    ],
                ),
                "alternatives": alternatives,
                "moved": False,
            }

        chosen = matching[0]
        try:
            self.repo.reschedule_visit_tx(
                visit_id,
                new_date=target_date,
                new_technician_id=chosen["technician_id"],
                new_slot_code=chosen["slot_code"],
                fail_after_release=fail_after_release,
            )
        except Exception as exc:
            return {
                "decision": AgentDecision(
                    action=DecisionAction.ESCALATE_TO_HUMAN,
                    reason=(
                        f"Reschedule failed and rolled back; original booking "
                        f"{visit['technician_id']} {visit['slot_code']} preserved ({exc})."
                    ),
                    requires_human=True,
                    escalation_reason=EscalationReason.SLOT_CONFLICT_DETECTED,
                    target_visit_id=visit_id,
                    assigned_technician_id=visit["technician_id"],
                    assigned_date=date.fromisoformat(visit["scheduled_date"]),
                    assigned_slot_code=visit["slot_code"],
                    evaluated_rules=["rule_atomic_transaction_rollback"],
                ),
                "alternatives": [],
                "moved": False,
            }

        return {
            "decision": AgentDecision(
                action=DecisionAction.RESCHEDULE_APPOINTMENT,
                reason=(
                    f"Rescheduled {visit_id} from {visit['technician_id']} {visit['slot_code']} "
                    f"to {chosen['technician_id']} {chosen['slot_code']}."
                ),
                target_visit_id=visit_id,
                assigned_technician_id=chosen["technician_id"],
                assigned_date=date.fromisoformat(target_date),
                assigned_slot_code=chosen["slot_code"],
                evaluated_rules=[
                    "rule_check_availability_first",
                    "rule_atomic_reschedule_transaction",
                ],
            ),
            "alternatives": [],
            "moved": True,
        }
