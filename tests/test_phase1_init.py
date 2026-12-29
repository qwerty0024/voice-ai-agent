"""Phase 1 initialization and schema validation tests.

Written with the standard library `unittest` so tests run both via:
    pytest -v
and without pytest installed via:
    python -m unittest discover -s tests -v
"""

from __future__ import annotations

import re
import sqlite3
import sys
import unittest
from datetime import date
from pathlib import Path
from typing import get_args, get_origin, get_type_hints

from pydantic import ValidationError

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from voice_agent.config import ALL_SLOT_CODES, DAILY_SLOT_WINDOWS, SLOTS_PER_TECHNICIAN, get_settings
from voice_agent.data.mock_data import load_appointments, load_technicians, load_waiting_list
from voice_agent.db.mongodb.collections import (
    COLLECTION_INDEXES,
    COLLECTION_VALIDATORS,
    DECISION_LOGS_COLLECTION,
    EXTRACTED_DETAILS_COLLECTION,
    HUMAN_HANDOFFS_COLLECTION,
    TRANSCRIPTS_COLLECTION,
)
from voice_agent.db.mongodb.init_mongo import init_mongodb
from voice_agent.db.postgres.init_db import _upsert_customer, init_postgres, read_schema_sql
from voice_agent.models import (
    AgentDecision,
    ApplianceDetails,
    ApplianceType,
    CustomerIntent,
    CustomerIntentResult,
    DecisionAction,
    EscalationReason,
    ExtractedCustomerInfo,
    IssueSeverity,
    SLOT_BLOCKING_SCHEDULE_STATUSES,
    SLOT_RELEASING_SCHEDULE_STATUSES,
    SafetyFlags,
    SafetyFlagType,
    SafetySeverity,
    ScheduleStatus,
    VISIT_TO_SCHEDULE_STATUS,
    VisitStatus,
    is_slot_blocking_status,
    validate_visit_transition,
)
from voice_agent.policies import can_place_automated_call, resolve_priority_route
from voice_agent.state import WorkflowState, create_initial_state


