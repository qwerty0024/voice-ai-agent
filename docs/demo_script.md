# Shramii Voice AI Agent — Demonstration Script

Use this 5-minute walkthrough to demonstrate every capability cleanly.

## Start the App
```powershell
Set-Location "voice-ai-agent"
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -m shramii.ui.server
```
Open `http://127.0.0.1:8000`.

## Walkthrough Steps

1. **Public Landing Page (`#landing`)**
   - Highlight the dark midnight-black / electric-blue aesthetic and the live WebGL 3D AI core with orbital rings and subtle particles.
   - Click **Enter Dashboard**.

2. **Admin Overview (`#overview`)**
   - Show the clean light-theme SaaS layout, collapsible sidebar (`‹` / `›`), `3×2` KPI grid (`12` daily slots, `10` booked, `2` open), and **Technician Slot Utilization** bar chart (`TECH-001`: 100%, `TECH-002`: 75%, `TECH-003`: 75%).

3. **Visits & Schedules (`#visits`, `#schedules`)**
   - Click **Cancel** on `VISIT-001` → show **Schedule Audit Ledger** retains the row with `status=released` and `released_at` (no auto-reassignment!).
   - Open **Schedules** → verify `TECH-001 SLOT_1` is now `OPEN`.

4. **Waiting List (`#waiting-list`)**
   - Click **Process & Hold Offers** → `WAIT-001` (urgent) and `WAIT-002` (high) become **`offered`** (temporarily held so no other customer receives the same slot).
   - Click **Accept** on `WAIT-001` → atomically becomes **`promoted`**.
   - Click **Expire Stale Offers** → demonstrates hold release with preserved audit history.

5. **AI Voice Simulator (`#simulator`)**
   - Note honest status badge (`Web Speech PTT` vs `Text-only fallback`).
   - Click **Press 1** → **Send Call** → pauses for follow-up (`appliance problem, landmark, preferred time`). Resume with `"Actually, I will not be home"` → intent updates `confirm → cancel`!
   - Click **Burning smell** → **Send Call** → 3D AI core shifts to **Alert Red (`#EF3340`)**, ordinary scheduling is blocked, and an urgent `human_handoff` interrupt appears.
   - Click **Repair cost?** → **Send Call** → refuses to invent a repair quote or confuse it with the `INR 299` inspection fee.

6. **Human Review (`#handoffs`) & Status/KB (`#status`)**
   - Open **Human Review** → add a resolution note and click **Mark Resolved**.
   - Open **Status & KB** → test `"AC inspection charge?"` in **Hinglish** (`INR 299 hai`), and point out honest live/unavailable service reporting.

7. **CLI Scheduling Demo (Optional)**
   ```powershell
   $env:PYTHONPATH = "src"
   .\.venv\Scripts\python.exe -B -m shramii.scheduling.demo
   ```
