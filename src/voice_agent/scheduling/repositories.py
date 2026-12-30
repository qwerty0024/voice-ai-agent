"""Scheduling repository interfaces, in-memory test store, and PostgreSQL implementation.

PostgreSQL is the authoritative source of truth for bookings and schedules.
`InMemorySchedulingRepository` mirrors PostgreSQL's unique slot index, audit
history preservation, and transactional rollback semantics for fast offline tests.
"""

from __future__ import annotations

import copy
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from voice_agent.config import get_settings
from voice_agent.data.mock_data import load_appointments, load_technicians, load_waiting_list
from voice_agent.models.status import SLOT_BLOCKING_SCHEDULE_STATUSES


class SlotAlreadyBookedError(RuntimeError):
    """Raised when attempting to double-book an occupied technician-date-slot."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _blocking_status_values() -> frozenset[str]:
    return frozenset(s.value for s in SLOT_BLOCKING_SCHEDULE_STATUSES)


class SchedulingRepository(Protocol):
    """Storage contract required by `SchedulingEngine`."""

    def list_technicians(self, *, active_only: bool = True) -> list[dict[str, Any]]:
        ...

    def list_customers(self) -> dict[str, dict[str, Any]]:
        ...

    def get_visit(self, visit_id: str) -> dict[str, Any] | None:
        ...

    def list_schedules_for_date(self, service_date: str) -> list[dict[str, Any]]:
        ...

    def list_waiting_list(self, service_date: str) -> list[dict[str, Any]]:
        ...

    def get_waiting_entry(self, waiting_id: str) -> dict[str, Any] | None:
        ...

    def mark_customer_do_not_call(self, customer_id: str) -> bool:
        ...

    def confirm_visit_tx(self, visit_id: str) -> dict[str, Any]:
        ...

    def cancel_and_release_slot_tx(self, visit_id: str) -> dict[str, Any]:
        ...

    def hold_waiting_list_offer_tx(
        self,
        waiting_id: str,
        *,
        offered_technician_id: str,
        offered_date: str,
        offered_slot_code: str,
        ttl_minutes: int = 30,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        ...

    def accept_waiting_list_offer_tx(
        self,
        waiting_id: str,
        *,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        ...

    def release_waiting_list_offer_tx(
        self,
        waiting_id: str,
        *,
        final_waiting_status: str,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        ...

    def mark_waiting_list_offered_tx(
        self,
        waiting_id: str,
        *,
        offered_technician_id: str,
        offered_date: str,
        offered_slot_code: str,
    ) -> dict[str, Any]:
        ...

    def promote_waiting_list_tx(
        self,
        waiting_id: str,
        *,
        service_date: str,
        technician_id: str,
        slot_code: str,
    ) -> dict[str, Any]:
        ...

    def reschedule_visit_tx(
        self,
        visit_id: str,
        *,
        new_date: str,
        new_technician_id: str,
        new_slot_code: str,
        fail_after_release: bool = False,
    ) -> dict[str, Any]:
        ...


class InMemorySchedulingRepository:
    """In-memory repository seeded from Phase 1 mock data with PostgreSQL-like invariants."""

    def __init__(self, *, seed_mock_data: bool = True) -> None:
        self.technicians: dict[str, dict[str, Any]] = {}
        self.customers: dict[str, dict[str, Any]] = {}
        self.visits: dict[str, dict[str, Any]] = {}
        self.schedules: list[dict[str, Any]] = []
        self.waiting_list: dict[str, dict[str, Any]] = {}
        self._next_schedule_id = 1
        # Mirrors PostgreSQL row-level locking (`SELECT ... FOR UPDATE`) for concurrent accepts.
        self._lock = threading.Lock()
        if seed_mock_data:
            self._seed_from_mock_data()

    def _seed_from_mock_data(self) -> None:
        for tech in load_technicians():
            self.technicians[tech["technician_id"]] = copy.deepcopy(tech)

        for appt in load_appointments():
            cid = appt["customer_id"]
            self.customers[cid] = {
                "customer_id": cid,
                "full_name": appt["customer_name"],
                "phone_number": appt["phone_number"],
                "preferred_language": appt["preferred_language"],
                "service_zone": appt["service_zone"],
                "address_line": appt["address_line"],
                "do_not_call": False,
                "do_not_call_updated_at": None,
            }
            self.visits[appt["visit_id"]] = {
                "visit_id": appt["visit_id"],
                "customer_id": cid,
                "technician_id": appt["technician_id"],
                "appliance_type": appt["appliance_type"],
                "issue_summary": appt["issue_summary"],
                "scheduled_date": appt["scheduled_date"],
                "slot_code": appt["slot_code"],
                "visit_status": appt["visit_status"],
                "notes": appt.get("notes"),
            }
            self._insert_schedule_checked(
                technician_id=appt["technician_id"],
                scheduled_date=appt["scheduled_date"],
                slot_code=appt["slot_code"],
                visit_id=appt["visit_id"],
                schedule_status="booked",
            )

        for idx, wait in enumerate(load_waiting_list(), start=1):
            cid = wait["customer_id"]
            self.customers[cid] = {
                "customer_id": cid,
                "full_name": wait["customer_name"],
                "phone_number": wait["phone_number"],
                "preferred_language": wait["preferred_language"],
                "service_zone": wait["service_zone"],
                "address_line": wait["address_line"],
                "do_not_call": False,
                "do_not_call_updated_at": None,
            }
            self.waiting_list[wait["waiting_id"]] = {
                **copy.deepcopy(wait),
                "created_at": f"2026-12-29T08:{idx:02d}:00+00:00",
                "assigned_visit_id": None,
                "offered_technician_id": None,
                "offered_date": None,
                "offered_slot_code": None,
                "offer_expires_at": None,
            }

    def _insert_schedule_checked(
        self,
        *,
        technician_id: str,
        scheduled_date: str,
        slot_code: str,
        visit_id: str,
        schedule_status: str,
        released_at: str | None = None,
    ) -> dict[str, Any]:
        blocking = _blocking_status_values()
        if schedule_status in blocking:
            for existing in self.schedules:
                if (
                    existing["schedule_status"] in blocking
                    and existing["technician_id"] == technician_id
                    and existing["scheduled_date"] == scheduled_date
                    and existing["slot_code"] == slot_code
                ):
                    raise SlotAlreadyBookedError(
                        f"Double-booking blocked: {technician_id} {scheduled_date} {slot_code} "
                        f"already occupied by {existing['visit_id']} ({existing['schedule_status']})."
                    )
                if existing["schedule_status"] in blocking and existing["visit_id"] == visit_id:
                    raise SlotAlreadyBookedError(
                        f"Visit {visit_id} already holds an active/completed slot."
                    )

        row = {
            "schedule_id": self._next_schedule_id,
            "technician_id": technician_id,
            "scheduled_date": scheduled_date,
            "slot_code": slot_code,
            "visit_id": visit_id,
            "schedule_status": schedule_status,
            "assigned_at": _now_iso(),
            "released_at": released_at,
        }
        self._next_schedule_id += 1
        self.schedules.append(row)
        return row

    def list_technicians(self, *, active_only: bool = True) -> list[dict[str, Any]]:
        techs = list(self.technicians.values())
        return [copy.deepcopy(t) for t in techs if (not active_only or t["is_active"])]

    def list_customers(self) -> dict[str, dict[str, Any]]:
        return copy.deepcopy(self.customers)

    def get_visit(self, visit_id: str) -> dict[str, Any] | None:
        row = self.visits.get(visit_id)
        return copy.deepcopy(row) if row is not None else None

    def list_schedules_for_date(self, service_date: str) -> list[dict[str, Any]]:
        return [
            copy.deepcopy(s)
            for s in self.schedules
            if s["scheduled_date"] == service_date
        ]

    def list_waiting_list(self, service_date: str) -> list[dict[str, Any]]:
        return [
            copy.deepcopy(w)
            for w in self.waiting_list.values()
            if w["preferred_date"] == service_date
        ]

    def get_waiting_entry(self, waiting_id: str) -> dict[str, Any] | None:
        row = self.waiting_list.get(waiting_id)
        return copy.deepcopy(row) if row is not None else None

    def mark_customer_do_not_call(self, customer_id: str) -> bool:
        if customer_id not in self.customers:
            return False
        self.customers[customer_id]["do_not_call"] = True
        self.customers[customer_id]["do_not_call_updated_at"] = _now_iso()
        return True

    def confirm_visit_tx(self, visit_id: str) -> dict[str, Any]:
        visit = self.visits[visit_id]
        visit["visit_status"] = "confirmed"
        return copy.deepcopy(visit)

    def cancel_and_release_slot_tx(self, visit_id: str) -> dict[str, Any]:
        visit = self.visits[visit_id]
        visit["visit_status"] = "cancelled"
        now = _now_iso()
        for row in self.schedules:
            if row["visit_id"] == visit_id and row["schedule_status"] in {"booked", "held"}:
                row["schedule_status"] = "released"
                row["released_at"] = now
        return copy.deepcopy(visit)

    def hold_waiting_list_offer_tx(
        self,
        waiting_id: str,
        *,
        offered_technician_id: str,
        offered_date: str,
        offered_slot_code: str,
        ttl_minutes: int = 30,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Atomically place a temporary `held` reservation so no one else takes the slot."""
        with self._lock:
            snapshot = (
                copy.deepcopy(self.visits),
                copy.deepcopy(self.schedules),
                copy.deepcopy(self.waiting_list),
                self._next_schedule_id,
            )
            try:
                now_dt = _parse_iso(now_iso) if now_iso else datetime.now(timezone.utc)
                expires_at = (now_dt + timedelta(minutes=ttl_minutes)).isoformat()
                entry = self.waiting_list[waiting_id]
                hold_visit_id = f"VISIT-HOLD-{uuid.uuid4().hex[:6].upper()}"
                hold_visit = {
                    "visit_id": hold_visit_id,
                    "customer_id": entry["customer_id"],
                    "technician_id": offered_technician_id,
                    "appliance_type": entry["appliance_type"],
                    "issue_summary": entry["issue_summary"],
                    "scheduled_date": offered_date,
                    "slot_code": offered_slot_code,
                    "visit_status": "held",
                    "notes": f"Temporary offer hold for waiting list {waiting_id} (expires {expires_at})",
                }
                self.visits[hold_visit_id] = hold_visit
                self._insert_schedule_checked(
                    technician_id=offered_technician_id,
                    scheduled_date=offered_date,
                    slot_code=offered_slot_code,
                    visit_id=hold_visit_id,
                    schedule_status="held",
                )
                entry["waiting_status"] = "offered"
                entry["assigned_visit_id"] = hold_visit_id
                entry["offered_technician_id"] = offered_technician_id
                entry["offered_date"] = offered_date
                entry["offered_slot_code"] = offered_slot_code
                entry["offer_expires_at"] = expires_at
                return copy.deepcopy(entry)
            except Exception:
                self.visits, self.schedules, self.waiting_list, self._next_schedule_id = snapshot
                raise

    def accept_waiting_list_offer_tx(
        self,
        waiting_id: str,
        *,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Atomically convert a valid held offer into a confirmed booking."""
        with self._lock:
            entry = self.waiting_list.get(waiting_id)
            if entry is None:
                raise KeyError(f"Waiting-list entry not found: {waiting_id}")
            if entry["waiting_status"] != "offered":
                raise SlotAlreadyBookedError(
                    f"Waiting-list entry {waiting_id} is '{entry['waiting_status']}', not 'offered'."
                )
            now_dt = _parse_iso(now_iso) if now_iso else datetime.now(timezone.utc)
            expires_at = entry.get("offer_expires_at")
            if expires_at and now_dt >= _parse_iso(expires_at):
                self._release_offer_unlocked(waiting_id, final_waiting_status="expired", now_str=now_dt.isoformat())
                raise TimeoutError(f"Offer for {waiting_id} expired at {expires_at}.")

            hold_visit_id = entry.get("assigned_visit_id")
            if not hold_visit_id or hold_visit_id not in self.visits:
                raise SlotAlreadyBookedError(f"No active held visit found for {waiting_id}.")

            visit = self.visits[hold_visit_id]
            held_sched = next(
                (
                    s
                    for s in self.schedules
                    if s["visit_id"] == hold_visit_id and s["schedule_status"] == "held"
                ),
                None,
            )
            if held_sched is None:
                raise SlotAlreadyBookedError(f"Held schedule lock missing for {waiting_id}.")

            # Atomically promote held -> confirmed / booked
            visit["visit_status"] = "confirmed"
            held_sched["schedule_status"] = "booked"
            entry["waiting_status"] = "promoted"
            return copy.deepcopy(visit)

    def _release_offer_unlocked(
        self,
        waiting_id: str,
        *,
        final_waiting_status: str,
        now_str: str,
    ) -> dict[str, Any]:
        entry = self.waiting_list[waiting_id]
        hold_visit_id = entry.get("assigned_visit_id")
        if hold_visit_id and hold_visit_id in self.visits:
            if self.visits[hold_visit_id]["visit_status"] == "held":
                self.visits[hold_visit_id]["visit_status"] = "cancelled"
        for row in self.schedules:
            if row["visit_id"] == hold_visit_id and row["schedule_status"] == "held":
                row["schedule_status"] = "released"
                row["released_at"] = now_str
        entry["waiting_status"] = final_waiting_status
        return copy.deepcopy(entry)

    def release_waiting_list_offer_tx(
        self,
        waiting_id: str,
        *,
        final_waiting_status: str,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Release a declined/expired hold while preserving full audit history."""
        with self._lock:
            now_str = now_iso or _now_iso()
            return self._release_offer_unlocked(
                waiting_id,
                final_waiting_status=final_waiting_status,
                now_str=now_str,
            )

    def mark_waiting_list_offered_tx(
        self,
        waiting_id: str,
        *,
        offered_technician_id: str,
        offered_date: str,
        offered_slot_code: str,
    ) -> dict[str, Any]:
        return self.hold_waiting_list_offer_tx(
            waiting_id,
            offered_technician_id=offered_technician_id,
            offered_date=offered_date,
            offered_slot_code=offered_slot_code,
        )

    def promote_waiting_list_tx(
        self,
        waiting_id: str,
        *,
        service_date: str,
        technician_id: str,
        slot_code: str,
    ) -> dict[str, Any]:
        entry = self.waiting_list.get(waiting_id)
        if entry is not None and entry.get("assigned_visit_id") in self.visits:
            return self.accept_waiting_list_offer_tx(waiting_id)

        with self._lock:
            snapshot = (
                copy.deepcopy(self.visits),
                copy.deepcopy(self.schedules),
                copy.deepcopy(self.waiting_list),
                self._next_schedule_id,
            )
            try:
                entry = self.waiting_list[waiting_id]
                new_visit_id = f"VISIT-WL-{uuid.uuid4().hex[:6].upper()}"
                visit = {
                    "visit_id": new_visit_id,
                    "customer_id": entry["customer_id"],
                    "technician_id": technician_id,
                    "appliance_type": entry["appliance_type"],
                    "issue_summary": entry["issue_summary"],
                    "scheduled_date": service_date,
                    "slot_code": slot_code,
                    "visit_status": "confirmed",
                    "notes": f"Promoted from waiting list {waiting_id} after customer acceptance",
                }
                self.visits[new_visit_id] = visit
                self._insert_schedule_checked(
                    technician_id=technician_id,
                    scheduled_date=service_date,
                    slot_code=slot_code,
                    visit_id=new_visit_id,
                    schedule_status="booked",
                )
                entry["waiting_status"] = "promoted"
                entry["assigned_visit_id"] = new_visit_id
                return copy.deepcopy(visit)
            except Exception:
                self.visits, self.schedules, self.waiting_list, self._next_schedule_id = snapshot
                raise

    def reschedule_visit_tx(
        self,
        visit_id: str,
        *,
        new_date: str,
        new_technician_id: str,
        new_slot_code: str,
        fail_after_release: bool = False,
    ) -> dict[str, Any]:
        snapshot = (copy.deepcopy(self.visits), copy.deepcopy(self.schedules), self._next_schedule_id)
        try:
            visit = self.visits[visit_id]
            now = _now_iso()
            for row in self.schedules:
                if row["visit_id"] == visit_id and row["schedule_status"] in {"booked", "held"}:
                    row["schedule_status"] = "released"
                    row["released_at"] = now
            if fail_after_release:
                raise RuntimeError("Simulated transactional failure after releasing old slot.")
            self._insert_schedule_checked(
                technician_id=new_technician_id,
                scheduled_date=new_date,
                slot_code=new_slot_code,
                visit_id=visit_id,
                schedule_status="booked",
            )
            visit["scheduled_date"] = new_date
            visit["technician_id"] = new_technician_id
            visit["slot_code"] = new_slot_code
            visit["visit_status"] = "scheduled"
            return copy.deepcopy(visit)
        except Exception:
            # Atomic rollback: original appointment and slot lock are completely preserved.
            self.visits, self.schedules, self._next_schedule_id = snapshot
            raise


class PostgresSchedulingRepository:
    """Real transactional PostgreSQL scheduling repository (lazy-imports `psycopg`)."""

    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn or get_settings().postgres_dsn

    def ping(self) -> bool:
        """Verify live PostgreSQL connectivity with an actual SQL query."""
        import psycopg

        with psycopg.connect(self.dsn, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                row = cur.fetchone()
                return bool(row and row[0] == 1)

    @property
    def visits(self) -> dict[str, dict[str, Any]]:
        """Live read-through snapshot of `visits` keyed by `visit_id`."""
        return self.list_visits()

    @property
    def schedules(self) -> list[dict[str, Any]]:
        """Live read-through list of all `schedules` rows (including audit history)."""
        return self.list_schedules()

    def list_technicians(self, *, active_only: bool = True) -> list[dict[str, Any]]:
        import psycopg

        query = """
            SELECT technician_id, full_name, phone_number, skills, service_zones,
                   max_daily_slots, is_active
            FROM technicians
        """
        if active_only:
            query += " WHERE is_active = TRUE"
        query += " ORDER BY technician_id"
        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(query)
                rows = cur.fetchall()
        return [
            {
                "technician_id": r[0],
                "full_name": r[1],
                "phone_number": r[2],
                "skills": list(r[3] or []),
                "service_zones": list(r[4] or []),
                "max_daily_slots": int(r[5]),
                "is_active": bool(r[6]),
            }
            for r in rows
        ]

    def list_customers(self) -> dict[str, dict[str, Any]]:
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT customer_id, full_name, phone_number, preferred_language,
                           service_zone, address_line, do_not_call, do_not_call_updated_at
                    FROM customers
                    ORDER BY customer_id
                    """
                )
                rows = cur.fetchall()
        return {
            r[0]: {
                "customer_id": r[0],
                "full_name": r[1],
                "phone_number": r[2],
                "preferred_language": r[3],
                "service_zone": r[4],
                "address_line": r[5],
                "do_not_call": bool(r[6]),
                "do_not_call_updated_at": r[7].isoformat() if r[7] else None,
            }
            for r in rows
        }

    def list_visits(self) -> dict[str, dict[str, Any]]:
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT visit_id, customer_id, technician_id, appliance_type,
                           issue_summary, scheduled_date, slot_code, visit_status,
                           notes, created_at, updated_at
                    FROM visits
                    ORDER BY visit_id
                    """
                )
                rows = cur.fetchall()
        return {
            r[0]: {
                "visit_id": r[0],
                "customer_id": r[1],
                "technician_id": r[2],
                "appliance_type": r[3],
                "issue_summary": r[4],
                "scheduled_date": str(r[5]),
                "slot_code": r[6],
                "visit_status": r[7],
                "notes": r[8],
                "created_at": r[9].isoformat() if r[9] else None,
                "updated_at": r[10].isoformat() if r[10] else None,
            }
            for r in rows
        }

    def get_visit(self, visit_id: str) -> dict[str, Any] | None:
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT visit_id, customer_id, technician_id, appliance_type,
                           issue_summary, scheduled_date, slot_code, visit_status,
                           notes, created_at, updated_at
                    FROM visits
                    WHERE visit_id = %s
                    """,
                    (visit_id,),
                )
                r = cur.fetchone()
        if r is None:
            return None
        return {
            "visit_id": r[0],
            "customer_id": r[1],
            "technician_id": r[2],
            "appliance_type": r[3],
            "issue_summary": r[4],
            "scheduled_date": str(r[5]),
            "slot_code": r[6],
            "visit_status": r[7],
            "notes": r[8],
            "created_at": r[9].isoformat() if r[9] else None,
            "updated_at": r[10].isoformat() if r[10] else None,
        }

    def list_schedules(self) -> list[dict[str, Any]]:
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT schedule_id, technician_id, scheduled_date, slot_code,
                           visit_id, schedule_status, assigned_at, released_at
                    FROM schedules
                    ORDER BY schedule_id
                    """
                )
                rows = cur.fetchall()
        return [
            {
                "schedule_id": int(r[0]),
                "technician_id": r[1],
                "scheduled_date": str(r[2]),
                "slot_code": r[3],
                "visit_id": r[4],
                "schedule_status": r[5],
                "assigned_at": r[6].isoformat() if r[6] else None,
                "released_at": r[7].isoformat() if r[7] else None,
            }
            for r in rows
        ]

    def list_schedules_for_date(self, service_date: str) -> list[dict[str, Any]]:
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT schedule_id, technician_id, scheduled_date, slot_code,
                           visit_id, schedule_status, assigned_at, released_at
                    FROM schedules
                    WHERE scheduled_date = %s
                    ORDER BY schedule_id
                    """,
                    (service_date,),
                )
                rows = cur.fetchall()
        return [
            {
                "schedule_id": int(r[0]),
                "technician_id": r[1],
                "scheduled_date": str(r[2]),
                "slot_code": r[3],
                "visit_id": r[4],
                "schedule_status": r[5],
                "assigned_at": r[6].isoformat() if r[6] else None,
                "released_at": r[7].isoformat() if r[7] else None,
            }
            for r in rows
        ]

    def list_waiting_list(self, service_date: str) -> list[dict[str, Any]]:
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT waiting_id, customer_id, appliance_type, issue_summary,
                           preferred_date, preferred_slot_code, priority, waiting_status,
                           assigned_visit_id, offered_technician_id, offered_date,
                           offered_slot_code, offer_expires_at, created_at, updated_at
                    FROM waiting_list
                    WHERE preferred_date = %s
                    ORDER BY created_at, waiting_id
                    """,
                    (service_date,),
                )
                rows = cur.fetchall()
        return [
            {
                "waiting_id": r[0],
                "customer_id": r[1],
                "appliance_type": r[2],
                "issue_summary": r[3],
                "preferred_date": str(r[4]),
                "preferred_slot_code": r[5],
                "priority": r[6],
                "waiting_status": r[7],
                "assigned_visit_id": r[8],
                "offered_technician_id": r[9],
                "offered_date": str(r[10]) if r[10] else None,
                "offered_slot_code": r[11],
                "offer_expires_at": r[12].isoformat() if r[12] else None,
                "created_at": r[13].isoformat() if r[13] else None,
                "updated_at": r[14].isoformat() if r[14] else None,
            }
            for r in rows
        ]

    def get_waiting_entry(self, waiting_id: str) -> dict[str, Any] | None:
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT waiting_id, customer_id, appliance_type, issue_summary,
                           preferred_date, preferred_slot_code, priority, waiting_status,
                           assigned_visit_id, offered_technician_id, offered_date,
                           offered_slot_code, offer_expires_at, created_at, updated_at
                    FROM waiting_list
                    WHERE waiting_id = %s
                    """,
                    (waiting_id,),
                )
                r = cur.fetchone()
        if r is None:
            return None
        return {
            "waiting_id": r[0],
            "customer_id": r[1],
            "appliance_type": r[2],
            "issue_summary": r[3],
            "preferred_date": str(r[4]),
            "preferred_slot_code": r[5],
            "priority": r[6],
            "waiting_status": r[7],
            "assigned_visit_id": r[8],
            "offered_technician_id": r[9],
            "offered_date": str(r[10]) if r[10] else None,
            "offered_slot_code": r[11],
            "offer_expires_at": r[12].isoformat() if r[12] else None,
            "created_at": r[13].isoformat() if r[13] else None,
            "updated_at": r[14].isoformat() if r[14] else None,
        }

    def confirm_visit_tx(self, visit_id: str) -> dict[str, Any]:
        """Atomically confirm a visit in PostgreSQL while keeping its slot locked."""
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE visits
                    SET visit_status = 'confirmed', updated_at = NOW()
                    WHERE visit_id = %s
                    RETURNING visit_id, customer_id, technician_id, scheduled_date, slot_code, visit_status
                    """,
                    (visit_id,),
                )
                row = cur.fetchone()
                if row is None:
                    raise KeyError(f"Visit not found: {visit_id}")
            conn.commit()
        return {
            "visit_id": row[0],
            "customer_id": row[1],
            "technician_id": row[2],
            "scheduled_date": str(row[3]),
            "slot_code": row[4],
            "visit_status": row[5],
        }

    def mark_waiting_list_offered_tx(
        self,
        waiting_id: str,
        *,
        offered_technician_id: str,
        offered_date: str,
        offered_slot_code: str,
    ) -> dict[str, Any]:
        return self.hold_waiting_list_offer_tx(
            waiting_id,
            offered_technician_id=offered_technician_id,
            offered_date=offered_date,
            offered_slot_code=offered_slot_code,
        )

    def promote_waiting_list_tx(
        self,
        waiting_id: str,
        *,
        service_date: str,
        technician_id: str,
        slot_code: str,
    ) -> dict[str, Any]:
        """Promote a waiting-list entry after customer acceptance (atomic PostgreSQL tx)."""
        entry = self.get_waiting_entry(waiting_id)
        if entry is not None and entry.get("assigned_visit_id"):
            return self.accept_waiting_list_offer_tx(waiting_id)

        import psycopg

        new_visit_id = f"VISIT-WL-{uuid.uuid4().hex[:6].upper()}"
        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT customer_id, appliance_type, issue_summary
                    FROM waiting_list
                    WHERE waiting_id = %s
                    FOR UPDATE
                    """,
                    (waiting_id,),
                )
                row = cur.fetchone()
                if row is None:
                    raise KeyError(f"Waiting-list entry not found: {waiting_id}")
                customer_id, appliance_type, issue_summary = row
                cur.execute(
                    """
                    INSERT INTO visits (
                        visit_id, customer_id, technician_id, appliance_type,
                        issue_summary, scheduled_date, slot_code, visit_status, notes
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 'confirmed', %s)
                    """,
                    (
                        new_visit_id,
                        customer_id,
                        technician_id,
                        appliance_type,
                        issue_summary,
                        service_date,
                        slot_code,
                        f"Promoted from waiting list {waiting_id} after customer acceptance",
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO schedules (
                        technician_id, scheduled_date, slot_code, visit_id, schedule_status
                    )
                    VALUES (%s, %s, %s, %s, 'booked')
                    """,
                    (technician_id, service_date, slot_code, new_visit_id),
                )
                cur.execute(
                    """
                    UPDATE waiting_list
                    SET waiting_status = 'promoted',
                        assigned_visit_id = %s,
                        updated_at = NOW()
                    WHERE waiting_id = %s
                    """,
                    (new_visit_id, waiting_id),
                )
            conn.commit()
        return self.get_visit(new_visit_id) or {"visit_id": new_visit_id, "visit_status": "confirmed"}

    def mark_customer_do_not_call(self, customer_id: str) -> bool:
        """Explicit persistent opt-out update; never cleared by seeding."""
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE customers
                    SET do_not_call = TRUE,
                        do_not_call_updated_at = NOW()
                    WHERE customer_id = %s
                    """,
                    (customer_id,),
                )
                updated = (cur.rowcount or 0) > 0
            conn.commit()
        return updated

    def cancel_and_release_slot_tx(self, visit_id: str) -> dict[str, Any]:
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE visits
                    SET visit_status = 'cancelled', updated_at = NOW()
                    WHERE visit_id = %s
                    RETURNING visit_id, customer_id, technician_id, scheduled_date, slot_code, visit_status
                    """,
                    (visit_id,),
                )
                row = cur.fetchone()
                if row is None:
                    raise KeyError(f"Visit not found: {visit_id}")
                cur.execute(
                    """
                    UPDATE schedules
                    SET schedule_status = 'released', released_at = NOW()
                    WHERE visit_id = %s AND schedule_status IN ('booked', 'held')
                    """,
                    (visit_id,),
                )
            conn.commit()
        return {
            "visit_id": row[0],
            "customer_id": row[1],
            "technician_id": row[2],
            "scheduled_date": str(row[3]),
            "slot_code": row[4],
            "visit_status": row[5],
        }

    def reschedule_visit_tx(
        self,
        visit_id: str,
        *,
        new_date: str,
        new_technician_id: str,
        new_slot_code: str,
        fail_after_release: bool = False,
    ) -> dict[str, Any]:
        """Atomic PostgreSQL reschedule transaction.

        Validates visit and destination technician (active, skill, zone), releases the
        original slot, inserts the new slot (guarded by `uq_schedules_active_technician_slot`),
        and updates `visits` inside one transaction. Any failure—including controlled
        `fail_after_release=True`—rolls back the entire transaction and preserves the
        original booking.
        """
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT v.visit_id, v.appliance_type, c.service_zone
                        FROM visits v
                        JOIN customers c ON c.customer_id = v.customer_id
                        WHERE v.visit_id = %s
                        FOR UPDATE OF v
                        """,
                        (visit_id,),
                    )
                    visit_info = cur.fetchone()
                    if visit_info is None:
                        raise KeyError(f"Visit not found: {visit_id}")
                    _, appliance_type, service_zone = visit_info

                    cur.execute(
                        """
                        UPDATE schedules
                        SET schedule_status = 'released', released_at = NOW()
                        WHERE visit_id = %s AND schedule_status IN ('booked', 'held')
                        """,
                        (visit_id,),
                    )
                    if fail_after_release:
                        raise RuntimeError(
                            "Simulated transactional failure after releasing old slot."
                        )
                    # Enforced by partial unique index `uq_schedules_active_technician_slot`.
                    cur.execute(
                        """
                        INSERT INTO schedules (
                            technician_id, scheduled_date, slot_code, visit_id, schedule_status
                        )
                        VALUES (%s, %s, %s, %s, 'booked')
                        """,
                        (new_technician_id, new_date, new_slot_code, visit_id),
                    )
                    cur.execute(
                        """
                        SELECT technician_id, skills, service_zones, is_active
                        FROM technicians
                        WHERE technician_id = %s
                        """,
                        (new_technician_id,),
                    )
                    tech_row = cur.fetchone()
                    if tech_row is None or not bool(tech_row[3]):
                        raise ValueError(f"Destination technician unavailable: {new_technician_id}")
                    tech_skills = list(tech_row[1] or [])
                    tech_zones = list(tech_row[2] or [])
                    if appliance_type not in tech_skills:
                        raise ValueError(
                            f"Technician {new_technician_id} lacks skill for {appliance_type}."
                        )
                    if service_zone not in tech_zones:
                        raise ValueError(
                            f"Technician {new_technician_id} does not serve zone {service_zone}."
                        )
                    cur.execute(
                        """
                        UPDATE visits
                        SET technician_id = %s,
                            scheduled_date = %s,
                            slot_code = %s,
                            visit_status = 'scheduled',
                            updated_at = NOW()
                        WHERE visit_id = %s
                        RETURNING visit_id, customer_id, technician_id, scheduled_date, slot_code, visit_status
                        """,
                        (new_technician_id, new_date, new_slot_code, visit_id),
                    )
                    row = cur.fetchone()
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return {
            "visit_id": row[0],
            "customer_id": row[1],
            "technician_id": row[2],
            "scheduled_date": str(row[3]),
            "slot_code": row[4],
            "visit_status": row[5],
        }

    def hold_waiting_list_offer_tx(
        self,
        waiting_id: str,
        *,
        offered_technician_id: str,
        offered_date: str,
        offered_slot_code: str,
        ttl_minutes: int = 30,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Atomically hold a slot in PostgreSQL for a waiting-list offer.

        Uses `SELECT ... FOR UPDATE` on `waiting_list` and inserts a `held` row in
        `schedules`, which is guarded by `uq_schedules_active_technician_slot`.
        """
        import psycopg

        now_dt = _parse_iso(now_iso) if now_iso else datetime.now(timezone.utc)
        expires_at = now_dt + timedelta(minutes=ttl_minutes)
        hold_visit_id = f"VISIT-HOLD-{uuid.uuid4().hex[:6].upper()}"

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT customer_id, appliance_type, issue_summary, waiting_status
                    FROM waiting_list
                    WHERE waiting_id = %s
                    FOR UPDATE
                    """,
                    (waiting_id,),
                )
                entry = cur.fetchone()
                if entry is None:
                    raise KeyError(f"Waiting-list entry not found: {waiting_id}")
                customer_id, appliance_type, issue_summary, waiting_status = entry
                if waiting_status != "waiting":
                    raise SlotAlreadyBookedError(
                        f"Waiting-list entry {waiting_id} is '{waiting_status}', not 'waiting'."
                    )

                cur.execute(
                    """
                    INSERT INTO visits (
                        visit_id, customer_id, technician_id, appliance_type,
                        issue_summary, scheduled_date, slot_code, visit_status, notes
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 'held', %s)
                    """,
                    (
                        hold_visit_id,
                        customer_id,
                        offered_technician_id,
                        appliance_type,
                        issue_summary,
                        offered_date,
                        offered_slot_code,
                        f"Temporary offer hold for {waiting_id} (expires {expires_at.isoformat()})",
                    ),
                )
                # Enforced by partial unique index `uq_schedules_active_technician_slot`.
                cur.execute(
                    """
                    INSERT INTO schedules (
                        technician_id, scheduled_date, slot_code, visit_id, schedule_status
                    )
                    VALUES (%s, %s, %s, %s, 'held')
                    """,
                    (offered_technician_id, offered_date, offered_slot_code, hold_visit_id),
                )
                cur.execute(
                    """
                    UPDATE waiting_list
                    SET waiting_status = 'offered',
                        assigned_visit_id = %s,
                        offered_technician_id = %s,
                        offered_date = %s,
                        offered_slot_code = %s,
                        offer_expires_at = %s,
                        updated_at = NOW()
                    WHERE waiting_id = %s
                    """,
                    (
                        hold_visit_id,
                        offered_technician_id,
                        offered_date,
                        offered_slot_code,
                        expires_at,
                        waiting_id,
                    ),
                )
            conn.commit()
        return {
            "waiting_id": waiting_id,
            "waiting_status": "offered",
            "assigned_visit_id": hold_visit_id,
            "offered_technician_id": offered_technician_id,
            "offered_date": offered_date,
            "offered_slot_code": offered_slot_code,
            "offer_expires_at": expires_at.isoformat(),
        }

    def accept_waiting_list_offer_tx(
        self,
        waiting_id: str,
        *,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Atomically promote a held PostgreSQL offer into a confirmed booking.

        Locks both `waiting_list` and `schedules` rows with `SELECT ... FOR UPDATE`
        and relies on `uq_schedules_active_technician_slot` to prevent concurrent
        double bookings.
        """
        import psycopg

        now_dt = _parse_iso(now_iso) if now_iso else datetime.now(timezone.utc)
        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT assigned_visit_id, waiting_status, offer_expires_at
                    FROM waiting_list
                    WHERE waiting_id = %s
                    FOR UPDATE
                    """,
                    (waiting_id,),
                )
                row = cur.fetchone()
                if row is None:
                    raise KeyError(f"Waiting-list entry not found: {waiting_id}")
                hold_visit_id, waiting_status, offer_expires_at = row
                if waiting_status != "offered":
                    raise SlotAlreadyBookedError(
                        f"Waiting-list entry {waiting_id} is '{waiting_status}', not 'offered'."
                    )
                if offer_expires_at is not None and now_dt >= offer_expires_at:
                    cur.execute(
                        """
                        UPDATE visits
                        SET visit_status = 'cancelled', updated_at = NOW()
                        WHERE visit_id = %s AND visit_status = 'held'
                        """,
                        (hold_visit_id,),
                    )
                    cur.execute(
                        """
                        UPDATE schedules
                        SET schedule_status = 'released', released_at = %s
                        WHERE visit_id = %s AND schedule_status = 'held'
                        """,
                        (now_dt, hold_visit_id),
                    )
                    cur.execute(
                        """
                        UPDATE waiting_list
                        SET waiting_status = 'expired', updated_at = NOW()
                        WHERE waiting_id = %s
                        """,
                        (waiting_id,),
                    )
                    conn.commit()
                    raise TimeoutError(f"Offer for {waiting_id} expired at {offer_expires_at}.")

                cur.execute(
                    """
                    SELECT schedule_id
                    FROM schedules
                    WHERE visit_id = %s AND schedule_status = 'held'
                    FOR UPDATE
                    """,
                    (hold_visit_id,),
                )
                if cur.fetchone() is None:
                    raise SlotAlreadyBookedError(f"Held schedule lock missing for {waiting_id}.")

                cur.execute(
                    """
                    UPDATE schedules
                    SET schedule_status = 'booked'
                    WHERE visit_id = %s AND schedule_status = 'held'
                    """,
                    (hold_visit_id,),
                )
                cur.execute(
                    """
                    UPDATE visits
                    SET visit_status = 'confirmed', updated_at = NOW()
                    WHERE visit_id = %s AND visit_status = 'held'
                    RETURNING visit_id, customer_id, technician_id, scheduled_date, slot_code, visit_status
                    """,
                    (hold_visit_id,),
                )
                visit_row = cur.fetchone()
                cur.execute(
                    """
                    UPDATE waiting_list
                    SET waiting_status = 'promoted', updated_at = NOW()
                    WHERE waiting_id = %s
                    """,
                    (waiting_id,),
                )
            conn.commit()
        return {
            "visit_id": visit_row[0],
            "customer_id": visit_row[1],
            "technician_id": visit_row[2],
            "scheduled_date": str(visit_row[3]),
            "slot_code": visit_row[4],
            "visit_status": visit_row[5],
        }

    def release_waiting_list_offer_tx(
        self,
        waiting_id: str,
        *,
        final_waiting_status: str,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Release a declined/expired PostgreSQL offer hold while preserving audit history."""
        import psycopg

        now_dt = _parse_iso(now_iso) if now_iso else datetime.now(timezone.utc)
        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT assigned_visit_id
                    FROM waiting_list
                    WHERE waiting_id = %s
                    FOR UPDATE
                    """,
                    (waiting_id,),
                )
                row = cur.fetchone()
                if row is None:
                    raise KeyError(f"Waiting-list entry not found: {waiting_id}")
                hold_visit_id = row[0]

                if hold_visit_id is not None:
                    cur.execute(
                        """
                        UPDATE visits
                        SET visit_status = 'cancelled', updated_at = NOW()
                        WHERE visit_id = %s AND visit_status = 'held'
                        """,
                        (hold_visit_id,),
                    )
                    cur.execute(
                        """
                        UPDATE schedules
                        SET schedule_status = 'released', released_at = %s
                        WHERE visit_id = %s AND schedule_status = 'held'
                        """,
                        (now_dt, hold_visit_id),
                    )
                cur.execute(
                    """
                    UPDATE waiting_list
                    SET waiting_status = %s, updated_at = NOW()
                    WHERE waiting_id = %s
                    """,
                    (final_waiting_status, waiting_id),
                )
            conn.commit()
        return {
            "waiting_id": waiting_id,
            "waiting_status": final_waiting_status,
            "released_visit_id": hold_visit_id,
        }
