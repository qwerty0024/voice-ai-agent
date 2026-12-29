# Database Demonstration Guide (PostgreSQL 16 + MongoDB 7)

> **Verified Live Environment:** Both databases are running locally via Docker Compose (`docker compose up -d`), bound strictly to `127.0.0.1` (never exposed publicly):
> - **PostgreSQL 16** (`voice_agent-postgres-dev`, `postgres:16-alpine` on `127.0.0.1:5432`, DB `voice_agent_scheduler`)
> - **MongoDB 7** (`voice_agent-mongodb-dev`, `mongo:7` on `127.0.0.1:27017`, DB `voice_agent_voice_logs`)
>
> All live database tests pass (`78 passed, 0 failed, 0 skipped`).

---

## 1. Reproducible Local Startup (`docker-compose.yml`)

```powershell
# Start local PostgreSQL 16 + MongoDB 7 (localhost-only ports)
docker compose up -d
docker compose ps

# Initialize PostgreSQL schema & seed mock data
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m voice_agent.db.postgres.init_db

# Initialize MongoDB collections with strict $jsonSchema validators
.\.venv\Scripts\python.exe -m voice_agent.db.mongodb.init_mongo

# Run live PostgreSQL & MongoDB integration tests
.\.venv\Scripts\python.exe -B -m pytest tests/test_phase4_live_services.py -v -p no:cacheprovider
```

---

## 2. PostgreSQL Schema & Verified Live Output

Schema file: [`src/voice_agent/db/postgres/schema.sql`](../src/voice_agent/db/postgres/schema.sql)

Tables implemented & seeded row counts (verified live):
1. `customers`: `14` rows (includes `do_not_call` flag and partial index)
2. `technicians`: `3` rows (`skills[]`, `service_zones[]`, `max_daily_slots = 4`)
3. `visits`: `10` rows (service appointments & status checks)
4. `schedules`: `10` rows (authoritative slot ledger with double-booking prevention)
5. `waiting_list`: `4` rows (priority queue with temporary hold/offer expiry fields)
6. `call_responses`: `2` rows (multi-event log per `call_id`; grows on live simulator calls)

### Query A — List Tomorrow's Schedule by Technician (Executed Live)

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

**Actual Live Output (10 rows):**

| `technician_id` | `technician_name` | `scheduled_date` | `slot_code` | `schedule_status` | `visit_id` | `customer_name` | `appliance_type` | `visit_status` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `TECH-001` | Rajesh Sharma | `2026-12-30` | `SLOT_1` | `booked` | `VISIT-001` | Aarav Mehta | AC | `scheduled` |
| `TECH-001` | Rajesh Sharma | `2026-12-30` | `SLOT_2` | `booked` | `VISIT-002` | Priya Verma | Refrigerator | `scheduled` |
| `TECH-001` | Rajesh Sharma | `2026-12-30` | `SLOT_3` | `booked` | `VISIT-003` | Rohan Kulkarni | Washing Machine | `scheduled` |
| `TECH-001` | Rajesh Sharma | `2026-12-30` | `SLOT_4` | `booked` | `VISIT-004` | Neha Gupta | AC | `scheduled` |
| `TECH-002` | Vikram Nair | `2026-12-30` | `SLOT_1` | `booked` | `VISIT-005` | Karthik Reddy | Washing Machine | `scheduled` |
| `TECH-002` | Vikram Nair | `2026-12-30` | `SLOT_2` | `booked` | `VISIT-006` | Ananya Iyer | Water Purifier | `scheduled` |
| `TECH-002` | Vikram Nair | `2026-12-30` | `SLOT_3` | `booked` | `VISIT-007` | Siddharth Joshi | Microwave | `scheduled` |
| `TECH-003` | Anil Deshmukh | `2026-12-30` | `SLOT_1` | `booked` | `VISIT-008` | Meera Banerjee | Geyser | `scheduled` |
| `TECH-003` | Anil Deshmukh | `2026-12-30` | `SLOT_2` | `booked` | `VISIT-009` | Imran Sheikh | AC | `scheduled` |
| `TECH-003` | Anil Deshmukh | `2026-12-30` | `SLOT_3` | `booked` | `VISIT-010` | Sneha Patil | Refrigerator | `scheduled` |

