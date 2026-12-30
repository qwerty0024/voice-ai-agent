"""Production-style live integration tests for PostgreSQL 16 and MongoDB 7.

Tests are cleanly skipped ONLY when live PostgreSQL or MongoDB cannot be reached.
All synthetic mutations are restored/cleaned up in `finally:` blocks so repeated
runs leave the seeded mock database intact.
"""

from __future__ import annotations

import concurrent.futures
import sys
import unittest
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_agent.config import get_settings
from voice_agent.db.persistence import MongoLogRepositories
from voice_agent.scheduling import PostgresSchedulingRepository
from voice_agent.ui import VoiceAgentUIBackend


def _live_services_available() -> tuple[bool, str]:
    settings = get_settings()
    try:
        pg = PostgresSchedulingRepository(settings.postgres_dsn)
        if not pg.ping():
            return False, "PostgreSQL ping returned false"
        mg = MongoLogRepositories(settings.mongodb_uri, settings.mongodb_db)
        if not mg.ping():
            return False, "MongoDB ping returned false"
        return True, ""
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


_LIVE_OK, _LIVE_REASON = _live_services_available()


class TestLiveDatabaseDisconnectionFallback(unittest.TestCase):
    """Always runs: verifies unreachable DBs report honest fallback, never fake live mode."""

    def test_db_disconnection_reports_honest_in_memory_fallback(self) -> None:
        backend = VoiceAgentUIBackend(
            postgres_dsn="postgresql://postgres:bad@127.0.0.1:59999/nonexistent",
            mongodb_uri="mongodb://127.0.0.1:59998",
            mongodb_db="nonexistent_db",
        )
        status = backend.get_integration_status()
        self.assertEqual(status["data_mode"], "in_memory_fallback")
        self.assertEqual(status["repository_selected"], "InMemorySchedulingRepository")

        services = {s["name"]: s for s in status["services"]}
        pg = services["PostgreSQL (Source of Truth)"]
        mg = services["MongoDB (Logs & Handoffs)"]
        sched = services["Scheduling Engine"]

        self.assertFalse(pg["connection_ok"])
        self.assertFalse(pg["live_persistence_operational"])
        self.assertTrue(pg["fallback_active"])
        self.assertIsNotNone(pg["error"])

        self.assertFalse(mg["connection_ok"])
        self.assertFalse(mg["live_persistence_operational"])
        self.assertTrue(mg["fallback_active"])
        self.assertIsNotNone(mg["error"])

        self.assertEqual(sched["mode"], "in_memory_mock_repository")
        self.assertTrue(sched["fallback_active"])


