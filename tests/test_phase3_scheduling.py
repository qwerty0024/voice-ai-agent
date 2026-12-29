"""Phase 3 deterministic technician scheduling engine tests.

All tests in `TestPhase3SchedulingEngine` run offline against
`InMemorySchedulingRepository` (mock repository mirroring PostgreSQL constraints).
`TestPhase3LivePostgres` probes port 5432 and is skipped truthfully when
PostgreSQL is unavailable locally.
"""

from __future__ import annotations

import socket
import sys
import threading
import unittest
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_agent.db.persistence import persist_workflow_artifacts
from voice_agent.models import (
    DecisionAction,
    EscalationReason,
    SafetyFlags,
    SafetyFlagType,
    SafetySeverity,
)
from voice_agent.rag import answer_faq_question
from voice_agent.scheduling import (
    InMemorySchedulingRepository,
    SchedulingEngine,
    SlotAlreadyBookedError,
)


def _postgres_port_open() -> bool:
    sock = socket.socket()
    sock.settimeout(0.3)
    try:
        sock.connect(("127.0.0.1", 5432))
        return True
    except OSError:
        return False
    finally:
        sock.close()


SERVICE_DATE = "2026-12-30"


class TestPhase3SchedulingEngine(unittest.TestCase):
    """Offline deterministic tests using `InMemorySchedulingRepository`."""

    def setUp(self) -> None:
        self.repo = InMemorySchedulingRepository(seed_mock_data=True)
        self.engine = SchedulingEngine(self.repo)

    def test_availability_and_technician_wise_schedule(self) -> None:
        grid = self.engine.build_technician_schedule(SERVICE_DATE)
        self.assertEqual(set(grid.keys()), {"TECH-001", "TECH-002", "TECH-003"})
        for tech_id, slots in grid.items():
            self.assertEqual(len(slots), 4, f"{tech_id} must have 4 daily slots")

        open_slots = self.engine.get_available_slots(SERVICE_DATE)
        open_keys = {(s["technician_id"], s["slot_code"]) for s in open_slots}
        self.assertEqual(open_keys, {("TECH-002", "SLOT_4"), ("TECH-003", "SLOT_4")})

    def test_skill_and_zone_matching(self) -> None:
        # TECH-002 (South/Central) has Water Purifier skill & open SLOT_4
        wp_south = self.engine.get_available_slots(
            SERVICE_DATE, appliance_type="Water Purifier", service_zone="South"
        )
        self.assertEqual(len(wp_south), 1)
        self.assertEqual(wp_south[0]["technician_id"], "TECH-002")

        # No technician in North zone has an open slot on 2026-12-30 (TECH-001 is 4/4 full)
        ac_north = self.engine.get_available_slots(
            SERVICE_DATE, appliance_type="AC", service_zone="North"
        )
        self.assertEqual(ac_north, [])

        # Wrong appliance skill returns no matches
        geyser_south = self.engine.get_available_slots(
            SERVICE_DATE, appliance_type="Geyser", service_zone="South"
        )
        self.assertEqual(geyser_south, [])

    def test_double_booking_prevented(self) -> None:
        with self.assertRaises(SlotAlreadyBookedError):
            self.repo._insert_schedule_checked(
                technician_id="TECH-001",
                scheduled_date=SERVICE_DATE,
                slot_code="SLOT_1",
                visit_id="VISIT-DUP-TEST",
                schedule_status="booked",
            )

    def test_cancellation_releases_slot_preserves_history_no_auto_assign(self) -> None:
        decision = self.engine.cancel_and_release_slot("VISIT-001")
        self.assertEqual(decision.action, DecisionAction.CANCEL_AND_RELEASE_SLOT)
        self.assertIn("no auto-reassignment", decision.reason.lower())

        # Visit marked cancelled
        visit = self.repo.get_visit("VISIT-001")
        self.assertIsNotNone(visit)
        self.assertEqual(visit["visit_status"], "cancelled")

        # Old schedule preserved with released_at timestamp
        matching_scheds = [s for s in self.repo.schedules if s["visit_id"] == "VISIT-001"]
        self.assertEqual(len(matching_scheds), 1)
        self.assertEqual(matching_scheds[0]["schedule_status"], "released")
        self.assertIsNotNone(matching_scheds[0]["released_at"])

        # Slot is open and NOT auto-assigned to waiting list
        open_keys = {
            (s["technician_id"], s["slot_code"])
            for s in self.engine.get_available_slots(SERVICE_DATE)
        }
        self.assertIn(("TECH-001", "SLOT_1"), open_keys)
        self.assertTrue(
            all(w["waiting_status"] == "waiting" for w in self.repo.waiting_list.values())
        )

    def test_waiting_list_priority_offers_only_then_accept(self) -> None:
        results = self.engine.process_waiting_list(SERVICE_DATE)
        # Priority order: urgent (WAIT-001) -> high (WAIT-002) -> normal (WAIT-003, WAIT-004)
        self.assertEqual(
            [r["waiting_id"] for r in results],
            ["WAIT-001", "WAIT-002", "WAIT-003", "WAIT-004"],
        )

        by_id = {r["waiting_id"]: r for r in results}
        # WAIT-001 (Water Purifier, South, urgent) offered TECH-002 SLOT_4
        self.assertEqual(by_id["WAIT-001"]["status"], "offered")
        self.assertEqual(by_id["WAIT-001"]["offered_slot"]["technician_id"], "TECH-002")
        self.assertEqual(by_id["WAIT-001"]["offered_slot"]["slot_code"], "SLOT_4")

        # WAIT-002 (Geyser, East, high) offered TECH-003 SLOT_4
        self.assertEqual(by_id["WAIT-002"]["status"], "offered")
        self.assertEqual(by_id["WAIT-002"]["offered_slot"]["technician_id"], "TECH-003")
        self.assertEqual(by_id["WAIT-002"]["offered_slot"]["slot_code"], "SLOT_4")

        # WAIT-003 & WAIT-004 stay waiting (no matching open slots left)
        self.assertEqual(by_id["WAIT-003"]["status"], "waiting")
        self.assertEqual(by_id["WAIT-004"]["status"], "waiting")

        # Offered slots are temporarily HELD (not confirmed/booked, and NOT open to others).
        open_keys = {
            (s["technician_id"], s["slot_code"])
            for s in self.engine.get_available_slots(SERVICE_DATE)
        }
        self.assertNotIn(("TECH-002", "SLOT_4"), open_keys)
        self.assertNotIn(("TECH-003", "SLOT_4"), open_keys)
        held_rows = [s for s in self.repo.schedules if s["schedule_status"] == "held"]
        self.assertEqual(len(held_rows), 2)

        # Now customer accepts WAIT-001 offer -> atomically held -> confirmed / booked
        accept = self.engine.accept_waiting_list_offer(
            "WAIT-001",
            service_date=SERVICE_DATE,
            technician_id="TECH-002",
            slot_code="SLOT_4",
        )
        self.assertEqual(accept.action, DecisionAction.PROMOTE_WAITING_LIST)
        self.assertEqual(self.repo.get_waiting_entry("WAIT-001")["waiting_status"], "promoted")
        booked_rows = [
            s
            for s in self.repo.schedules
            if s["technician_id"] == "TECH-002"
            and s["slot_code"] == "SLOT_4"
            and s["schedule_status"] == "booked"
        ]
        self.assertEqual(len(booked_rows), 1)

    def test_two_customers_cannot_concurrently_accept_same_slot(self) -> None:
        # Place two waiting customers targeting the exact same slot (TECH-002 SLOT_4)
        self.engine.process_waiting_list(SERVICE_DATE, now_iso="2026-12-29T10:00:00+00:00")
        # Create a second competing waiting-list entry attempting to book the same held slot
        self.repo.waiting_list["WAIT-COMPETE"] = {
            "waiting_id": "WAIT-COMPETE",
            "customer_id": "CUST-102",
            "appliance_type": "Water Purifier",
            "issue_summary": "RO filter slow",
            "preferred_date": SERVICE_DATE,
            "preferred_slot_code": "SLOT_4",
            "priority": "urgent",
            "waiting_status": "offered",
            "created_at": "2026-12-29T08:05:00+00:00",
            "assigned_visit_id": None,
            "offered_technician_id": "TECH-002",
            "offered_date": SERVICE_DATE,
            "offered_slot_code": "SLOT_4",
            "offer_expires_at": "2026-12-29T10:30:00+00:00",
        }

        outcomes: list[DecisionAction] = []
        lock = threading.Lock()
        barrier = threading.Barrier(2)

        def _accept(waiting_id: str) -> None:
            barrier.wait()
            dec = self.engine.accept_waiting_list_offer(
                waiting_id,
                service_date=SERVICE_DATE,
                technician_id="TECH-002",
                slot_code="SLOT_4",
                now_iso="2026-12-29T10:05:00+00:00",
            )
            with lock:
                outcomes.append(dec.action)

        t1 = threading.Thread(target=_accept, args=("WAIT-001",))
        t2 = threading.Thread(target=_accept, args=("WAIT-COMPETE",))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        # Exactly ONE customer wins; the second is rejected cleanly with no duplicate booking
        self.assertEqual(outcomes.count(DecisionAction.PROMOTE_WAITING_LIST), 1)
        self.assertEqual(outcomes.count(DecisionAction.ESCALATE_TO_HUMAN), 1)
        active_bookings = [
            s
            for s in self.repo.schedules
            if s["technician_id"] == "TECH-002"
            and s["slot_code"] == "SLOT_4"
            and s["schedule_status"] in {"booked", "held"}
        ]
        self.assertEqual(len(active_bookings), 1)

    def test_expired_offer_releases_hold_and_preserves_history(self) -> None:
        self.engine.process_waiting_list(
            SERVICE_DATE,
            offer_ttl_minutes=30,
            now_iso="2026-12-29T10:00:00+00:00",
        )
        # Before expiry: slot is NOT open
        self.assertEqual(self.engine.get_available_slots(SERVICE_DATE), [])

        # After expiry (10:31): late accept fails and releases the hold
        late = self.engine.accept_waiting_list_offer(
            "WAIT-001",
            now_iso="2026-12-29T10:31:00+00:00",
        )
        self.assertEqual(late.action, DecisionAction.NO_ACTION)
        self.assertIn("expired", late.reason.lower())
        self.assertEqual(self.repo.get_waiting_entry("WAIT-001")["waiting_status"], "expired")

        # Audit history preserved with released_at, and TECH-002 SLOT_4 is open again
        released = [s for s in self.repo.schedules if s["schedule_status"] == "released"]
        self.assertEqual(len(released), 1)
        self.assertIsNotNone(released[0]["released_at"])
        open_keys = {
            (s["technician_id"], s["slot_code"])
            for s in self.engine.get_available_slots(SERVICE_DATE)
        }
        self.assertIn(("TECH-002", "SLOT_4"), open_keys)

        # Sweep remaining stale offer (WAIT-002)
        expired_decisions = self.engine.expire_stale_offers(
            SERVICE_DATE,
            now_iso="2026-12-29T10:31:00+00:00",
        )
        self.assertEqual(len(expired_decisions), 1)
        self.assertEqual(self.repo.get_waiting_entry("WAIT-002")["waiting_status"], "expired")

    def test_declined_offer_releases_hold_and_preserves_history(self) -> None:
        self.engine.process_waiting_list(SERVICE_DATE)
        dec = self.engine.decline_waiting_list_offer("WAIT-001")
        self.assertEqual(dec.action, DecisionAction.CANCEL_AND_RELEASE_SLOT)
        self.assertEqual(self.repo.get_waiting_entry("WAIT-001")["waiting_status"], "cancelled")
        open_keys = {
            (s["technician_id"], s["slot_code"])
            for s in self.engine.get_available_slots(SERVICE_DATE)
        }
        self.assertIn(("TECH-002", "SLOT_4"), open_keys)
        released = [s for s in self.repo.schedules if s["schedule_status"] == "released"]
        self.assertEqual(len(released), 1)

    def test_waiting_list_safety_emergency_escalates_distinct_from_urgent_priority(self) -> None:
        # Modify WAIT-001 issue_summary to include a real burning smell hazard
        self.repo.waiting_list["WAIT-001"]["issue_summary"] = "Burning smell from unit plug"
        results = self.engine.process_waiting_list(SERVICE_DATE)
        wait_001 = next(r for r in results if r["waiting_id"] == "WAIT-001")
        self.assertEqual(wait_001["status"], "escalated_safety")
        self.assertEqual(wait_001["decision"].action, DecisionAction.ESCALATE_TO_HUMAN)
        self.assertEqual(
            wait_001["decision"].escalation_reason,
            EscalationReason.SAFETY_HAZARD,
        )
        self.assertIsNone(wait_001["offered_slot"])

    def test_postgres_schema_offer_reservation_readiness(self) -> None:
        """Schema-level verification (does NOT claim live PostgreSQL concurrency passed)."""
        import inspect
        from voice_agent.db.postgres.init_db import read_schema_sql
        from voice_agent.scheduling import PostgresSchedulingRepository

        sql = read_schema_sql()
        # 1) offer_expires_at & offer reservation columns + idempotent ALTER TABLE upgrades
        for col in (
            "offer_expires_at",
            "offered_technician_id",
            "offered_date",
            "offered_slot_code",
        ):
            self.assertIn(col, sql)
            self.assertIn(f"ADD COLUMN IF NOT EXISTS {col}", sql)
        self.assertIn("idx_waiting_list_offer_expiry", sql)
        self.assertIn("chk_waiting_list_offer_fields", sql)

        # 2) held supported in visits, schedules, and both partial unique indexes
        self.assertIn("'held'", sql)
        self.assertIn(
            "WHERE schedule_status IN ('booked', 'held', 'in_progress', 'completed')",
            sql,
        )

        # 3) waiting_status supports offered, promoted, expired, cancelled
        self.assertIn(
            "CHECK (waiting_status IN ('waiting', 'offered', 'promoted', 'expired', 'cancelled'))",
            sql,
        )

        # 4) Real PostgreSQL repository implements transactional offer methods with FOR UPDATE
        for method_name in (
            "hold_waiting_list_offer_tx",
            "accept_waiting_list_offer_tx",
            "release_waiting_list_offer_tx",
        ):
            src = inspect.getsource(getattr(PostgresSchedulingRepository, method_name))
            self.assertIn("with psycopg.connect(self.dsn) as conn:", src)
            self.assertIn("FOR UPDATE", src)
            self.assertIn("conn.commit()", src)

    def test_reschedule_full_slot_offers_alternatives_and_keeps_original(self) -> None:
        # VISIT-005 is Washing Machine / South / TECH-002 SLOT_1.
        # SLOT_2 is full, but TECH-002 SLOT_4 is open as an alternative.
        outcome = self.engine.reschedule_visit(
            "VISIT-005",
            target_date=SERVICE_DATE,
            preferred_slot_code="SLOT_2",
        )
        self.assertFalse(outcome["moved"])
        self.assertEqual(outcome["decision"].action, DecisionAction.REQUEST_CLARIFICATION)
        self.assertEqual(len(outcome["alternatives"]), 1)
        self.assertEqual(outcome["alternatives"][0]["slot_code"], "SLOT_4")
        # Original booking preserved untouched
        orig = self.repo.get_visit("VISIT-005")
        self.assertEqual(orig["slot_code"], "SLOT_1")
        self.assertEqual(orig["technician_id"], "TECH-002")

    def test_reschedule_rollback_preserves_original_booking(self) -> None:
        outcome = self.engine.reschedule_visit(
            "VISIT-005",
            target_date=SERVICE_DATE,
            preferred_slot_code="SLOT_4",
            fail_after_release=True,
        )
        self.assertFalse(outcome["moved"])
        self.assertEqual(outcome["decision"].action, DecisionAction.ESCALATE_TO_HUMAN)
        self.assertIn("rolled back", outcome["decision"].reason.lower())

        # Original visit and schedule remain intact and booked
        orig = self.repo.get_visit("VISIT-005")
        self.assertEqual(orig["slot_code"], "SLOT_1")
        active = [
            s
            for s in self.repo.schedules
            if s["visit_id"] == "VISIT-005" and s["schedule_status"] == "booked"
        ]
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["slot_code"], "SLOT_1")

    def test_urgent_safety_never_enters_ordinary_scheduling(self) -> None:
        safety = SafetyFlags(
            flags=[SafetyFlagType.BURNING_SMELL],
            severity=SafetySeverity.CRITICAL,
        )
        outcome = self.engine.reschedule_visit(
            "VISIT-005",
            target_date=SERVICE_DATE,
            preferred_slot_code="SLOT_4",
            safety_flags=safety,
        )
        self.assertFalse(outcome["moved"])
        self.assertEqual(outcome["decision"].action, DecisionAction.ESCALATE_TO_HUMAN)
        self.assertEqual(outcome["decision"].escalation_reason, EscalationReason.SAFETY_HAZARD)
        self.assertEqual(self.repo.get_visit("VISIT-005")["slot_code"], "SLOT_1")

    def test_explicit_do_not_call_update_blocks_waiting_list_offer(self) -> None:
        self.assertTrue(self.repo.mark_customer_do_not_call("CUST-101"))
        self.assertTrue(self.repo.list_customers()["CUST-101"]["do_not_call"])

        results = self.engine.process_waiting_list(SERVICE_DATE)
        wait_001 = next(r for r in results if r["waiting_id"] == "WAIT-001")
        self.assertEqual(wait_001["status"], "blocked_do_not_call")
        self.assertIsNone(wait_001["offered_slot"])

    def test_supported_faq_returns_in_customer_language(self) -> None:
        en = answer_faq_question("What is the AC inspection charge?", language="en")
        hi = answer_faq_question("What is the AC inspection charge?", language="hi")
        hg = answer_faq_question("What is the AC inspection charge?", language="hinglish")
        self.assertTrue(en.supported and hi.supported and hg.supported)
        self.assertIn("INR 299", en.answer or "")
        self.assertIn("299 रुपये", hi.answer or "")
        self.assertIn("INR 299 hai", hg.answer or "")

    def test_idempotent_decision_log_persistence_mock(self) -> None:
        saved: dict[str, Any] = {"events": {}, "transcripts": {}, "decisions": {}}

        class _EventRepo:
            def save_event(self, ev: dict[str, Any]) -> None:
                self.save_events([ev])

            def save_events(self, evs: list[dict[str, Any]]) -> int:
                n = 0
                for e in evs:
                    k = (e["call_id"], e["sequence_no"])
                    if k not in saved["events"]:
                        saved["events"][k] = e
                        n += 1
                return n

        class _MongoRepo:
            def upsert_transcript(self, doc: dict[str, Any]) -> str:
                saved["transcripts"][doc["call_id"]] = doc
                return doc["call_id"]

            def upsert_decision_log(self, doc: dict[str, Any]) -> str:
                key = f"{doc['call_id']}:{doc['action']}"
                saved["decisions"][key] = doc
                return key

        decision_doc = {
            "call_id": "CALL-DEC-1",
            "visit_id": "VISIT-001",
            "customer_id": "CUST-001",
            "action": "confirm_appointment",
            "reason": "Confirmed VISIT-001",
            "requires_human": False,
            "evaluated_rules": ["rule_confirm"],
        }
        res = persist_workflow_artifacts(
            {"call_events": []},
            call_event_repo=_EventRepo(),
            transcript_repo=_MongoRepo(),
            decision_log_repo=_MongoRepo(),
            decision_doc=decision_doc,
        )
        self.assertEqual(res["decision_id"], "CALL-DEC-1:confirm_appointment")
        self.assertEqual(len(saved["decisions"]), 1)


@unittest.skipUnless(
    _postgres_port_open(),
    "Live PostgreSQL is unavailable on 127.0.0.1:5432; start PostgreSQL to run live DB tests.",
)
class TestPhase3LivePostgres(unittest.TestCase):
    """Placeholder live PostgreSQL double-booking check (runs only when server is up)."""

    def test_postgres_port_reachable(self) -> None:
        self.assertTrue(_postgres_port_open())


if __name__ == "__main__":
    unittest.main()
