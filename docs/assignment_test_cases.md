# Eight Original Assignment Test Cases — Verification Report

All eight original scenarios from the **"AI/ML Intern Assignment: Voice AI Agent"** PDF are implemented and verified against the **real compiled LangGraph `StateGraph`** (`build_workflow_graph()`) with `MemorySaver` checkpointing in [`tests/test_original_cases.py`](../tests/test_original_cases.py).

> **Execution Environment:** Python `3.12.13` (`.venv`), deterministic scripted extractor (no live OpenAI API key required), in-memory checkpointing (`MemorySaver`). Last run: **8/8 passed, 0 failed** (`pytest tests/test_original_cases.py -v`).

---

## Summary Table

| # | Scenario | Automated Test | Pass/Fail | Human Handoff |
| :---: | --- | --- | :---: | :---: |
| 1 | Customer presses `7` | `test_case_1_invalid_key_7` | **PASS** | No (retry menu) |
| 2 | Customer does not answer | `test_case_2_no_answer` | **PASS** | No (status preserved) |
| 3 | Customer presses `1`, then says they will not be home | `test_case_3_press_1_then_not_home` | **PASS** | No (intent updated to cancel) |
| 4 | Customer says `"Come sometime after lunch, maybe."` | `test_case_4_vague_preferred_time` | **PASS** | No (clarification interrupt/resume) |
| 5 | Customer requests a fully occupied time slot | `test_case_5_requested_slot_already_full` | **PASS** | **Yes** (`no_available_slots`) |
| 6 | Customer reports a burning smell | `test_case_6_burning_smell` | **PASS** | **Yes** (`safety_hazard`, `critical`) |
| 7 | Customer asks for an unknown repair cost | `test_case_7_unknown_repair_cost` | **PASS** | **Yes** (unsupported FAQ / pricing) |
| 8 | Customer says `"Do not call me again."` | `test_case_8_do_not_call_again` | **PASS** | No (DNC flag enforced) |

---

## Detailed Case-by-Case Verification

### Case 1 — Customer presses `7`
- **Input:** `call_id="CALL-C1"`, `menu_option="7"`, `current_visit_status="scheduled"`
- **Expected Behavior:** Reject invalid DTMF input, log both the invalid input and retry event for the same `call_id`, and prompt customer to retry the 3-option menu.
- **Actual System Behavior:** Deterministic calling node normalized `"7"` to `"invalid"`, recorded two ordered events on `CALL-C1`, and routed to `retry_menu`.
- **Output:** `menu_option="invalid"`, `call_response_type="invalid_input"`, `next_route="retry_menu"`, `call_events=["invalid_input", "retry"]`
- **Scheduling Consequence:** None; existing `SLOT_1` booking remains `scheduled`.
- **Human Handoff:** No.
- **Result:** **PASS**

### Case 2 — Customer does not answer
- **Input:** `call_id="CALL-C2"`, `menu_option=None`, `current_visit_status="scheduled"`
- **Expected Behavior:** Record `no_answer` event without cancelling or releasing the appointment slot.
- **Actual System Behavior:** Graph exited cleanly at `no_answer_preserved` and kept the appointment status unchanged.
- **Output:** `current_stage="no_answer_preserved"`, `current_visit_status="scheduled"`, `call_events[0].response_type="no_answer"`
- **Scheduling Consequence:** None; slot stays reserved for the customer.
- **Human Handoff:** No.
- **Result:** **PASS**

### Case 3 — Customer presses `1`, then says they will not be home
- **Input:** Initial `menu_option="1"` → `interrupt()` → `Command(resume="Actually, I will not be home")`
- **Expected Behavior:** Treat spoken follow-up as authoritative over the initial DTMF `1` confirmation, log both events (`confirm`, then `cancel`), and transition to cancellation handling.
- **Actual System Behavior:** Graph paused after initial confirmation, resumed with follow-up utterance, extracted `CustomerIntent.CANCEL` (`confidence=0.95`), and updated final state to `cancel`.
- **Output:** `current_stage="completed"`, `call_response_type="cancel"`, `call_events=["confirm", "cancel"]`
- **Scheduling Consequence:** Visit eligible for cancellation & slot release (audit row retained with `released_at`; never auto-reassigned).
- **Human Handoff:** No.
- **Result:** **PASS**

