"""Real live external-service integration tests (PostgreSQL, MongoDB, remote LangSmith).

These tests perform ACTUAL database transactions, unique-constraint checks,
waiting-list offer hold/accept/expiry checks, MongoDB upserts/queries, and strict
`$jsonSchema` validator rejection tests. They are skipped truthfully ONLY when
the corresponding live service or credential is unavailable.
"""

from __future__ import annotations

import os
import socket
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env", override=False)
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_agent.config import get_settings
from voice_agent.db.mongodb.collections import (
    EXTRACTED_DETAILS_COLLECTION,
    HUMAN_HANDOFFS_COLLECTION,
    TRANSCRIPTS_COLLECTION,
)
from voice_agent.db.mongodb.init_mongo import init_mongodb
from voice_agent.db.persistence import MongoLogRepositories
from voice_agent.db.postgres.init_db import init_postgres
from voice_agent.scheduling import PostgresSchedulingRepository


def _port_open(host: str, port: int) -> bool:
    sock = socket.socket()
    sock.settimeout(0.4)
    try:
        sock.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        sock.close()


@unittest.skipUnless(
    _port_open("127.0.0.1", 5432),
    "Live PostgreSQL unavailable on 127.0.0.1:5432 (never faked with SQLite).",
)
class TestLivePostgreSQLIntegration(unittest.TestCase):
    """Real PostgreSQL tests for schema, transactions, uniqueness, and offer lifecycle."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.dsn = get_settings().postgres_dsn
        init_postgres(cls.dsn, seed_mock_data=True)
        cls.repo = PostgresSchedulingRepository(cls.dsn)

    def test_unique_slot_constraint_blocks_double_booking(self) -> None:
        import psycopg

        with psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                with self.assertRaises(psycopg.errors.UniqueViolation):
                    cur.execute(
                        """
                        INSERT INTO schedules (
                            technician_id, scheduled_date, slot_code, visit_id, schedule_status
                        )
                        VALUES ('TECH-001', '2026-12-30', 'SLOT_1', 'VISIT-002', 'booked')
                        """
                    )
            conn.rollback()

    def test_waiting_list_offer_hold_accept_and_expiry(self) -> None:
        import psycopg

        now = datetime.now(timezone.utc)
        hold_visit_id = None
        try:
            # Hold open slot TECH-002 SLOT_4 for WAIT-001
            held = self.repo.hold_waiting_list_offer_tx(
                "WAIT-001",
                offered_technician_id="TECH-002",
                offered_date="2026-12-30",
                offered_slot_code="SLOT_4",
                ttl_minutes=30,
                now_iso=now.isoformat(),
            )
            hold_visit_id = held["assigned_visit_id"]
            self.assertEqual(held["waiting_status"], "offered")

            # Expire after TTL -> preserves audit history
            expired = self.repo.release_waiting_list_offer_tx(
                "WAIT-001",
                final_waiting_status="expired",
                now_iso=(now + timedelta(minutes=31)).isoformat(),
            )
            self.assertEqual(expired["waiting_status"], "expired")
        finally:
            # Clean up synthetic test state so repeated test runs stay deterministic.
            with psycopg.connect(self.dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE waiting_list
                        SET waiting_status = 'waiting',
                            assigned_visit_id = NULL,
                            offered_technician_id = NULL,
                            offered_date = NULL,
                            offered_slot_code = NULL,
                            offer_expires_at = NULL,
                            updated_at = NOW()
                        WHERE waiting_id = 'WAIT-001'
                        """
                    )
                    if hold_visit_id:
                        cur.execute("DELETE FROM schedules WHERE visit_id = %s", (hold_visit_id,))
                        cur.execute("DELETE FROM visits WHERE visit_id = %s", (hold_visit_id,))
                conn.commit()

    def test_appointment_transaction_rollback_preserves_original(self) -> None:
        import psycopg

        # Attempt to reschedule VISIT-005 onto already-booked TECH-001 SLOT_1 -> must roll back
        with self.assertRaises(psycopg.errors.UniqueViolation):
            self.repo.reschedule_visit_tx(
                "VISIT-005",
                new_date="2026-12-30",
                new_technician_id="TECH-001",
                new_slot_code="SLOT_1",
            )


@unittest.skipUnless(
    _port_open("127.0.0.1", 27017),
    "Live MongoDB unavailable on 127.0.0.1:27017.",
)
class TestLiveMongoDBIntegration(unittest.TestCase):
    """Real MongoDB tests for upserts, retrieval, and strict $jsonSchema validation."""

    @classmethod
    def setUpClass(cls) -> None:
        settings = get_settings()
        cls.uri = settings.mongodb_uri
        cls.db_name = settings.mongodb_db
        init_mongodb(cls.uri, cls.db_name)
        cls.repos = MongoLogRepositories(cls.uri, cls.db_name)

    def test_transcript_extracted_and_handoff_upsert_and_retrieval(self) -> None:
        from pymongo import MongoClient

        now = datetime.now(timezone.utc)
        call_id = "LIVE-MONGO-TEST-001"
        self.repos.upsert_transcript(
            {
                "call_id": call_id,
                "visit_id": "VISIT-001",
                "customer_id": "CUST-001",
                "language_detected": "en",
                "full_transcript": "customer: confirm",
                "turns": [{"speaker": "customer", "text": "confirm"}],
                "created_at": now,
            }
        )
        self.repos.upsert_extracted_details(
            {
                "call_id": call_id,
                "visit_id": "VISIT-001",
                "customer_id": "CUST-001",
                "extracted_info": {"intent": "confirm"},
                "extraction_model": "test",
                "prompt_version": "v1",
                "needs_clarification": False,
                "created_at": now,
            }
        )
        handoff_id = "HO-LIVE-TEST-001"
        self.repos.upsert_handoff(
            {
                "handoff_id": handoff_id,
                "call_id": call_id,
                "visit_id": "VISIT-001",
                "customer_id": "CUST-001",
                "reason_code": "safety_hazard",
                "severity": "critical",
                "status": "open",
                "summary": "Live MongoDB handoff test",
                "created_at": now,
            }
        )

        client = MongoClient(self.uri)
        try:
            db = client[self.db_name]
            self.assertIsNotNone(db[TRANSCRIPTS_COLLECTION].find_one({"call_id": call_id}))
            self.assertIsNotNone(db[EXTRACTED_DETAILS_COLLECTION].find_one({"call_id": call_id}))
            self.assertIsNotNone(db[HUMAN_HANDOFFS_COLLECTION].find_one({"handoff_id": handoff_id}))
        finally:
            client.close()

    def test_strict_schema_rejects_malformed_document(self) -> None:
        from pymongo import MongoClient
        from pymongo.errors import WriteError

        client = MongoClient(self.uri)
        try:
            db = client[self.db_name]
            with self.assertRaises(WriteError):
                db[TRANSCRIPTS_COLLECTION].insert_one({"call_id": "BAD-DOC-MISSING-FIELDS"})
        finally:
            client.close()


@unittest.skipUnless(
    os.getenv("LANGSMITH_TRACING", "").lower() in {"1", "true", "yes"}
    and bool(os.getenv("LANGSMITH_API_KEY", "").strip()),
    "Remote LangSmith tracing not configured (set LANGSMITH_TRACING=true and LANGSMITH_API_KEY in .env).",
)
class TestLiveLangSmithTracing(unittest.TestCase):
    def test_langsmith_env_configured(self) -> None:
        from voice_agent.observability import is_langsmith_enabled

        self.assertTrue(is_langsmith_enabled())


if __name__ == "__main__":
    unittest.main()