class TestPhase1Initialization(unittest.TestCase):
    """Verify Phase 1 foundation artifacts without requiring live DBs or LLMs."""

    def test_slot_assumptions_and_settings(self) -> None:
        settings = get_settings()
        self.assertEqual(SLOTS_PER_TECHNICIAN, 4)
        self.assertEqual(settings.slots_per_technician, 4)
        self.assertEqual(len(DAILY_SLOT_WINDOWS), 4)
        self.assertEqual(ALL_SLOT_CODES, ("SLOT_1", "SLOT_2", "SLOT_3", "SLOT_4"))

    def test_mock_dataset_counts_and_constraints(self) -> None:
        technicians = load_technicians()
        appointments = load_appointments()
        waiting_list = load_waiting_list()

        self.assertEqual(len(technicians), 3)
        self.assertEqual(len(appointments), 10)
        self.assertEqual(len(waiting_list), 4)

        tech_map = {t["technician_id"]: t for t in technicians}
        for tech in technicians:
            self.assertEqual(tech["max_daily_slots"], 4)
            self.assertTrue(tech["is_active"])

        seen_slots: set[tuple[str, str, str]] = set()
        seen_visits: set[str] = set()
        seen_phones: set[str] = set()

        for appt in appointments:
            key = (appt["technician_id"], appt["scheduled_date"], appt["slot_code"])
            self.assertNotIn(key, seen_slots, f"Duplicate technician-slot assignment: {key}")
            seen_slots.add(key)

            self.assertNotIn(appt["visit_id"], seen_visits)
            seen_visits.add(appt["visit_id"])

            self.assertNotIn(appt["phone_number"], seen_phones)
            seen_phones.add(appt["phone_number"])

            self.assertIn(appt["slot_code"], ALL_SLOT_CODES)
            tech = tech_map[appt["technician_id"]]
            self.assertIn(appt["appliance_type"], tech["skills"])
            self.assertIn(appt["service_zone"], tech["service_zones"])

        total_capacity = len(technicians) * SLOTS_PER_TECHNICIAN
        self.assertEqual(total_capacity - len(appointments), 2)

        seen_waiting: set[str] = set()
        for wait in waiting_list:
            self.assertNotIn(wait["waiting_id"], seen_waiting)
            seen_waiting.add(wait["waiting_id"])
            self.assertNotIn(wait["phone_number"], seen_phones)
            seen_phones.add(wait["phone_number"])
            if wait["preferred_slot_code"] is not None:
                self.assertIn(wait["preferred_slot_code"], ALL_SLOT_CODES)

    def test_pydantic_models_valid_and_invalid_cases(self) -> None:
        intent = CustomerIntentResult(
            intent=CustomerIntent.RESCHEDULE,
            confidence=0.92,
            menu_option="2",
            rationale="Customer requested evening slot in Hinglish.",
        )
        appliance = ApplianceDetails(
            appliance_type=ApplianceType.AC,
            brand="Daikin",
            issue_description="Indoor unit sparking near plug point",
            severity=IssueSeverity.CRITICAL,
            symptoms=["sparking", "burning smell"],
        )
        safety = SafetyFlags(
            flags=[SafetyFlagType.ELECTRICAL_SPARK, SafetyFlagType.BURNING_SMELL],
            severity=SafetySeverity.CRITICAL,
            evidence_snippets=["plug se spark aa raha hai"],
        )
        self.assertTrue(safety.has_safety_risk)
        self.assertTrue(safety.immediate_action_required)

        extracted = ExtractedCustomerInfo(
            customer_id="CUST-003",
            customer_name="Rohan Kulkarni",
            language_detected="hinglish",
            intent_result=intent,
            appliance_details=appliance,
            preferred_date=date(2026, 12, 30),
            preferred_slot_code="SLOT_4",
            safety_flags=safety,
            raw_summary_en="Customer wants to reschedule and reports sparks from AC plug.",
            extraction_confidence=0.9,
        )
        self.assertEqual(extracted.preferred_slot_code, "SLOT_4")

        decision = AgentDecision(
            action=DecisionAction.ESCALATE_TO_HUMAN,
            reason="Critical electrical safety hazard detected.",
            requires_human=True,
            escalation_reason=EscalationReason.SAFETY_HAZARD,
            target_visit_id="VISIT-003",
            evaluated_rules=["rule_safety_hazard_first"],
        )
        self.assertTrue(decision.requires_human)

        # Invalid confidence must fail
        with self.assertRaises(ValidationError):
            CustomerIntentResult(intent=CustomerIntent.CONFIRM, confidence=1.5)

        # Invalid slot code must fail
        with self.assertRaises(ValidationError):
            ExtractedCustomerInfo(
                intent_result=intent,
                preferred_slot_code="SLOT_9",  # type: ignore[arg-type]
                raw_summary_en="Invalid slot test",
                extraction_confidence=0.8,
            )

    def test_langgraph_shared_state_definition(self) -> None:
        state = create_initial_state(
            call_id="CALL-001",
            visit_id="VISIT-001",
            customer_id="CUST-001",
            current_scheduled_date="2026-12-30",
            current_slot_code="SLOT_1",
            current_technician_id="TECH-001",
        )
        self.assertEqual(state["current_stage"], "initialized")
        self.assertEqual(state["db_write_status"], "pending")
        self.assertEqual(len(state["audit_log"]), 1)
        self.assertEqual(state["errors"], [])

        hints = get_type_hints(WorkflowState, include_extras=True)
        for required_key in (
            "call_id",
            "visit_id",
            "customer_id",
            "menu_option",
            "extracted_info",
            "safety_flags",
            "decision",
            "requires_human_handoff",
            "audit_log",
            "errors",
        ):
            self.assertIn(required_key, hints)

        # Verify append-only reducer metadata exists on audit_log and errors
        self.assertIsNotNone(get_origin(hints["audit_log"]))
        self.assertTrue(len(get_args(hints["audit_log"])) >= 2)
        self.assertIsNotNone(get_origin(hints["errors"]))
        self.assertTrue(len(get_args(hints["errors"])) >= 2)

    def test_postgres_schema_contains_tables_and_unique_slot_guard(self) -> None:
        sql = read_schema_sql()
        for table_name in (
            "customers",
            "technicians",
            "visits",
            "schedules",
            "waiting_list",
            "call_responses",
        ):
            self.assertIn(f"CREATE TABLE IF NOT EXISTS {table_name}", sql)

        self.assertIn("uq_schedules_active_technician_slot", sql)
        self.assertIn("ON schedules (technician_id, scheduled_date, slot_code)", sql)
        self.assertIn("uq_schedules_active_visit", sql)
        self.assertIn("WHERE schedule_status IN ('booked', 'held', 'in_progress', 'completed')", sql)
        self.assertIn("CHECK (max_daily_slots = 4)", sql)
        self.assertTrue(callable(init_postgres))

    def test_call_responses_allows_multiple_events_per_call(self) -> None:
        """Schema + mock in-memory SQLite test (no live PostgreSQL required)."""
        sql = read_schema_sql()
        match = re.search(
            r"CREATE TABLE IF NOT EXISTS call_responses\s*\((.*?)\);",
            sql,
            flags=re.DOTALL,
        )
        self.assertIsNotNone(match)
        call_responses_ddl = match.group(1)  # type: ignore[union-attr]

        # `call_id` must NOT be UNIQUE so retries/invalid keys/no-answer log separately.
        self.assertIsNone(re.search(r"call_id\s+TEXT\s+NOT\s+NULL\s+UNIQUE", call_responses_ddl))
        self.assertIn("sequence_no", call_responses_ddl)
        self.assertIn("idx_call_responses_call_id_recorded_at", sql)
        self.assertIn("ON call_responses (call_id, recorded_at)", sql)
        for event_type in ("invalid_input", "retry", "timeout", "no_answer", "do_not_call", "confirm"):
            self.assertIn(f"'{event_type}'", call_responses_ddl)

        # Mock behavioral check in in-memory SQLite mirroring the call_responses contract
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute(
                """
                CREATE TABLE call_responses (
                    response_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    call_id TEXT NOT NULL,
                    sequence_no INTEGER NOT NULL CHECK (sequence_no >= 1),
                    visit_id TEXT NOT NULL,
                    customer_id TEXT NOT NULL,
                    menu_option TEXT,
                    response_type TEXT NOT NULL,
                    recorded_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX idx_call_responses_call_id_recorded_at ON call_responses (call_id, recorded_at)"
            )
            events = [
                ("CALL-900", 1, "VISIT-001", "CUST-001", "invalid", "invalid_input", "2026-12-30T09:00:01Z"),
                ("CALL-900", 2, "VISIT-001", "CUST-001", None, "retry", "2026-12-30T09:00:05Z"),
                ("CALL-900", 3, "VISIT-001", "CUST-001", "timeout", "no_answer", "2026-12-30T09:00:20Z"),
                ("CALL-900", 4, "VISIT-001", "CUST-001", "1", "confirm", "2026-12-30T09:05:10Z"),
            ]
            conn.executemany(
                """
                INSERT INTO call_responses
                    (call_id, sequence_no, visit_id, customer_id, menu_option, response_type, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                events,
            )
            rows = conn.execute(
                "SELECT sequence_no, response_type FROM call_responses WHERE call_id = ? ORDER BY recorded_at",
                ("CALL-900",),
            ).fetchall()
            self.assertEqual(
                rows,
                [(1, "invalid_input"), (2, "retry"), (3, "no_answer"), (4, "confirm")],
            )
        finally:
            conn.close()

    def test_do_not_call_detection_priority_and_blocking(self) -> None:
        """Pure unit/schema test verifying do-not-call takes top priority."""
        sql = read_schema_sql()
        self.assertIn("do_not_call            BOOLEAN NOT NULL DEFAULT FALSE", sql)
        self.assertIn("idx_customers_do_not_call", sql)
        self.assertEqual(CustomerIntent.DO_NOT_CALL.value, "do_not_call")
        self.assertEqual(DecisionAction.MARK_DO_NOT_CALL.value, "mark_do_not_call")

        # Persistent flag blocks future automated calls
        self.assertFalse(can_place_automated_call(True))
        self.assertTrue(can_place_automated_call(False))

        # State exposes explicit do-not-call fields defaulting to False
        state = create_initial_state(
            call_id="CALL-DNC-1",
            visit_id="VISIT-001",
            customer_id="CUST-001",
            current_scheduled_date="2026-12-30",
            current_slot_code="SLOT_1",
        )
        self.assertFalse(state["do_not_call_requested"])
        self.assertFalse(state["customer_do_not_call"])
        self.assertEqual(resolve_priority_route(state), "standard_workflow")

        # Even if a critical safety flag exists, persistent do_not_call blocks outbound call
        state["safety_flags"] = SafetyFlags(
            flags=[SafetyFlagType.ELECTRICAL_SPARK],
            severity=SafetySeverity.CRITICAL,
        )
        self.assertEqual(resolve_priority_route(state), "safety_escalation")

        state["do_not_call_requested"] = True
        self.assertEqual(resolve_priority_route(state), "do_not_call_opt_out")

        # Also triggers via extracted intent alone
        state["do_not_call_requested"] = False
        state["extracted_info"] = ExtractedCustomerInfo(
            intent_result=CustomerIntentResult(intent=CustomerIntent.DO_NOT_CALL, confidence=0.98),
            raw_summary_en="Customer asked not to be called again.",
            extraction_confidence=0.98,
        )
        self.assertEqual(resolve_priority_route(state), "do_not_call_opt_out")

        # Persistent DB flag takes absolute priority
        state["customer_do_not_call"] = True
        self.assertEqual(resolve_priority_route(state), "do_not_call_blocked")

    def test_appointment_status_consistency_and_completed_slot_protection(self) -> None:
        """Pure enum + mock in-memory SQLite partial-index test (no live PostgreSQL)."""
        self.assertEqual(
            {s.value for s in VisitStatus},
            {"scheduled", "confirmed", "held", "cancelled", "completed"},
        )
        self.assertEqual(VISIT_TO_SCHEDULE_STATUS[VisitStatus.SCHEDULED], ScheduleStatus.BOOKED)
        self.assertEqual(VISIT_TO_SCHEDULE_STATUS[VisitStatus.CONFIRMED], ScheduleStatus.BOOKED)
        self.assertEqual(VISIT_TO_SCHEDULE_STATUS[VisitStatus.HELD], ScheduleStatus.HELD)
        self.assertEqual(VISIT_TO_SCHEDULE_STATUS[VisitStatus.CANCELLED], ScheduleStatus.RELEASED)
        self.assertEqual(VISIT_TO_SCHEDULE_STATUS[VisitStatus.COMPLETED], ScheduleStatus.COMPLETED)

        # Transition checks
        self.assertTrue(validate_visit_transition(VisitStatus.SCHEDULED, VisitStatus.CONFIRMED))
        self.assertTrue(validate_visit_transition(VisitStatus.SCHEDULED, VisitStatus.HELD))
        self.assertTrue(validate_visit_transition(VisitStatus.HELD, VisitStatus.SCHEDULED))
        self.assertTrue(validate_visit_transition(VisitStatus.CONFIRMED, VisitStatus.COMPLETED))
        self.assertFalse(validate_visit_transition(VisitStatus.COMPLETED, VisitStatus.CANCELLED))
        self.assertFalse(validate_visit_transition(VisitStatus.COMPLETED, VisitStatus.SCHEDULED))
        self.assertFalse(validate_visit_transition(VisitStatus.CANCELLED, VisitStatus.CONFIRMED))

        # Slot-blocking vs slot-releasing status sets are disjoint
        self.assertTrue(SLOT_BLOCKING_SCHEDULE_STATUSES.isdisjoint(SLOT_RELEASING_SCHEDULE_STATUSES))
        self.assertTrue(is_slot_blocking_status(ScheduleStatus.COMPLETED))
        self.assertFalse(is_slot_blocking_status(ScheduleStatus.RELEASED))

        # Mock behavioral check in in-memory SQLite mirroring the partial unique index
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute(
                """
                CREATE TABLE schedules (
                    schedule_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    technician_id TEXT NOT NULL,
                    scheduled_date TEXT NOT NULL,
                    slot_code TEXT NOT NULL,
                    visit_id TEXT NOT NULL,
                    schedule_status TEXT NOT NULL,
                    released_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX uq_schedules_active_technician_slot
                ON schedules (technician_id, scheduled_date, slot_code)
                WHERE schedule_status IN ('booked', 'held', 'in_progress', 'completed')
                """
            )
            # 1) Release a cancelled slot: history stays, new booking succeeds.
            conn.execute(
                "INSERT INTO schedules (technician_id, scheduled_date, slot_code, visit_id, schedule_status, released_at) "
                "VALUES ('TECH-001', '2026-12-30', 'SLOT_1', 'VISIT-OLD', 'released', '2026-12-30T08:00:00Z')"
            )
            conn.execute(
                "INSERT INTO schedules (technician_id, scheduled_date, slot_code, visit_id, schedule_status) "
                "VALUES ('TECH-001', '2026-12-30', 'SLOT_1', 'VISIT-NEW', 'booked')"
            )
            # History count for SLOT_1 is 2 (released + booked)
            count = conn.execute(
                "SELECT COUNT(*) FROM schedules WHERE technician_id='TECH-001' AND slot_code='SLOT_1'"
            ).fetchone()[0]
            self.assertEqual(count, 2)

            # 2) Completed appointment permanently blocks reassignment of that historical slot.
            conn.execute(
                "INSERT INTO schedules (technician_id, scheduled_date, slot_code, visit_id, schedule_status) "
                "VALUES ('TECH-002', '2026-12-30', 'SLOT_2', 'VISIT-DONE', 'completed')"
            )
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO schedules (technician_id, scheduled_date, slot_code, visit_id, schedule_status) "
                    "VALUES ('TECH-002', '2026-12-30', 'SLOT_2', 'VISIT-STEAL', 'booked')"
                )
        finally:
            conn.close()

    def test_mongodb_collections_and_validators(self) -> None:
        expected_collections = {
            TRANSCRIPTS_COLLECTION,
            EXTRACTED_DETAILS_COLLECTION,
            DECISION_LOGS_COLLECTION,
            HUMAN_HANDOFFS_COLLECTION,
        }
        self.assertEqual(set(COLLECTION_VALIDATORS.keys()), expected_collections)
        self.assertEqual(set(COLLECTION_INDEXES.keys()), expected_collections)

        for name in expected_collections:
            validator = COLLECTION_VALIDATORS[name]
            self.assertIn("$jsonSchema", validator)
            self.assertEqual(validator["$jsonSchema"]["bsonType"], "object")
            self.assertGreaterEqual(len(COLLECTION_INDEXES[name]), 1)

        self.assertTrue(callable(init_mongodb))

    def test_upsert_customer_never_resets_do_not_call_true(self) -> None:
        """Regression test: reseeding must never clear an existing do_not_call = TRUE."""
        recorded_sql: list[tuple[str, tuple]] = []

        class FakeCursor:
            def execute(self, sql_text: str, params: tuple) -> None:
                recorded_sql.append((sql_text, params))

        fake_cur = FakeCursor()
        mock_row = {
            "customer_id": "CUST-001",
            "customer_name": "Aarav Mehta",
            "phone_number": "+91-90000-20001",
            "preferred_language": "en",
            "service_zone": "North",
            "address_line": "12 Green Park Lane",
            "do_not_call": False,
        }
        _upsert_customer(fake_cur, mock_row)
        self.assertEqual(len(recorded_sql), 1)
        sql_text = recorded_sql[0][0]
        self.assertIn("do_not_call = customers.do_not_call OR EXCLUDED.do_not_call", sql_text)
        self.assertNotIn("do_not_call = EXCLUDED.do_not_call", sql_text)

        # Also prove behaviorally with an in-memory SQLite mirror
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute(
                """
                CREATE TABLE customers (
                    customer_id TEXT PRIMARY KEY,
                    full_name TEXT NOT NULL,
                    do_not_call INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                "INSERT INTO customers (customer_id, full_name, do_not_call) VALUES ('CUST-001', 'Aarav Mehta', 1)"
            )
            # Re-seed with do_not_call=0 using the same OR preservation expression
            conn.execute(
                """
                INSERT INTO customers (customer_id, full_name, do_not_call)
                VALUES ('CUST-001', 'Aarav Mehta Updated', 0)
                ON CONFLICT (customer_id) DO UPDATE SET
                    full_name = excluded.full_name,
                    do_not_call = customers.do_not_call OR excluded.do_not_call
                """
            )
            flag = conn.execute(
                "SELECT do_not_call FROM customers WHERE customer_id = 'CUST-001'"
            ).fetchone()[0]
            self.assertEqual(flag, 1)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
