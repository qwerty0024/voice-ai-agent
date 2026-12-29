# Database Design (PostgreSQL + MongoDB)

## 1. PostgreSQL Relational Schema (Source of Truth)

```mermaid
erDiagram
    customers ||--o{ visits : "requests"
    customers ||--o{ waiting_list : "joins"
    customers ||--o{ call_responses : "gives"
    technicians ||--o{ visits : "assigned_to"
    technicians ||--o{ schedules : "works"
    visits ||--o| schedules : "locks_slot"
    visits ||--o{ call_responses : "logged_for"
    visits ||--o| waiting_list : "promoted_from"

    customers {
        text customer_id PK
        text full_name
        text phone_number UK
        text preferred_language
        text service_zone
        text address_line
        boolean do_not_call
        timestamptz do_not_call_updated_at
        timestamptz created_at
    }

    technicians {
        text technician_id PK
        text full_name
        text phone_number UK
        text_array skills
        text_array service_zones
        int max_daily_slots
        boolean is_active
        timestamptz created_at
    }

    visits {
        text visit_id PK
        text customer_id FK
        text technician_id FK
        text appliance_type
        text issue_summary
        date scheduled_date
        text slot_code
        text visit_status
        text notes
        timestamptz created_at
        timestamptz updated_at
    }

    schedules {
        bigserial schedule_id PK
        text technician_id FK
        date scheduled_date
        text slot_code
        text visit_id FK
        text schedule_status
        timestamptz assigned_at
        timestamptz released_at
    }

    waiting_list {
        text waiting_id PK
        text customer_id FK
        text appliance_type
        text issue_summary
        date preferred_date
        text preferred_slot_code
        text priority
        text waiting_status
        text assigned_visit_id FK
        timestamptz created_at
        timestamptz updated_at
    }

    call_responses {
        bigserial response_id PK
        text call_id
        int sequence_no
        text visit_id FK
        text customer_id FK
        text menu_option
        text response_type
        text language_detected
        text transcript_mongo_id
        timestamptz recorded_at
    }
```

### Preventing Duplicate Technician-Slot Assignments & Protecting Completed History

PostgreSQL enforces slot integrity inside the `schedules` table (the authoritative slot ledger):

1. **Partial Unique Index (`uq_schedules_active_technician_slot`):**
   ```sql
   CREATE UNIQUE INDEX uq_schedules_active_technician_slot
       ON schedules (technician_id, scheduled_date, slot_code)
       WHERE schedule_status IN ('booked', 'held', 'in_progress', 'completed');
   ```
   - Guarantees two visits can **never** share the same `(technician_id, scheduled_date, slot_code)` while booked, held, in progress, or **completed**.
   - Keeping `'completed'` in the partial unique index ensures a historical completed appointment can never be accidentally reassigned to another customer in the same slot.
   - Using a partial unique index (instead of a naive table-wide `UNIQUE`) preserves audit history when a slot is `'cancelled'` or `'released'` (`released_at` required) while still allowing that slot to be cleanly re-booked.
2. **One Active or Completed Schedule per Visit (`uq_schedules_active_visit`):**
   ```sql
   CREATE UNIQUE INDEX uq_schedules_active_visit
       ON schedules (visit_id)
       WHERE schedule_status IN ('booked', 'held', 'in_progress', 'completed');
   ```
   - Ensures a single visit cannot hold two technician slots simultaneously.
3. **Multiple Call Response Events per Call (`call_responses`):**
   - `call_id` is **not** `UNIQUE`, allowing invalid keys, retries, timeouts, no-answer events, and final customer choices to be recorded as separate rows ordered by `(call_id, recorded_at)` and `sequence_no`.
   - Indexed via `idx_call_responses_call_id_recorded_at ON call_responses (call_id, recorded_at)`.
4. **Domain `CHECK` Constraints:**
   - `slot_code` is strictly restricted to `('SLOT_1', 'SLOT_2', 'SLOT_3', 'SLOT_4')`.
   - `visits.visit_status` is restricted to `('scheduled', 'confirmed', 'held', 'cancelled', 'completed')`.
   - `schedules.schedule_status` is restricted to `('booked', 'held', 'in_progress', 'completed', 'cancelled', 'released')`.
   - `technicians.max_daily_slots` is enforced as `= 4` to match the Phase 1 assumption.

---

## 2. MongoDB Collections (Flexible Logs & Unstructured Data)

| Collection | Purpose | Primary Lookup Indexes | Key Linked IDs |
| --- | --- | --- | --- |
| `transcripts` | Raw & normalized multilingual call transcripts with turn-level timestamps and language metadata | `call_id` (unique), `(visit_id, created_at)`, `customer_id` | `call_id`, `visit_id`, `customer_id` |
| `extracted_details` | Structured Pydantic `ExtractedCustomerInfo` payloads plus extraction confidence and LLM metadata | `call_id`, `(visit_id, created_at)`, `needs_clarification` | `call_id`, `visit_id`, `transcript_id` |
| `decision_logs` | Deterministic scheduling/routing decision audit trail (`AgentDecision`), rule checks, and candidate slots | `call_id`, `(visit_id, created_at)`, `action` | `call_id`, `visit_id`, `customer_id` |
| `human_handoffs` | Human escalation queue items (safety flags, low confidence, no slots, complex complaints) | `handoff_id` (unique), `(status, severity, created_at)`, `visit_id` | `handoff_id`, `call_id`, `visit_id`, `customer_id` |

Every collection ships with a MongoDB `$jsonSchema` validator (`validationLevel: "strict"`) defined in `src/voice_agent/db/mongodb/collections.py` so malformed payloads are rejected at write time.