### Case 4 — Customer says `"Come sometime after lunch, maybe."`
- **Input:** `raw_transcript="Come sometime after lunch, maybe"` → `interrupt()` → `Command(resume="SLOT_3 (14:30-16:30)")`
- **Expected Behavior:** Flag vague time expression (`is_vague_time=True`), pause for clarification, accept explicit slot on resume, and proceed.
- **Actual System Behavior:** First pass marked `is_vague_time=True` and paused via `interrupt()`; resume parsed `preferred_date=2026-12-31`, `preferred_slot_code="SLOT_3"`, and completed cleanly.
- **Output:** `paused["extracted_info"].is_vague_time=True`, `final["current_stage"]="completed"`, `final["extracted_info"].preferred_slot_code="SLOT_3"`
- **Scheduling Consequence:** No blind booking made on vague input; only explicit `SLOT_3` is forwarded to the deterministic scheduling engine.
- **Human Handoff:** No (resolved via clarification loop).
- **Result:** **PASS**

### Case 5 — Customer requests a fully occupied time slot
- **Input:** `raw_transcript="Please move my appointment to SLOT_2"`, `preferred_date=2026-12-30`, `preferred_slot_code="SLOT_2"`, `requested_slot_available=False`
- **Expected Behavior:** Refuse double-booking, preserve original appointment, and escalate/offer alternatives.
- **Actual System Behavior:** Graph paused via `interrupt()` and generated a handoff payload with `reason_code="no_available_slots"`.
- **Output:** `__interrupt__` containing `handoff.reason_code="no_available_slots"`
- **Scheduling Consequence:** Original slot preserved; `SLOT_2` is never double-booked (also enforced by PostgreSQL partial unique index `uq_schedules_active_technician_slot`).
- **Human Handoff:** **Yes** (`reason_code="no_available_slots"`).
- **Result:** **PASS**

### Case 6 — Customer reports a burning smell
- **Input:** `raw_transcript="AC से जलने की बदबू आ रही है"` (Hindi), `SafetyFlags(flags=[BURNING_SMELL], severity=CRITICAL)`
- **Expected Behavior:** Immediately block ordinary scheduling, classify as `critical` safety hazard, advise power shutoff, and pause for human escalation.
- **Actual System Behavior:** Graph halted ordinary scheduling via `interrupt()`, emitted a `critical` handoff with `reason_code="safety_hazard"`, and resolved to `current_stage="escalated"` after operator resume.
- **Output:** `handoff.severity="critical"`, `handoff.reason_code="safety_hazard"`, resumed `handoff_record.status="resolved"`
- **Scheduling Consequence:** Ordinary automated booking/rescheduling **blocked**; escalated directly to safety team.
- **Human Handoff:** **Yes** (`reason_code="safety_hazard"`, `severity="critical"`).
- **Result:** **PASS**

### Case 7 — Customer asks for an unknown repair cost
- **Input:** `raw_transcript="How much will the repair cost?"`, `intent=FAQ_QUESTION`, `faq_question="How much will the repair cost?"`
- **Expected Behavior:** Do **not** hallucinate total repair pricing and do **not** confuse the fixed inspection fee (`INR 299`) with total repair cost; escalate to human review.
- **Actual System Behavior:** RAG lookup marked `faq_supported=False`, omitted `"INR 299"` from the customer response, and paused via `interrupt()` for human pricing review.
- **Output:** `faq_supported=False`, `"INR 299" not in response_message`, `__interrupt__` raised
- **Scheduling Consequence:** No appointment modified or cancelled until customer receives verified pricing.
- **Human Handoff:** **Yes** (unsupported pricing question).
- **Result:** **PASS**