@unittest.skipUnless(_LIVE_OK, f"Live PostgreSQL/MongoDB unavailable: {_LIVE_REASON}")
class TestLivePostgreSQLAndMongoDBIntegration(unittest.TestCase):
    """End-to-end live DB tests verifying real persistence and restart recovery."""

    def setUp(self) -> None:
        self.settings = get_settings()
        self.pg = PostgresSchedulingRepository(self.settings.postgres_dsn)
        self.mg = MongoLogRepositories(self.settings.mongodb_uri, self.settings.mongodb_db)

    def test_1_scheduling_data_loaded_from_live_postgresql(self) -> None:
        import psycopg

        backend = VoiceAgentUIBackend()
        status = backend.get_integration_status()
        self.assertEqual(status["data_mode"], "live_postgres_mongo")
        self.assertEqual(status["repository_selected"], "PostgresSchedulingRepository")

        services = {s["name"]: s for s in status["services"]}
        self.assertEqual(services["Scheduling Engine"]["mode"], "postgres_repository")
        self.assertTrue(services["PostgreSQL (Source of Truth)"]["connection_ok"])
        self.assertTrue(services["PostgreSQL (Source of Truth)"]["live_persistence_operational"])
        self.assertFalse(services["PostgreSQL (Source of Truth)"]["fallback_active"])
        self.assertTrue(services["MongoDB (Logs & Handoffs)"]["connection_ok"])

        with psycopg.connect(self.settings.postgres_dsn) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM technicians WHERE is_active = TRUE")
                active_techs = cur.fetchone()[0]
                cur.execute(
                    "SELECT COUNT(*) FROM schedules WHERE scheduled_date = DATE '2026-12-30' AND schedule_status = 'booked'"
                )
                pg_booked = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM waiting_list WHERE preferred_date = DATE '2026-12-30'")
                pg_waiting = cur.fetchone()[0]

        overview = backend.get_overview("2026-12-30")
        self.assertEqual(overview["counts"]["total_capacity"], active_techs * 4)
        self.assertEqual(overview["counts"]["booked_slots"], pg_booked)
        self.assertEqual(overview["counts"]["waiting_total"], pg_waiting)

    def test_2_confirm_visit_persists_across_application_restart(self) -> None:
        import psycopg

        test_date = date(2026, 12, 31)
        vid = f"VISIT-CONF-{uuid.uuid4().hex[:6].upper()}"
        with psycopg.connect(self.settings.postgres_dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO visits (
                        visit_id, customer_id, technician_id, appliance_type,
                        issue_summary, scheduled_date, slot_code, visit_status
                    )
                    VALUES (%s, 'CUST-001', 'TECH-001', 'AC', 'Synthetic confirm restart test', %s, 'SLOT_4', 'scheduled')
                    """,
                    (vid, test_date),
                )
                cur.execute(
                    """
                    INSERT INTO schedules (technician_id, scheduled_date, slot_code, visit_id, schedule_status)
                    VALUES ('TECH-001', %s, 'SLOT_4', %s, 'booked')
                    """,
                    (test_date, vid),
                )
            conn.commit()
        try:
            backend1 = VoiceAgentUIBackend()
            res = backend1.perform_visit_action(visit_id=vid, action="confirm")
            self.assertEqual(res["decision"]["action"], "confirm_appointment")

            # Simulate full application restart with a fresh backend instance
            backend2 = VoiceAgentUIBackend()
            reloaded = backend2.repo.get_visit(vid)
            assert reloaded is not None
            self.assertEqual(reloaded["visit_status"], "confirmed")
        finally:
            with psycopg.connect(self.settings.postgres_dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM schedules WHERE visit_id = %s", (vid,))
                    cur.execute("DELETE FROM visits WHERE visit_id = %s", (vid,))
                conn.commit()

    def test_3_cancel_visit_persists_and_preserves_audit_history(self) -> None:
        import psycopg

        test_date = date(2026, 12, 31)
        vid = f"VISIT-CANC-{uuid.uuid4().hex[:6].upper()}"
        with psycopg.connect(self.settings.postgres_dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO visits (
                        visit_id, customer_id, technician_id, appliance_type,
                        issue_summary, scheduled_date, slot_code, visit_status
                    )
                    VALUES (%s, 'CUST-001', 'TECH-001', 'AC', 'Synthetic cancel audit test', %s, 'SLOT_3', 'scheduled')
                    """,
                    (vid, test_date),
                )
                cur.execute(
                    """
                    INSERT INTO schedules (technician_id, scheduled_date, slot_code, visit_id, schedule_status)
                    VALUES ('TECH-001', %s, 'SLOT_3', %s, 'booked')
                    """,
                    (test_date, vid),
                )
            conn.commit()
        try:
            backend1 = VoiceAgentUIBackend()
            res = backend1.perform_visit_action(visit_id=vid, action="cancel")
            self.assertEqual(res["decision"]["action"], "cancel_and_release_slot")

            backend2 = VoiceAgentUIBackend()
            reloaded = backend2.repo.get_visit(vid)
            assert reloaded is not None
            self.assertEqual(reloaded["visit_status"], "cancelled")

            audit_rows = [
                s for s in backend2.repo.list_schedules_for_date(str(test_date))
                if s["visit_id"] == vid
            ]
            self.assertGreaterEqual(len(audit_rows), 1)
            self.assertTrue(any(r["schedule_status"] == "released" and r["released_at"] for r in audit_rows))
        finally:
            with psycopg.connect(self.settings.postgres_dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM schedules WHERE visit_id = %s", (vid,))
                    cur.execute("DELETE FROM visits WHERE visit_id = %s", (vid,))
                conn.commit()

    def test_4_concurrent_bookings_cannot_double_book(self) -> None:
        import psycopg

        v1 = f"VISIT-CONC-A-{uuid.uuid4().hex[:5].upper()}"
        v2 = f"VISIT-CONC-B-{uuid.uuid4().hex[:5].upper()}"
        with psycopg.connect(self.settings.postgres_dsn) as conn:
            with conn.cursor() as cur:
                for vid in (v1, v2):
                    cur.execute(
                        """
                        INSERT INTO visits (
                            visit_id, customer_id, technician_id, appliance_type,
                            issue_summary, scheduled_date, slot_code, visit_status
                        )
                        VALUES (%s, 'CUST-001', 'TECH-002', 'AC', 'Concurrency test', %s, 'SLOT_4', 'scheduled')
                        """,
                        (vid, date(2026, 12, 30)),
                    )
            conn.commit()

        def _try_book(visit_id: str) -> str:
            try:
                with psycopg.connect(self.settings.postgres_dsn) as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            INSERT INTO schedules (technician_id, scheduled_date, slot_code, visit_id, schedule_status)
                            VALUES ('TECH-002', %s, 'SLOT_4', %s, 'booked')
                            """,
                            (date(2026, 12, 30), visit_id),
                        )
                    conn.commit()
                return "ok"
            except Exception as exc:
                return type(exc).__name__

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(_try_book, [v1, v2]))
            self.assertEqual(outcomes.count("ok"), 1)
            self.assertEqual(outcomes.count("UniqueViolation"), 1)
        finally:
            with psycopg.connect(self.settings.postgres_dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM schedules WHERE visit_id IN (%s, %s)", (v1, v2))
                    cur.execute("DELETE FROM visits WHERE visit_id IN (%s, %s)", (v1, v2))
                conn.commit()

    def test_5_waiting_list_offer_hold_and_atomic_accept(self) -> None:
        import psycopg

        orig = self.pg.get_waiting_entry("WAIT-001")
        assert orig is not None
        hold_visit_id = None
        try:
            held = self.pg.hold_waiting_list_offer_tx(
                "WAIT-001",
                offered_technician_id="TECH-003",
                offered_date="2026-12-30",
                offered_slot_code="SLOT_4",
                ttl_minutes=30,
            )
            hold_visit_id = held["assigned_visit_id"]
            self.assertEqual(held["waiting_status"], "offered")

            accepted = self.pg.accept_waiting_list_offer_tx("WAIT-001")
            self.assertEqual(accepted["visit_status"], "confirmed")

            # Verify after restart
            reloaded_entry = self.pg.get_waiting_entry("WAIT-001")
            assert reloaded_entry is not None
            self.assertEqual(reloaded_entry["waiting_status"], "promoted")
        finally:
            with psycopg.connect(self.settings.postgres_dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE waiting_list
                        SET waiting_status = %s,
                            assigned_visit_id = NULL,
                            offered_technician_id = NULL,
                            offered_date = NULL,
                            offered_slot_code = NULL,
                            offer_expires_at = NULL
                        WHERE waiting_id = 'WAIT-001'
                        """,
                        (orig["waiting_status"],),
                    )
                    if hold_visit_id:
                        cur.execute("DELETE FROM schedules WHERE visit_id = %s", (hold_visit_id,))
                        cur.execute("DELETE FROM visits WHERE visit_id = %s", (hold_visit_id,))
                conn.commit()

    def test_6_mongodb_transcript_and_handoff_persist_across_restart(self) -> None:
        from pymongo import MongoClient

        call_id = f"CALL-RESTART-{uuid.uuid4().hex[:6].upper()}"
        handoff_id = f"HO-RESTART-{uuid.uuid4().hex[:6].upper()}"
        now = datetime.now(timezone.utc)
        try:
            self.mg.upsert_transcript(
                {
                    "call_id": call_id,
                    "visit_id": "VISIT-001",
                    "customer_id": "CUST-001",
                    "language_detected": "en",
                    "full_transcript": "customer: burning smell from AC",
                    "turns": [{"speaker": "customer", "text": "burning smell from AC"}],
                    "created_at": now,
                }
            )
            self.mg.upsert_handoff(
                {
                    "handoff_id": handoff_id,
                    "call_id": call_id,
                    "visit_id": "VISIT-001",
                    "customer_id": "CUST-001",
                    "reason_code": "safety_hazard",
                    "severity": "critical",
                    "summary": "Customer reported burning smell from AC.",
                    "status": "open",
                    "created_at": now,
                    "resolved_at": None,
                }
            )

            # Simulate full app restart
            restarted_backend = VoiceAgentUIBackend()
            self.assertIn(call_id, restarted_backend.mongo_repo.transcripts)
            self.assertIn(handoff_id, restarted_backend.mongo_repo.handoffs)
            self.assertEqual(
                restarted_backend.mongo_repo.handoffs[handoff_id]["reason_code"],
                "safety_hazard",
            )
        finally:
            client = MongoClient(self.settings.mongodb_uri)
            try:
                db = client[self.settings.mongodb_db]
                db["transcripts"].delete_one({"call_id": call_id})
                db["human_handoffs"].delete_one({"handoff_id": handoff_id})
            finally:
                client.close()

    def test_7_live_postgresql_reschedule_success_and_rollback(self) -> None:
        """Verify live reschedule succeeds, `fail_after_release` rolls back, and conflict fails safely."""
        import psycopg

        from voice_agent.scheduling import SchedulingEngine

        # Use a dedicated synthetic visit on a future test date so seeded rows stay untouched.
        test_date = date(2026, 12, 31)
        vid = f"VISIT-RESCH-{uuid.uuid4().hex[:6].upper()}"
        conflict_vid = f"VISIT-CONF-{uuid.uuid4().hex[:6].upper()}"

        with psycopg.connect(self.settings.postgres_dsn) as conn:
            with conn.cursor() as cur:
                # CUST-001 (North, AC) -> TECH-001 covers North + AC
                cur.execute(
                    """
                    INSERT INTO visits (
                        visit_id, customer_id, technician_id, appliance_type,
                        issue_summary, scheduled_date, slot_code, visit_status
                    )
                    VALUES (%s, 'CUST-001', 'TECH-001', 'AC', 'Live reschedule test', %s, 'SLOT_1', 'scheduled')
                    """,
                    (vid, test_date),
                )
                cur.execute(
                    """
                    INSERT INTO schedules (technician_id, scheduled_date, slot_code, visit_id, schedule_status)
                    VALUES ('TECH-001', %s, 'SLOT_1', %s, 'booked')
                    """,
                    (test_date, vid),
                )
                # Occupy SLOT_3 for destination conflict test
                cur.execute(
                    """
                    INSERT INTO visits (
                        visit_id, customer_id, technician_id, appliance_type,
                        issue_summary, scheduled_date, slot_code, visit_status
                    )
                    VALUES (%s, 'CUST-001', 'TECH-001', 'AC', 'Occupied conflict slot', %s, 'SLOT_3', 'scheduled')
                    """,
                    (conflict_vid, test_date),
                )
                cur.execute(
                    """
                    INSERT INTO schedules (technician_id, scheduled_date, slot_code, visit_id, schedule_status)
                    VALUES ('TECH-001', %s, 'SLOT_3', %s, 'booked')
                    """,
                    (test_date, conflict_vid),
                )
            conn.commit()

        engine = SchedulingEngine(self.pg)
        try:
            # 1) Controlled fail_after_release MUST roll back and preserve original SLOT_1
            failed = engine.reschedule_visit(
                vid,
                target_date=str(test_date),
                preferred_slot_code="SLOT_2",
                fail_after_release=True,
            )
            self.assertFalse(failed["moved"])
            self.assertEqual(failed["decision"].action.value, "escalate_to_human")
            self.assertIn("Simulated transactional failure", failed["decision"].reason)

            after_fail = self.pg.get_visit(vid)
            assert after_fail is not None
            self.assertEqual(after_fail["slot_code"], "SLOT_1")
            self.assertEqual(after_fail["technician_id"], "TECH-001")
            active_rows = [
                s for s in self.pg.list_schedules_for_date(str(test_date))
                if s["visit_id"] == vid and s["schedule_status"] == "booked"
            ]
            self.assertEqual(len(active_rows), 1)
            self.assertEqual(active_rows[0]["slot_code"], "SLOT_1")

            # 2) Destination slot conflict at repository level rolls back & preserves SLOT_1
            with self.assertRaises(Exception) as ctx:
                self.pg.reschedule_visit_tx(
                    vid,
                    new_date=str(test_date),
                    new_technician_id="TECH-001",
                    new_slot_code="SLOT_3",
                )
            self.assertEqual(type(ctx.exception).__name__, "UniqueViolation")
            after_conflict = self.pg.get_visit(vid)
            assert after_conflict is not None
            self.assertEqual(after_conflict["slot_code"], "SLOT_1")

            # 3) Successful live PostgreSQL reschedule SLOT_1 -> SLOT_2
            ok = engine.reschedule_visit(
                vid,
                target_date=str(test_date),
                preferred_slot_code="SLOT_2",
            )
            self.assertTrue(ok["moved"])
            self.assertEqual(ok["decision"].action.value, "reschedule_appointment")
            self.assertEqual(ok["decision"].assigned_slot_code, "SLOT_2")

            after_ok = self.pg.get_visit(vid)
            assert after_ok is not None
            self.assertEqual(after_ok["slot_code"], "SLOT_2")
            self.assertEqual(after_ok["technician_id"], "TECH-001")
            scheds = [s for s in self.pg.list_schedules_for_date(str(test_date)) if s["visit_id"] == vid]
            self.assertTrue(any(s["slot_code"] == "SLOT_1" and s["schedule_status"] == "released" and s["released_at"] for s in scheds))
            self.assertTrue(any(s["slot_code"] == "SLOT_2" and s["schedule_status"] == "booked" for s in scheds))
        finally:
            with psycopg.connect(self.settings.postgres_dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM schedules WHERE visit_id IN (%s, %s)", (vid, conflict_vid))
                    cur.execute("DELETE FROM visits WHERE visit_id IN (%s, %s)", (vid, conflict_vid))
                conn.commit()


if __name__ == "__main__":
    unittest.main()
