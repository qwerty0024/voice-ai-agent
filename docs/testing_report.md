# Testing Report (Live Docker PostgreSQL 16 + MongoDB 7 + LangSmith APAC + Live Gemini Verified)

Executed with **CPython 3.12.13** inside `.venv` against running Docker containers (`voice_agent-postgres-dev` on `127.0.0.1:5432` and `voice_agent-mongodb-dev` on `127.0.0.1:27017`), live LangSmith APAC tracing (`voice-ai-agent`), and live Gemini structured extraction (`gemini-3.5-flash-lite`):

```powershell
.\.venv\Scripts\python.exe -B -m pytest tests -q -p no:cacheprovider
```

## Full Suite Summary

| Metric | Result |
| --- | ---: |
| **Previous Baseline** | `98 passed, 0 failed, 0 skipped` |
| **New LangSmith Observability Suite (`test_langsmith_observability.py`)** | `7 passed, 0 failed, 0 skipped` |
| **Current Total** | **105 passed, 0 failed, 0 skipped** |

*(Mock/deterministic unit tests are clearly separated from live database, LangSmith, and Gemini API verification below.)*

## Breakdown by Suite

| Suite | Passed | Skipped | Type | What It Verifies |
| --- | ---: | ---: | --- | --- |
| `test_phase1_init.py` | 10 | 0 | Offline / SQLite mirror | Models, state, mock data counts, slot guards, `do_not_call` upsert regression, MongoDB validators |
| `test_phase2_workflow.py` | 13 | 0 | Offline / mock LLM | Multi-turn confirm/cancel/reschedule, vague time, invalid keys, no-answer, DNC, FAQ vs repair cost, persistence mocks |
| `test_langgraph_real.py` | 3 | 0 | **Real compiled LangGraph** | `StateGraph` + `MemorySaver` + `interrupt()`/`Command(resume=...)` |
| `test_original_cases.py` | 8 | 0 | **Real compiled LangGraph** | Exact 8 original Voice Agent scenarios |
| `test_phase3_scheduling.py` | 17 | 0 | Offline engine + **1 live PG** | Availability, skill/zone, double-booking, cancel/release, hold/accept/decline/expire, concurrency race, rollback, safety, schema readiness, live PG reachability |
| `test_phase4_e2e.py` | 14 | 0 | **Real LangGraph + SchedulingEngine** | All 9 E2E workflows, action validation, ID preservation on recovery, visible persistence failure, checkpointer factory, local trace success/failure |
| `test_phase4_live_services.py` | **6** | 0 | **Live PG + Live MongoDB + LangSmith** | Double-booking `UniqueViolation`, waiting-list hold/expire + cleanup, reschedule rollback, MongoDB upsert/retrieval, strict `$jsonSchema` rejection (`WriteError code=121`), LangSmith APAC config |
| `test_phase5_ui.py` | 5 | 0 | Local HTTP server + real backend | Static assets, brand colour checks, API flows, invalid-action `400`, FAQ multilingual fee vs repair cost |
| `test_training_examples_jsonl.py` | 2 | 0 | Offline schema validation | 10 multilingual training records validated against `ExtractedCustomerInfo` |
| `test_llm_providers_and_errors.py` | 7 | 0 | Offline / mocked LLM errors | OpenAI/Gemini provider config, aliases, missing key, invalid-key redaction, `TimeoutError`, `ValidationError` fallback to human review |
| `test_live_db_integration.py` | **8** | 0 | **Live PG + Live MongoDB + Fallback** | Real `PostgresSchedulingRepository` load vs live SQL counts, synthetic confirm/cancel persistence across restart, audit history, concurrent double-booking prevention, waiting-list hold & atomic accept, MongoDB transcript/handoff restart hydration, live reschedule + `fail_after_release` rollback + `UniqueViolation` conflict, honest disconnection fallback |
| `test_phase7_durable_checkpointing.py` | **5** | 0 | **Live PG PostgresSaver + Fallback** | Idempotent checkpoint tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, `checkpoint_migrations`), clarification interrupt→restart→resume state preservation, safety handoff interrupt→restart→resume, concurrent thread isolation, explicit `MemorySaver` offline fallback |
| `test_langsmith_observability.py` | **7** | 0 | Offline / mocked LangSmith + UI consistency | Missing key (`disabled`), flag off (`configured`), invalid key redaction (`error`), network failure (`error`), remote verify (`verified`), local fallback, single-source status consistency across `/api/status`, Status & KB, and Activity Logs |

## Live Gemini Extraction Verification (`gemini-3.5-flash-lite`)

Executed outside mocks against the live Gemini API using `build_langchain_extractor(provider="gemini", model_name="gemini-3.5-flash-lite")`:
- **English (`4973 ms`):** `ok=True`, `intent=reschedule`, `appliance=AC`, `2026-12-31 SLOT_3`, `landmark="near Metro Gate 2"`.
- **Hindi Devanagari (`3389 ms`):** `ok=True`, `intent=report_new_issue`, `appliance=Washing Machine`, `is_vague_time=true`, `missing_fields=["preferred_date", "preferred_slot_code"]`, `landmark="शिव मंदिर के पास"`.
- **Hinglish (`1451 ms`):** `ok=True`, `intent=confirm`, `appliance=Refrigerator`, `SLOT_4`, `landmark="Apollo Hospital"`.
- **Live invalid API key (`524 ms`):** `ok=False`, `mode="fallback_human_review"`, `requires_human_review=True`, `ChatGoogleGenerativeAIError` (`400 API_KEY_INVALID`).

## Remaining Limitations
- `OPENAI_API_KEY` is not set locally; **Gemini (`gemini-3.5-flash-lite`)** is the verified live LLM provider. OpenAI code path remains implemented and unit-tested.
- Live Gemini API calls are not re-run on every `pytest` invocation to avoid consuming API quota during CI; they are documented separately in [assignment_test_cases.md](assignment_test_cases.md).
