"""Initialize the PostgreSQL schema and seed Phase 1 mock data idempotently.

Run when PostgreSQL is reachable:
    python -m voice_agent.db.postgres.init_db
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from voice_agent.config import get_settings
from voice_agent.data.mock_data import load_appointments, load_technicians, load_waiting_list

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def read_schema_sql() -> str:
    """Return the raw PostgreSQL DDL schema."""
    return SCHEMA_PATH.read_text(encoding="utf-8")


def _upsert_customer(cur: Any, row: dict[str, Any]) -> None:
    """Insert a customer row while never resetting an existing `do_not_call = TRUE` flag."""
    cur.execute(
        """
        INSERT INTO customers (
            customer_id, full_name, phone_number, preferred_language, service_zone,
            address_line, do_not_call
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (customer_id) DO UPDATE SET
            full_name = EXCLUDED.full_name,
            phone_number = EXCLUDED.phone_number,
            preferred_language = EXCLUDED.preferred_language,
            service_zone = EXCLUDED.service_zone,
            address_line = EXCLUDED.address_line,
            do_not_call = customers.do_not_call OR EXCLUDED.do_not_call
        """,
        (
            row["customer_id"],
            row["customer_name"],
            row["phone_number"],
            row["preferred_language"],
            row["service_zone"],
            row["address_line"],
            row.get("do_not_call", False),
        ),
    )


def init_postgres(dsn: str | None = None, *, seed_mock_data: bool = True) -> None:
    """Apply `schema.sql` and optionally seed mock technicians, customers, visits, schedules, and waitlist."""
    import psycopg  # Imported lazily so Phase 1 validation works without a live driver installed

    target_dsn = dsn or get_settings().postgres_dsn
    schema_sql = read_schema_sql()

    with psycopg.connect(target_dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(schema_sql)

            if seed_mock_data:
                for tech in load_technicians():
                    cur.execute(
                        """
                        INSERT INTO technicians (
                            technician_id, full_name, phone_number, skills, service_zones,
                            max_daily_slots, is_active
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (technician_id) DO NOTHING
                        """,
                        (
                            tech["technician_id"],
                            tech["full_name"],
                            tech["phone_number"],
                            tech["skills"],
                            tech["service_zones"],
                            tech["max_daily_slots"],
                            tech["is_active"],
                        ),
                    )

                for appt in load_appointments():
                    _upsert_customer(cur, appt)
                    cur.execute(
                        """
                        INSERT INTO visits (
                            visit_id, customer_id, technician_id, appliance_type, issue_summary,
                            scheduled_date, slot_code, visit_status, notes
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (visit_id) DO NOTHING
                        """,
                        (
                            appt["visit_id"],
                            appt["customer_id"],
                            appt["technician_id"],
                            appt["appliance_type"],
                            appt["issue_summary"],
                            appt["scheduled_date"],
                            appt["slot_code"],
                            appt["visit_status"],
                            appt.get("notes"),
                        ),
                    )
                    cur.execute(
                        """
                        INSERT INTO schedules (
                            technician_id, scheduled_date, slot_code, visit_id, schedule_status
                        )
                        VALUES (%s, %s, %s, %s, 'booked')
                        ON CONFLICT DO NOTHING
                        """,
                        (
                            appt["technician_id"],
                            appt["scheduled_date"],
                            appt["slot_code"],
                            appt["visit_id"],
                        ),
                    )

                for wait in load_waiting_list():
                    _upsert_customer(cur, wait)
                    cur.execute(
                        """
                        INSERT INTO waiting_list (
                            waiting_id, customer_id, appliance_type, issue_summary,
                            preferred_date, preferred_slot_code, priority, waiting_status
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (waiting_id) DO NOTHING
                        """,
                        (
                            wait["waiting_id"],
                            wait["customer_id"],
                            wait["appliance_type"],
                            wait["issue_summary"],
                            wait["preferred_date"],
                            wait["preferred_slot_code"],
                            wait["priority"],
                            wait["waiting_status"],
                        ),
                    )
        conn.commit()


if __name__ == "__main__":
    init_postgres()
    print("PostgreSQL schema initialized and mock data seeded.")
