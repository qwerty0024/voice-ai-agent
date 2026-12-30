# Voice AI Agent — One-Page Integration Design

End-to-end architecture connecting **APIs & future telephony webhooks**, **LangGraph orchestration**, **PostgreSQL (source of truth)**, **MongoDB (conversation & audit store)**, **LangSmith APAC tracing**, and **failure / rollback handling**.

```mermaid
flowchart TB
    subgraph Channels["Channels & Inbound Entry"]
        UI["Web Console (HTML/JS + WebGL Orb)\n#landing | Dashboard | #simulator"]
        TEL["Future Telephony Adapter\n(Twilio / Exotel Webhook)\nNOT YET CONNECTED"]
    end

    subgraph API["HTTP Application Layer (src/voice_agent/ui/server.py)"]
        ROUTES["16 JSON REST Routes\nGET /api/overview, /visits, /schedules, /waiting-list,\n/handoffs, /status, /kb, /activity\nPOST /api/call/start, /call/resume, /visits/cancel,\n/visits/reschedule, /waiting-list/process, /accept,\n/expire, /handoffs/resolve, /reset"]
    end

    subgraph Pipeline["Integration Layer (src/voice_agent/integration/pipeline.py)"]
        PIPE["VoiceAgentSystemPipeline\n(idempotent call_id / visit_id coordination)"]
    end

    subgraph Graph["Coordinated LangGraph StateGraph (workflow/graph.py)"]
        CALL["Calling Node (deterministic)\nMenu 1=Confirm | 2=Cancel | 3=Reschedule\nInvalid key retry & no_answer preserve"]
        UNDERSTAND["Detail Collection (LangChain + Pydantic)\nEN / HI / Hinglish / Mixed\nChatOpenAI.with_structured_output\n(Demo fallback when OPENAI_API_KEY unset)"]
        SAFETY["Safety & Policy Guard (policies.py)\n1. do_not_call (highest priority)\n2. burning smell / hazard -> block booking\n3. vague time / missing info -> interrupt"]
        RAG["Grounded FAQ / RAG (rag/knowledge_base.py)\nfaq_kb.json (7 verified FAQs)\nSeparates INR 299 inspection fee\nfrom unknown total repair cost"]
        SCHED["SchedulingEngine (scheduling/engine.py)\n4 slots/tech | Skill & zone match\nOffer holds (30m TTL) | Transactional move"]
        HO["Human Handoff Interrupt\ninterrupt() -> Operator Review\nCommand(resume=...)"]
    end

    subgraph PG["PostgreSQL 16 (Authoritative Bookings)"]
        T_CUST[("customers\n(do_not_call flag)")]
        T_TECH[("technicians\n(skills[], zones[], 4 slots)")]
        T_VIS[("visits\n(status lifecycle)")]
        T_SCH[("schedules\nuq_schedules_active_technician_slot\n(prevents double booking)")]
        T_WAIT[("waiting_list\n(offered/promoted/expired)")]
        T_RESP[("call_responses\n(multi-event per call_id)")]
        T_CP[("checkpoints / blobs / writes\n(LangGraph PostgresSaver)")]
    end

    subgraph MG["MongoDB 7 (Strict $jsonSchema Logs)"]
        C_TR[("transcripts\n(multilingual turns)")]
        C_EX[("extracted_details\n(Pydantic JSON + model)")]
        C_DL[("decision_logs\n(action + 1-line reason)")]
        C_HO[("human_handoffs\n(open / in_review / resolved)")]
    end

    subgraph OBS["Observability (observability.py)"]
        LS["LangSmith APAC\nhttps://apac.api.smith.langchain.com\nProject: voice-ai-agent\n(Local structured log fallback)"]
    end

    UI --> ROUTES
    TEL -. "Planned POST /webhooks/voice/status\n& /webhooks/voice/dtmf" .-> ROUTES
    ROUTES --> PIPE
    PIPE --> CALL
    CALL --> UNDERSTAND
    UNDERSTAND --> SAFETY
    SAFETY -- "FAQ" --> RAG
    SAFETY -- "Urgent / Unclear / Full Slot" --> HO
    SAFETY -- "Valid Action" --> SCHED
    RAG -- "Unsupported / Unknown Cost" --> HO
    SCHED -- "Slot Full / Conflict" --> HO

    PIPE --> T_RESP
    SCHED <--> T_SCH
    SCHED <--> T_VIS
    SCHED <--> T_WAIT
    SCHED --> T_TECH
    SAFETY --> T_CUST

    PIPE --> C_TR
    PIPE --> C_EX
    SCHED --> C_DL
    HO --> C_HO

    Graph -. "Run traces (success & error)" .-> LS
```

## API & Webhook Surface

| Surface | Path / Method | Responsibility | Status |
| --- | --- | --- | :---: |
| **Read APIs** | `GET /api/overview`, `/visits`, `/schedules`, `/waiting-list`, `/handoffs`, `/status`, `/kb`, `/activity` | Serve KPIs, technician grids, audit ledger, KB, and honest service health | **Live** |
| **Call APIs** | `POST /api/call/start`, `/api/call/resume` | Start/resume LangGraph calls (`interrupt` / `Command(resume=...)`) | **Live** |
| **Scheduling APIs** | `POST /api/visits/cancel`, `/visits/reschedule`, `/waiting-list/process`, `/accept`, `/expire` | Deterministic cancellation release, atomic reschedule, offer holds & TTL expiry | **Live** |
| **Review API** | `POST /api/handoffs/resolve`, `POST /api/reset` | Close human handoffs with notes; reset demo state | **Live** |
| **Telephony Webhooks** | `POST /webhooks/voice/dtmf`, `/webhooks/voice/transcript`, `/webhooks/voice/status` | Future Twilio/Exotel callbacks mapped into `VoiceAgentSystemPipeline` | *Planned* |

## Failure Handling & Safety Guarantees

1. **Double-booking conflict (`UniqueViolation` 23505):** Blocked by partial unique index `uq_schedules_active_technician_slot`; scheduling transaction rolls back immediately without partial writes, leaving the original visit untouched.
2. **Failed reschedule:** Runs inside an explicit PostgreSQL transaction (`reschedule_visit_tx`); any constraint or availability failure rolls back and offers alternative open slots or human review.
3. **LLM / workflow exception:** Caught at the pipeline boundary, logged to LangSmith APAC (and local structured logs), preserves `call_id` / `customer_id` / `visit_id`, and escalates safely to `human_handoffs` instead of silently dropping the call.
4. **Waiting-list action validation:** `pipeline.py` accepts **only** `"accept"` or `"decline"`; invalid, empty, or unexpected values are rejected (never defaulted to acceptance).
5. **Malformed MongoDB document:** Rejected at database layer with `WriteError code=121` (`validationLevel: "strict"`).
6. **Unavailable external services:** Missing `OPENAI_API_KEY` falls back cleanly to the clearly labeled deterministic demo extractor (`demo_deterministic`); missing DB connections fail loudly on persistence checks while keeping the in-memory UI demo operable.
7. **Safety hazards & Do-Not-Call:** `do_not_call` overrides all routing and persists in `customers.do_not_call`; urgent safety flags (`burning smell`, `smoke`, `spark`, `gas leak`) block ordinary scheduling and immediately create a `critical` `human_handoff`.
