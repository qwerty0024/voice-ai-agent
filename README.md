# Voice AI Agent

**AI-Powered Multi-Agent Voice System for Automated Customer Appointment Confirmation and Technician Scheduling**

An internship project built with **Python 3.12, LangGraph, LangChain, Pydantic, PostgreSQL, MongoDB**, and a zero-dependency **Balanced 3D + Premium SaaS** web console.

> **Honest Integration Status:** All core workflows, real compiled LangGraph `StateGraph` orchestration with **durable PostgreSQL checkpointing (`PostgresSaver`)**, deterministic scheduling backed by **live PostgreSQL 16 (`PostgresSchedulingRepository`)** (including atomic `reschedule_visit_tx` with `fail_after_release` rollback & skill/zone validation), **live MongoDB 7 (`MongoLogRepositories`)** with restart hydration, **centralized LangSmith APAC tracing status (`configured` / `enabled` / `verified` / `disabled` / `error`)**, and **live Gemini (`gemini-3.5-flash-lite`) multilingual extraction** are verified (**105 passed, 0 failed, 0 skipped**). Set `VOICE_AGENT_DATA_MODE=memory` or `VOICE_AGENT_CHECKPOINTER=memory` for explicit offline/demo `MemorySaver` mode.

---

## Key Features

- **Three Cohesive Visual Experiences** (`#landing`, Light SaaS Dashboard, Dark Voice Simulator) using Midnight Black (`#080B12`), Deep Navy (`#111827`), Electric Blue (`#155EEF`), Bright Blue (`#3B82F6`), White (`#F8FAFC`), and Alert Red (`#EF3340`).
- **Real-Time 3D Electric-Blue AI Core** (`src/voice_agent/ui/static/orb.js`) using custom WebGL SDF raymarching, orbiting gimbal rings, subtle particles, workflow-reactive states (`idle`, `listening`, `processing`, `speaking`, `error`), Canvas 2D fallback, and `prefers-reduced-motion: reduce` support.
- **One Coordinated LangGraph Workflow** (no autonomous black-box booking):
  1. **Calling workflow (deterministic):** 3-option menu (`1 = Confirm`, `2 = Cancel`, `3 = Reschedule`), multi-event logging per `call_id`, invalid-key retries, and status preservation on `no_answer`.
  2. **Multilingual understanding (LangChain + Pydantic):** Supports English, Hindi (Devanagari), Romanized Hindi (Hinglish), and mixed-language inputs; flags vague time requests (`"after lunch"`, `"kal shaam ko"`) and missing details; handles clarification loops via `interrupt()` / `Command(resume=...)`.
  3. **Safety guard & grounded FAQ/RAG:** Do-not-call takes top priority over all routing; urgent safety hazards (`burning smell`, `smoke`, `spark`, `gas leak`) block ordinary scheduling and escalate to human review; unknown total repair costs are never confused with inspection fees.
- **Deterministic 4-Slot Technician Scheduling Engine:**
  - 3 active technicians × 4 fixed daily slots (`SLOT_1` 09:00–11:00 to `SLOT_4` 17:00–19:00) = **12 daily slots** (`10` booked, `2` open).
  - Enforces appliance skills, service zones, and double-booking prevention.
  - Cancellations preserve audit history (`released_at`) and **never** auto-assign the freed slot.
  - Waiting-list offers temporarily **hold** slots with TTL expiry (`30 min`); only explicit acceptance converts a hold into a confirmed booking.
  - Transactional rescheduling checks availability first, returns alternatives if full, and rolls back cleanly on error.

---

## Technology Stack & Dependencies

See [requirements.txt](requirements.txt):
- **Orchestration & LLM:** `langgraph`, `langchain`, `langchain-core`, `langchain-openai`
- **Validation & Config:** `pydantic`, `pydantic-settings`, `python-dotenv`, `jsonschema`
- **Databases:** `psycopg[binary]` (PostgreSQL — source of truth), `pymongo` (MongoDB — transcripts, extractions, decision logs, handoffs)
- **Testing:** `pytest` (plus stdlib `unittest`)
- **UI Server:** Zero-dependency Python `ThreadingHTTPServer` + HTML/CSS/ES Modules + WebGL GLSL shader (`orb.js`)

---

## Installation & Setup Guide

```powershell
cd voice-ai-agent

# 1. Create Python 3.12 virtual environment (if not already present)
python -m venv .venv
.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Configure environment variables (never commit .env)
Copy-Item .env.example .env
```

### Run the Web Console (Zero External Services Needed)

```powershell
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m voice_agent.ui.server
```

Open **`http://127.0.0.1:8000`** in your browser.

### Start Live PostgreSQL 16 & MongoDB 7 (Docker Compose)

```powershell
# Bound strictly to 127.0.0.1 (never exposed publicly)
docker compose up -d
docker compose ps

$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m voice_agent.db.postgres.init_db
.\.venv\Scripts\python.exe -m voice_agent.db.postgres.init_checkpoints
.\.venv\Scripts\python.exe -m voice_agent.db.mongodb.init_mongo
```