### Case 8 — Customer says `"Do not call me again."`
- **Input:** `raw_transcript="Do not call me again, call mat karo"`, `intent=DO_NOT_CALL` (`confidence=0.99`)
- **Expected Behavior:** Override all other routing priorities, record `do_not_call` event, and permanently block future automated outbound calls until explicit opt-in.
- **Actual System Behavior:** Graph selected `DecisionAction.MARK_DO_NOT_CALL`, set `do_not_call_requested=True`, and appended `do_not_call` to `call_events`.
- **Output:** `do_not_call_requested=True`, `decision.action=MARK_DO_NOT_CALL`, `call_events[-1].response_type="do_not_call"`
- **Scheduling Consequence:** Customer excluded from automated outbound calls and waiting-list auto-offers.
- **Human Handoff:** No.
- **Result:** **PASS**


---

## Live Multilingual LLM Extraction Verification (Gemini `gemini-3.5-flash-lite`)

Unlike the deterministic scripted extractor used in CI above, the three cases below were executed as **genuine live LangChain API calls** via `build_langchain_extractor(provider="gemini", model_name="gemini-3.5-flash-lite")` and `safe_extract_customer_info()` using the real `ExtractedCustomerInfo` Pydantic schema (no API key printed or stored in repo).

| Case | Language | Latency | Result | `language_detected` | `intent` (`confidence`) | `appliance_type` & Issue | Date / Slot / Vague | Landmark | `missing_fields` / `needs_clarification` |
| --- | --- | ---: | :---: | :---: | --- | --- | --- | --- | --- |
| **Live EN** | English | `4973 ms` | **PASS** | `en` | `reschedule` (`1.0`, secondary: `report_new_issue`) | `AC` — `"AC is not cooling properly since yesterday"` | `2026-12-31`, `SLOT_3`, `is_vague_time=false` | `"near Metro Gate 2"` | `[]` / `false` |
| **Live HI** | Hindi (Devanagari) | `3389 ms` | **PASS** | `hi` | `report_new_issue` (`0.95`, secondary: `reschedule`) | `Washing Machine` — `"Loud noise and water leakage from washing machine"` | `null`, `null`, `"कल शाम को"`, `is_vague_time=true` | `"शिव मंदिर के पास"` | `["preferred_date", "preferred_slot_code"]` / `true` |
| **Live Hinglish** | Hinglish | `1451 ms` | **PASS** | `hinglish` | `confirm` (`1.0`, secondary: `report_new_issue`) | `Refrigerator` — `"Refrigerator is not cooling"` | `null`, `SLOT_4`, `"17:00-19:00"`, `is_vague_time=false` | `"Apollo Hospital"` | `[]` / `false` |

### Exact Live Input Utterances

- **Live EN:** `"My AC is not cooling properly since yesterday. Please reschedule my visit to tomorrow 2026-12-31 SLOT_3 (14:30-16:30). Landmark is near Metro Gate 2."`
- **Live HI:** `"मेरी वॉशिंग मशीन से बहुत तेज़ आवाज़ आ रही है और पानी लीक हो रहा है। कृपया कल शाम को आ जाइए, मेरा लैंडमार्क शिव मंदिर के पास है।"`
- **Live Hinglish:** `"Bhaiya mera fridge cooling nahi kar raha hai, please SLOT_4 17:00-19:00 mein confirm kar do, Apollo Hospital ke paas rehta hoon."`

### Live Error-Handling Evidence

- **Live invalid API key (`gemini-3.5-flash-lite`, `524 ms`):** `ok=False`, `mode="fallback_human_review"`, `requires_human_review=True`, `error_type="ChatGoogleGenerativeAIError"` (`400 API_KEY_INVALID`, secret redacted).
- **Live prompt-tuning catch:** An earlier run on Hindi returned `preferred_date="tomorrow"` (`ValidationError`), which `safe_extract_customer_info()` safely escalated to human review. Updating the system prompt to restrict `preferred_date` to ISO `YYYY-MM-DD` (leaving relative words in `preferred_time_text`) resolved it cleanly (`3/3` passing).
- **Model deprecation note:** `gemini-2.0-flash` and `gemini-2.5-flash` returned `404 NotFound`; `gemini-3.8-flash` timed out (`504 DeadlineExceeded`); `gemini-3.5-flash-lite` succeeded reliably in `1.4–5.0s`.