### Query B — Double-Booking Prevention & Transaction Rollback (Verified Live)

Enforced by the partial unique index in `schema.sql`:

```sql
CREATE UNIQUE INDEX IF NOT EXISTS uq_schedules_active_technician_slot
    ON schedules (technician_id, scheduled_date, slot_code)
    WHERE schedule_status IN ('booked', 'held', 'in_progress', 'completed');
```

- **Double-booking negative test:** Inserting a second active row for `('TECH-001', '2026-12-30', 'SLOT_1')` raises PostgreSQL `UniqueViolation` (SQLSTATE `23505`) on `uq_schedules_active_technician_slot`.
- **Transaction rollback test:** A failing `reschedule_visit_tx('VISIT-005', ...)` rolls back cleanly, leaving `('VISIT-005', 'TECH-002', 'SLOT_1', 'scheduled')` untouched.

---

## 3. MongoDB Collections, Validation & Verified Live Output

Schema definitions: [`src/voice_agent/db/mongodb/collections.py`](../src/voice_agent/db/mongodb/collections.py)

Collections implemented with `validationLevel: "strict"` and verified live document counts:
- `transcripts`: `5` documents
- `extracted_details`: `5` documents
- `decision_logs`: `4` documents
- `human_handoffs`: `3` documents

### Saved Live Documents (Sampled from `voice_agent_voice_logs`)

**`transcripts` sample:**
```json
{
  "call_id": "LIVE-MONGO-TEST-001",
  "visit_id": "VISIT-001",
  "customer_id": "CUST-001",
  "language_detected": "en",
  "full_transcript": "customer: confirm",
  "turns": [{ "speaker": "customer", "text": "confirm" }]
}
```

**`extracted_details` sample:**
```json
{
  "call_id": "LIVE-MONGO-TEST-001",
  "visit_id": "VISIT-001",
  "customer_id": "CUST-001",
  "prompt_version": "v1",
  "extraction_model": "test",
  "needs_clarification": false,
  "extracted_info": { "intent": "confirm" }
}
```

**`decision_logs` sample (written from live UI simulator):**
```json
{
  "call_id": "CALL-UI-B66FC7",
  "visit_id": "VISIT-001",
  "customer_id": "CUST-001",
  "action": "confirm_appointment",
  "assigned_technician_id": "TECH-001",
  "assigned_date": "2026-12-30",
  "assigned_slot_code": "SLOT_1",
  "reason": "Confirmed VISIT-001 with TECH-001 at SLOT_1.",
  "requires_human": false
}
```

### Query C — Retrieve Cases Sent to Human Review (Executed Live)

```javascript
db.human_handoffs.find(
  { status: { $in: ["open", "in_review"] } },
  { _id: 0, handoff_id: 1, call_id: 1, visit_id: 1, reason_code: 1, severity: 1, status: 1, created_at: 1 }
).sort({ severity: 1, created_at: -1 });
```

**Actual Live Output:**
```json
[
  {
    "handoff_id": "HO-LIVE-TEST-001",
    "call_id": "LIVE-MONGO-TEST-001",
    "visit_id": "VISIT-001",
    "reason_code": "safety_hazard",
    "severity": "critical",
    "status": "open"
  }
]
```

### Strict Schema Validation Check (Verified Live)

```javascript
// Missing required fields or invalid enum value raises WriteError (code 121):
db.human_handoffs.insertOne({ handoff_id: "BAD-001", severity: "unknown_level" });
// Verified error: MongoServerError / WriteError code=121 (Document failed validation)
```