### Run Automated Tests

```powershell
.\.venv\Scripts\python.exe -B -m pytest tests -v -p no:cacheprovider
```

---

## System Architecture

```text
Public Landing (#landing) ──┐
Light SaaS Dashboard        ├──> src/voice_agent/ui/server.py (16 JSON routes)
Dark Voice Simulator        ┘           │
                                        ▼
                            VoiceAgentSystemPipeline (Phase 4)
                     ┌──────────────────┼──────────────────┐
                     ▼                  ▼                  ▼
         LangGraph StateGraph   SchedulingEngine    Persistence Interfaces
         (calling, understand,  (skill/zone/hold/   (PostgreSQL call_responses
          safety, RAG, handoff)  expire/rollback)    & MongoDB logs/handoffs)
```

### Project Structure

```text
src/voice_agent/
├── config.py                 # Slot windows, settings & constants
├── policies.py               # Pure do-not-call & priority routing guards
├── observability.py          # LangSmith config + local structured tracing
├── models/                   # Pydantic models (intent, appliance, customer, safety, decision, status)
├── state/workflow_state.py   # Shared LangGraph TypedDict state
├── data/                     # Mock JSON (3 technicians, 10 visits, 4 waiting list, 7 FAQs)
├── rag/knowledge_base.py     # Grounded multilingual FAQ/pricing retrieval
├── workflow/                 # calling, understanding, safety_guard, responses, graph (StateGraph)
├── scheduling/               # Deterministic engine, in-memory + PostgreSQL repos, CLI demo
├── db/                       # schema.sql, init_db.py, MongoDB validators, persistence interfaces
├── integration/pipeline.py   # Connected end-to-end pipeline
└── ui/                       # HTTP server, backend adapter, static HTML/CSS/JS/WebGL orb
tests/                        # 76 tests across Phases 1–5 + live-service gates
docs/                         # Assumptions, DB design, testing report, demo script
```

---

### Why PostgreSQL and MongoDB?

This project intentionally uses **both** databases because booking state and voice conversation logs have fundamentally different access and consistency needs:

| Concern | PostgreSQL 16 (`voice_agent_scheduler`) | MongoDB 7 (`voice_agent_voice_logs`) |
| --- | --- | --- |
| **Role** | **Single source of truth** for bookings, technicians, slots, waiting-list holds, and `do_not_call` flags | **Document & audit store** for multilingual transcripts, extracted details, decision logs, and human handoffs |
| **Why chosen** | Requires strict relational foreign keys, ACID transactions (atomic reschedule & waiting-list accept/rollback), and partial unique index `uq_schedules_active_technician_slot` to guarantee zero double bookings | Conversation turns, extracted Pydantic fields, and escalation payloads vary in shape across languages and workflow branches; `$jsonSchema` strict validation enforces shape while keeping nested turns easy to query and store |

---

## Documentation Index

- [docs/assignment_compliance_matrix.md](docs/assignment_compliance_matrix.md) — Strict audit of every original assignment requirement
- [docs/assignment_test_cases.md](docs/assignment_test_cases.md) — Verification report for all 8 original scenarios
- [docs/database_demonstration.md](docs/database_demonstration.md) — Verified live PostgreSQL 16 & MongoDB 7 queries and output
- [docs/integration_design.md](docs/integration_design.md) — One-page architecture diagram (APIs, webhooks, DB tables, failure handling)
- [docs/assumptions.md](docs/assumptions.md) — 4-slot capacity, status semantics, do-not-call policy
- [docs/database_design.md](docs/database_design.md) — PostgreSQL ER diagram, unique-slot guards, MongoDB `$jsonSchema`
- [docs/testing_report.md](docs/testing_report.md) — Full Phase 1–6 test matrix (mock vs real LangGraph vs live DB)
- [docs/langsmith_traces.md](docs/langsmith_traces.md) — Verified remote LangSmith APAC traces (1 success + 1 failure)
- [docs/demo_script.md](docs/demo_script.md) — Time-boxed 3-minute demonstration script

---

## Known Limitations

1. **Live databases & LangSmith verified:** Docker Desktop (`WSL 2`) runs `postgres:16-alpine` (`127.0.0.1:5432`) and `mongo:7` (`127.0.0.1:27017`), and LangSmith APAC traces (`voice-ai-agent`) are verified. All **78** automated tests pass with **0 skipped**.
2. **OpenAI API key unconfigured:** `OPENAI_API_KEY` is not configured in `.env`; live English/Hindi OpenAI model calls are not yet verified, and the UI simulator uses the labeled deterministic demo extractor (`demo_deterministic`).
3. **No real telephony:** Push-to-Talk uses the browser's optional **Web Speech API** where supported, with full text-only fallback. No Twilio/SIP/external STT-TTS service is connected.
4. **3D orb attribution:** Inspired by *Reactive Orb* by vladkolokolnikov (**CC BY 4.0**) on [Spline Community](https://app.spline.design/community/file/306ca2a5-d1ab-46ac-a27c-198575c82db0). Implemented locally with WebGL SDF raymarching (zero external CDN fetches).
