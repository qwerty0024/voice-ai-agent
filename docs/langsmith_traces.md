# LangSmith Trace Verification Evidence (VERIFIED — APAC Region)

> **Status: VERIFIED** — Real remote LangSmith traces uploaded and retrieved from the **Asia Pacific (APAC)** endpoint (`https://apac.api.smith.langchain.com`).

## Configuration (Secrets Never Displayed)

| Variable | Value / Status |
| --- | --- |
| `LANGSMITH_TRACING` | `true` |
| `LANGSMITH_PROJECT` | `voice-ai-agent` |
| `LANGSMITH_ENDPOINT` | `https://apac.api.smith.langchain.com` |
| `LANGSMITH_API_KEY` | Configured in local gitignored `.env` (not exposed) |

## Verified Remote Traces (Mock Data Only)

### 1. Successful Customer Confirmation Workflow
- **Run Name:** `voice_agent.confirm_workflow.success`
- **Trace ID:** `164c5ee4-97a1-42c2-9550-0cf8eb92183b`
- **Status:** `success`
- **Error:** `None`
- **LangSmith URL:** https://apac.smith.langchain.com/o/afdbdcf8-c5fe-40c2-a3bb-772830bdae23/projects/p/d6bedc08-4d5b-44bb-910b-f21c3312d327/r/164c5ee4-97a1-42c2-9550-0cf8eb92183b?poll=true

### 2. Controlled Workflow Failure Trace
- **Run Name:** `voice_agent.workflow.controlled_failure`
- **Trace ID:** `d5695dd6-e6e6-4d4b-8b5f-18bb4ce9768d`
- **Status:** `error`
- **Error:** `RuntimeError('Controlled workflow failure for LangSmith error trace verification.')` *(raised inside `detail_collection` node)*
- **LangSmith URL:** https://apac.smith.langchain.com/o/afdbdcf8-c5fe-40c2-a3bb-772830bdae23/projects/p/d6bedc08-4d5b-44bb-910b-f21c3312d327/r/d5695dd6-e6e6-4d4b-8b5f-18bb4ce9768d?poll=true

### 3. Centralized Status Verification Trace (Phase 9 — Real LangGraph Run)
- **Run Name:** `voice_agent.langsmith_status_verification`
- **Trace ID:** `8538b12d-1e00-466f-b8c9-c9f2eac9768a`
- **Status:** `success` (retrieved directly via LangSmith API `read_run()`)
- **Timestamp (UTC):** `2026-12-30T16:03:36.384518Z` → `2026-12-30T16:03:36.926801Z`
- **LangSmith URL:** https://apac.smith.langchain.com/o/afdbdcf8-c5fe-40c2-a3bb-772830bdae23/projects/p/d6bedc08-4d5b-44bb-910b-f21c3312d327/r/8538b12d-1e00-466f-b8c9-c9f2eac9768a?trace_id=8538b12d-1e00-466f-b8c9-c9f2eac9768a&start_time=2026-12-30T16:03:36.384518

## Reproduction Command

```powershell
Set-Location "C:\Users\Sushanth\voice ai agent"
$env:PYTHONPATH = "src"
.\.venv\Scripts\python.exe -B scripts\generate_langsmith_traces.py
```
