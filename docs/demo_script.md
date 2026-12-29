# Voice AI Agent — 3-Minute Demonstration Script

Use this time-boxed **3-minute** walkthrough to demonstrate the full Voice AI Agent system clearly and honestly.

## Pre-Demo Start

```powershell
Set-Location "C:\Users\Sushanth\voice ai agent"
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m voice_agent.ui.server
```

Open **`http://127.0.0.1:8000`**.

---

## Timed Walkthrough (0:00 – 3:00)

### `0:00 – 0:25` — Landing Page & Architecture (`#landing`)
- Introduce the project: **Voice AI Agent** — one coordinated LangGraph workflow for deterministic call menus, multilingual Pydantic extraction, grounded FAQ/RAG, and transactional technician scheduling.
- Note the live WebGL 3D AI core and click **Enter Dashboard**.

### `0:25 – 0:50` — Admin Overview (`#overview`)
- Point out the `3×2` KPI grid (`12` daily slots = `3 technicians × 4 slots`, `10` booked, `2` open) and the **Technician Slot Utilization** chart (`TECH-001`: 100%, `TECH-002`: 75%, `TECH-003`: 75%).
- Briefly mention **PostgreSQL 16** (authoritative bookings + double-booking guard) vs **MongoDB 7** (strict `$jsonSchema` transcripts, extractions, decision logs, handoffs).

### `0:50 – 1:25` — Cancellation, Slot Release & Waiting-List Holds (`#visits`, `#schedules`, `#waiting-list`)
- On **Visits**, click **Cancel** on `VISIT-001` → show **Schedule Audit Ledger** preserves the row as `released` with `released_at` (never auto-reassigned).
- Open **Schedules** → verify `TECH-001 SLOT_1` is now `OPEN`.
- Open **Waiting List** → click **Process & Hold Offers** (`WAIT-001` becomes `offered` with a temporary 30-min hold) → click **Accept** (`WAIT-001` atomically becomes `promoted`). Mention **Expire Stale Offers** releases expired holds while preserving history.

### `1:25 – 2:20` — AI Voice Simulator (`#simulator`)
- Note the honest mode badge (`Web Speech PTT` / `Text-only fallback`, deterministic demo extractor when `OPENAI_API_KEY` is unset).
- **Press 1 → not home:** Click **Press 1** → **Send Call** → graph pauses via `interrupt()` for appliance details → resume with `"Actually, I will not be home"` → intent switches `confirm → cancel`.
- **Safety hazard:** Click **Burning smell** → **Send Call** → 3D orb shifts to **Alert Red (`#EF3340`)**, ordinary scheduling is blocked, and a `critical` human handoff is created.
- **Unknown repair cost:** Click **Repair cost?** → **Send Call** → refuses to invent a repair quote or confuse it with the `INR 299` inspection fee.

### `2:20 – 2:45` — Human Review & Status/KB (`#handoffs`, `#status`)
- Open **Human Review** → show the escalated safety case, add a note, and click **Mark Resolved**.
- Open **Status & KB** → query `"AC inspection charge?"` in Hinglish (`INR 299 hai`), and point out honest live service status (PostgreSQL 16, MongoDB 7, LangSmith APAC verified; `OPENAI_API_KEY` unset).

### `2:45 – 3:00` — Proof & Wrap-Up
- Highlight verified evidence in [`docs/testing_report.md`](testing_report.md) (**78 passed, 0 failed, 0 skipped**), [`docs/database_demonstration.md`](database_demonstration.md), [`docs/langsmith_traces.md`](langsmith_traces.md) (2 real APAC traces), and [`data/training_examples.jsonl`](../data/training_examples.jsonl) (10 valid JSONL examples).
- Optional CLI proof:
  ```powershell
  $env:PYTHONPATH = "src"
  .\.venv\Scripts\python.exe -B -m voice_agent.scheduling.demo
  ```
