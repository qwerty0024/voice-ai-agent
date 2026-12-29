# Testing Report (Live Docker PostgreSQL 16 + MongoDB 7 Verified)

Executed with **CPython 3.12.13** inside `.venv` against running Docker containers (`voice_agent-postgres-dev` on `127.0.0.1:5432` and `voice_agent-mongodb-dev` on `127.0.0.1:27017`):

```powershell
.\.venv\Scripts\python.exe -B -m pytest tests -q -p no:cacheprovider
```

## Repeatability Summary (Two Consecutive Full Runs)

| Run | Total | Passed | Failed | Skipped | Duration |
| --- | ---: | ---: | ---: | ---: | --- |
| **Run 1** | **78** | **77** | **0** | **1** *(LangSmith API key only)* | `3.62s` |
| **Run 2** | **78** | **77** | **0** | **1** *(LangSmith API key only)* | `3.64s` |

## Breakdown by Suite

| Suite | Passed | Skipped | Type | What It Verifies |
| --- | ---: | ---: | --- | --- |
| `test_phase1_init.py` | 10 | 0 | Offline / SQLite mirror | Models, state, mock data counts, slot guards, `do_not_call` upsert regression, MongoDB validators |
| `test_phase2_workflow.py` | 13 | 0 | Offline / mock LLM | Multi-turn confirm/cancel/reschedule, vague time, invalid keys, no-answer, DNC, FAQ vs repair cost, persistence mocks |
| `test_langgraph_real.py` | 3 | 0 | **Real compiled LangGraph** | `StateGraph` + `MemorySaver` + `interrupt()`/`Command(resume=...)` |
| `test_original_cases.py` | 8 | 0 | **Real compiled LangGraph** | Exact 8 original Voice Agent scenarios |
| `test_phase3_scheduling.py` | 17 | 0 | Offline engine + **1 live PG** | Availability, skill/zone, double-booking, cancel/release, hold/accept/decline/expire, concurrency race, rollback, safety, schema readiness, live PG reachability |
| `test_phase4_e2e.py` | 14 | 0 | **Real LangGraph + SchedulingEngine** | All 9 E2E workflows, action validation, ID preservation on recovery, visible persistence failure, checkpointer factory, local trace success/failure |
| `test_phase4_live_services.py` | **5** | 1 | **Live PG + Live MongoDB** | Double-booking `UniqueViolation`, waiting-list hold/expire + cleanup, reschedule rollback, MongoDB upsert/retrieval, strict `$jsonSchema` rejection (`WriteError code=121`) |
| `test_phase5_ui.py` | 5 | 0 | Local HTTP server + real backend | Static assets, brand colour checks, API flows, invalid-action `400`, FAQ multilingual fee vs repair cost |
| `test_training_examples_jsonl.py` | 2 | 0 | Offline schema validation | 10 multilingual training records validated against `ExtractedCustomerInfo` |

## Live Database Guarantees Verified

- **PostgreSQL 16 (`127.0.0.1:5432`):**
  - Row counts: `customers: 14`, `technicians: 3`, `visits: 10`, `schedules: 10`, `waiting_list: 4`, `call_responses: 0`.
  - Duplicate insert on `(TECH-001, 2026-12-30, SLOT_1)` rejected with `UniqueViolation` on `uq_schedules_active_technician_slot`.
  - Failed reschedule transaction for `VISIT-005` rolled back cleanly; row remained `('VISIT-005', 'TECH-002', 'SLOT_1', 'scheduled')`.
- **MongoDB 7 (`127.0.0.1:27017`):**
  - Collections initialized with strict `$jsonSchema` validators: `decision_logs`, `extracted_details`, `human_handoffs`, `transcripts`.
  - Malformed document insert `{"call_id": "BAD-MALFORMED-DOC"}` rejected with `WriteError code=121: Document failed validation`.

## Remaining Skipped Test
- **1 test skipped:** `TestLiveLangSmithTracing::test_langsmith_env_configured` — requires `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` in `.env`.
