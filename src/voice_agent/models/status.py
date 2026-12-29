"""Appointment and schedule status definitions and transition contracts.

Keeps PostgreSQL `visits.visit_status` and `schedules.schedule_status` aligned:
- `scheduled`: Visit is booked and holds a technician slot, awaiting confirmation.
- `confirmed`: Customer confirmed the visit; slot remains locked.
- `held`: Visit is temporarily paused (e.g., clarification/escalation/reschedule review);
          slot remains locked so no other customer takes it.
- `cancelled`: Visit is cancelled; the `schedules` row is marked `released` (with
               `released_at`) to preserve audit history while freeing the slot.
- `completed`: Terminal status. The `schedules` row stays `completed` and remains
               in the partial unique index so the historical slot cannot be reused.
"""

from __future__ import annotations

from enum import Enum


class VisitStatus(str, Enum):
    """Canonical lifecycle statuses for PostgreSQL `visits.visit_status`."""

    SCHEDULED = "scheduled"
    CONFIRMED = "confirmed"
    HELD = "held"
    CANCELLED = "cancelled"
    COMPLETED = "completed"


class ScheduleStatus(str, Enum):
    """Canonical lifecycle statuses for PostgreSQL `schedules.schedule_status`."""

    BOOKED = "booked"
    HELD = "held"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    RELEASED = "released"


# Statuses included in the PostgreSQL partial unique indexes on `schedules`.
# Completed visits stay here so historical slots can never be accidentally reassigned.
SLOT_BLOCKING_SCHEDULE_STATUSES: frozenset[ScheduleStatus] = frozenset(
    {
        ScheduleStatus.BOOKED,
        ScheduleStatus.HELD,
        ScheduleStatus.IN_PROGRESS,
        ScheduleStatus.COMPLETED,
    }
)

# Statuses that preserve audit history while allowing the slot to be re-booked.
SLOT_RELEASING_SCHEDULE_STATUSES: frozenset[ScheduleStatus] = frozenset(
    {
        ScheduleStatus.CANCELLED,
        ScheduleStatus.RELEASED,
    }
)

# Aligned mapping from a visit's lifecycle status to the corresponding schedule status.
VISIT_TO_SCHEDULE_STATUS: dict[VisitStatus, ScheduleStatus] = {
    VisitStatus.SCHEDULED: ScheduleStatus.BOOKED,
    VisitStatus.CONFIRMED: ScheduleStatus.BOOKED,
    VisitStatus.HELD: ScheduleStatus.HELD,
    VisitStatus.CANCELLED: ScheduleStatus.RELEASED,
    VisitStatus.COMPLETED: ScheduleStatus.COMPLETED,
}

# Allowed deterministic transitions for `visits.visit_status`.
VALID_VISIT_TRANSITIONS: dict[VisitStatus, frozenset[VisitStatus]] = {
    VisitStatus.SCHEDULED: frozenset(
        {VisitStatus.CONFIRMED, VisitStatus.HELD, VisitStatus.CANCELLED}
    ),
    VisitStatus.CONFIRMED: frozenset(
        {VisitStatus.HELD, VisitStatus.CANCELLED, VisitStatus.COMPLETED}
    ),
    VisitStatus.HELD: frozenset(
        {VisitStatus.SCHEDULED, VisitStatus.CONFIRMED, VisitStatus.CANCELLED}
    ),
    VisitStatus.CANCELLED: frozenset(),
    VisitStatus.COMPLETED: frozenset(),
}


def validate_visit_transition(current: VisitStatus, target: VisitStatus) -> bool:
    """Return True if transitioning a visit from `current` to `target` is valid."""
    return target in VALID_VISIT_TRANSITIONS[current]


def is_slot_blocking_status(status: ScheduleStatus) -> bool:
    """Return True if the schedule status prevents another customer from taking the slot."""
    return status in SLOT_BLOCKING_SCHEDULE_STATUSES
