# Assumptions & Architectural Boundaries (Phase 1)

## 1. Fixed Technician Slot Capacity

- Every active technician is assumed to have **4 appointment slots per service day**:
  | Slot Code | Time Window (Local) | Duration |
  | --- | --- | --- |
  | `SLOT_1` | `09:00` – `11:00` | 2 hours |
  | `SLOT_2` | `11:30` – `13:30` | 2 hours |
  | `SLOT_3` | `14:30` – `16:30` | 2 hours |
  | `SLOT_4` | `17:00` – `19:00` | 2 hours |
- Travel/buffer gaps of 30 minutes (morning/afternoon) and 60 minutes (lunch) are baked into the slot definitions so Phase 2 scheduling logic stays deterministic and easy to explain.
- With **3 technicians**, daily system capacity is `3 × 4 = 12` slots.
- The mock dataset seeds **10 existing customer appointments** on `2026-12-30`:
  - `TECH-001` (Rajesh Sharma): 4/4 slots booked (`SLOT_1`–`SLOT_4`).
  - `TECH-002` (Vikram Nair): 3/4 slots booked (`SLOT_1`–`SLOT_3`; `SLOT_4` open).
  - `TECH-003` (Anil Deshmukh): 3/4 slots booked (`SLOT_1`–`SLOT_3`; `SLOT_4` open).
- Leaving **2 open slots** makes it easy to test rescheduling, cancellation backfill, and waiting-list promotion in Phase 2.

## 2. Source of Truth

- **PostgreSQL** is the **sole source of truth** for customers, technicians, visits, schedules, waiting list entries, and call outcomes.
- **MongoDB** never authorizes or locks a booking. It stores raw multilingual transcripts, structured LLM extractions, decision audit logs, and human handoff tickets.
- Cross-store linkage uses stable string IDs (`visit_id`, `customer_id`, `call_id`) and optional `transcript_mongo_id` pointers stored on `call_responses`.

## 3. Single Coordinated LangGraph Workflow

Instead of autonomous LLM agents deciding what to do freely, the system uses **one coordinated LangGraph graph** with three bounded responsibilities:

1. **Calling workflow** — deterministic menu and call-response routing.
2. **Detail collection** — multilingual LLM extraction constrained to Pydantic schemas.
3. **Decision workflow** — deterministic Python rules for scheduling, conflict checks, waiting-list promotion, and human escalation.

## 4. Appointment Status Semantics & Alignment

| `visits.visit_status` | Meaning | Aligned `schedules.schedule_status` | Slot Blocked? |
| --- | --- | --- | --- |
| `scheduled` | Booked and holds a technician slot, awaiting confirmation. | `booked` | Yes |
| `confirmed` | Customer confirmed the appointment. | `booked` | Yes |
| `held` | Temporarily paused pending clarification, escalation, or reschedule review. | `held` | Yes |
| `cancelled` | Appointment cancelled; `released_at` is set and row is preserved for audit. | `released` | No (reusable) |
| `completed` | Service visit finished (terminal). Historical slot cannot be reassigned. | `completed` | Yes (permanent) |

## 5. Do-Not-Call Policy

- `customers.do_not_call` defaults to `FALSE` and blocks all future automated outbound calls when `TRUE`.
- Any do-not-call request (`do_not_call_requested`, `call_response_type == 'do_not_call'`, or `CustomerIntent.DO_NOT_CALL`) takes priority over every other workflow route.

## 6. Phase 1 Constraints

- **Mock data only:** No real customer phone numbers, addresses, or PII.
- **No dashboard:** Streamlit UI is deferred to a later phase.
- **No telephony/voice:** Speech-to-text, TTS, and SIP/telephony are deferred.
- **No extra APIs:** No FastAPI/Flask service layer in Phase 1.
- **No live LLM calls:** Pydantic schemas define the exact extraction contract; prompts and nodes come in Phase 2.
