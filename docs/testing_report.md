# Testing Report (Phase 1–6 QA)

Executed with **CPython 3.12.13** inside `.venv`:

```powershell
.\.venv\Scripts\python.exe -B -m pytest tests -v -p no:cacheprovider
```

## Summary

| Metric | Count |
| --- | ---: |
| **Total collected** | **76** |
| **Passed** | **69** |
| **Failed** | **0** |
| **Skipped** | **7** *(live external services unavailable locally)* |

## Breakdown by Suite

| Suite | Passed | Skipped | Type | What It Verifies |
| --- | ---: | ---: | --- | --- |
| `test_phase1_init.py` | 10 | 0 | Offline / SQLite mirror | Models, state, mock data counts, slot guards, `do_not_call` upsert regression, MongoDB validators |
| `test_phase2_workflow.py` | 13 | 0 | Offline / mock LLM | Multi-turn confirm/cancel/reschedule, vague time, invalid keys, no-answer, DNC, FAQ vs repair cost, persistence mocks |
| `test_langgraph_real.py` | 3 | 0 | **Real compiled LangGraph** | `StateGraph` + `MemorySaver` + `interrupt()`/`Command(resume=...)` |
| `test_original_shramii_cases.py` | 8 | 0 | **Real compiled LangGraph** | Exact 8 original Shramii scenarios |
| `test_phase3_scheduling.py` | 16 | 1 | Offline engine + 1 live PG gate | Availability, skill/zone, double-booking, cancel/release, hold/accept/decline/expire, concurrency race, rollback, safety, schema readiness |
| `test_phase4_e2e.py` | 14 | 0 | **Real LangGraph + SchedulingEngine** | All 9 E2E workflows, action validation, ID preservation on recovery, visible persistence failure, checkpointer factory, local trace success/failure |
| `test_phase4_live_services.py` | 0 | 6 | Live PG / MongoDB / LangSmith | Skipped honestly until services/credentials exist |
| `test_phase5_ui.py` | 5 | 0 | Local HTTP server + real backend | Static assets, brand colour checks (no teal left), API flows, invalid-action `400`, FAQ multilingual fee vs repair cost |

## Skipped Live Tests (Why)
- **PostgreSQL (`127.0.0.1:5432` closed):** 4 tests (`test_postgres_port_reachable`, `test_unique_slot_constraint_blocks_double_booking`, `test_waiting_list_offer_hold_accept_and_expiry`, `test_appointment_transaction_rollback_preserves_original`).
- **MongoDB (`127.0.0.1:27017` closed):** 2 tests (`test_transcript_extracted_and_handoff_upsert_and_retrieval`, `test_strict_schema_rejects_malformed_document`).
- **Remote LangSmith (`LANGSMITH_API_KEY` not configured):** 1 test (`test_langsmith_env_configured`).
