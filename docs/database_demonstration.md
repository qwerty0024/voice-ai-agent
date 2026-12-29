# Database Demonstration Guide (PostgreSQL + MongoDB)

> **Honest Local Environment Status:** Live PostgreSQL and MongoDB demonstrations could **not** be executed on this machine because none of the required tools/services are installed:
> - `docker`: NOT FOUND
> - `psql` / `pg_isready`: NOT FOUND
> - `mongod` / `mongosh`: NOT FOUND
>
> All live DB tests in `tests/test_phase3_scheduling.py` and `tests/test_phase4_live_services.py` are cleanly **skipped** (never falsely marked as passed). All schemas, `$jsonSchema` validators, and query contracts are verified offline in unit tests.

---

## 1. Reproducible Local Startup (`docker-compose.yml`)

Once Docker Desktop is installed locally, start both databases bound strictly to `127.0.0.1`:

```powershell
# Start local PostgreSQL 16 + MongoDB 7 (localhost-only ports)
docker compose up -d

# Initialize PostgreSQL schema & seed mock data
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m voice_agent.db.postgres.init_db

# Initialize MongoDB collections with strict $jsonSchema validators
.\.venv\Scripts\python.exe -m voice_agent.db.mongodb.init_mongo

# Run live PostgreSQL & MongoDB integration tests
.\.venv\Scripts\python.exe -m pytest tests/test_phase4_live_services.py -v
```

---

## 2. PostgreSQL Schema & Required Demonstrations

Schema file: [`src/voice_agent/db/postgres/schema.sql`](../src/voice_agent/db/postgres/schema.sql)

Tables implemented:
1. `customers` (with `do_not_call` flag and partial index)
2. `technicians` (`skills[]`, `service_zones[]`, `max_daily_slots = 4`)
3. `visits` (service appointments & status checks)
4. `schedules` (authoritative slot ledger with double-booking prevention)
5. `waiting_list` (priority queue with temporary hold/offer expiry fields)
6. `call_responses` (multi-event log per `call_id`)

### Query A — List Tomorrow's Schedule by Technician

```sql
SELECT
    t.technician_id,
    t.full_name AS technician_name,
    s.scheduled_date,
    s.slot_code,
    s.schedule_status,
    v.visit_id,
    c.full_name AS customer_name,
    v.appliance_type,
    v.visit_status
FROM schedules s
JOIN technicians t ON t.technician_id = s.technician_id
JOIN visits v      ON v.visit_id = s.visit_id
JOIN customers c   ON c.customer_id = v.customer_id
WHERE s.scheduled_date = DATE '2026-12-30'
  AND s.schedule_status IN ('booked', 'held', 'in_progress', 'completed')
ORDER BY t.technician_id, s.slot_code;
```

### Query B — Verify Same Technician Slot Cannot Be Booked Twice

Enforced by the partial unique index in `schema.sql`:

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uq_schedules_active_technician_slot
    ON schedules (technician_id, scheduled_date, slot_code)
    WHERE schedule_status IN ('booked', 'held', 'in_progress', 'completed');
```

Reproducible negative test (raises PostgreSQL `unique_violation` / SQLSTATE `23505`):

```sql
-- Attempting to book TECH-001 on 2026-12-30 SLOT_1 a second time:
INSERT INTO schedules (technician_id, scheduled_date, slot_code, visit_id, schedule_status)
VALUES ('TECH-001', DATE '2026-12-30', 'SLOT_1', 'VISIT-002', 'booked');
-- Expected error: ERROR: duplicate key value violates unique constraint "uq_schedules_active_technician_slot"
```

---

## 3. MongoDB Collections, Validation & Required Demonstrations

Schema definitions: [`src/voice_agent/db/mongodb/collections.py`](../src/voice_agent/db/mongodb/collections.py)

Collections implemented with `validationLevel: "strict"`:
- `transcripts`
- `extracted_details`
- `decision_logs`
- `human_handoffs`

### Representative Mock Transcript Document

```javascript
db.transcripts.insertOne({
  call_id: "CALL-DEMO-001",
  visit_id: "VISIT-001",
  customer_id: "CUST-001",
  language_detected: "hi",
  turns: [
    { speaker: "agent", text: "Namaste, kya kal subah ki AC service confirmed hai?", timestamp: new Date() },
    { speaker: "customer", text: "AC से जलने की बदबू आ रही है", timestamp: new Date() }
  ],
  created_at: new Date()
});
```

### Query C — Retrieve Cases Sent to Human Review

```javascript
db.human_handoffs.find(
  { status: { $in: ["open", "in_review"] } },
  { _id: 0, handoff_id: 1, call_id: 1, visit_id: 1, reason_code: 1, severity: 1, status: 1, created_at: 1 }
).sort({ severity: 1, created_at: -1 });
```

### Verify Schema Validation Rejects Malformed Documents

```javascript
// Missing required fields or invalid enum value raises WriteError (code 121: Document failed validation):
db.human_handoffs.insertOne({ handoff_id: "BAD-001", severity: "unknown_level" });
// Expected error: MongoServerError: Document failed validation
```
