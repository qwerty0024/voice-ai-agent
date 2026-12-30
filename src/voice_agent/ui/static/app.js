const appState = {
  route: "landing",
  currentThreadId: null,
  isRecording: false,
};

const DASH_TITLES = {
  overview: "Admin Overview",
  visits: "Visits & Bookings",
  schedules: "Technician Schedules",
  "waiting-list": "Waiting List",
  handoffs: "Human Review",
  activity: "Call History & Activity Logs",
  status: "Status & Knowledge Base",
};

const PRESETS = {
  confirm: { menu: "1", text: "" },
  "not-home": { menu: "", text: "Actually, I will not be home" },
  vague: { menu: "", text: "Come sometime after lunch, maybe" },
  slot4: { menu: "3", text: "Kal 5 to 7 pm mein shift kar do, Metro Gate 2 ke paas hai" },
  burning: { menu: "", text: "AC से जलने की बदबू आ रही है" },
  "repair-cost": { menu: "", text: "How much will the repair cost?" },
  "ac-fee": { menu: "", text: "What is the AC inspection charge?" },
  dnc: { menu: "", text: "Do not call me again, call mat karo" },
};

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

let toastTimer;
function showToast(msg, isError = false) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.toggle("is-error", isError);
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), 4200);
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    cache: "no-store",
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function lightPill(status) {
  const s = String(status || "").toLowerCase();
  if (["cancelled", "expired", "unavailable", "critical", "high", "blocked_do_not_call", "escalated_safety", "persistence_failed", "error"].includes(s)) return "pill-alert";
  if (["confirmed", "open", "active", "available", "promoted", "resolved", "completed", "success"].includes(s)) return "pill-blue";
  if (["held", "offered"].includes(s)) return "pill-navy";
  return "pill-grey";
}

function setOrbState(mode, label) {
  window.VoiceAgentOrb?.setMode(mode, label);
  const pill = document.getElementById("sim-orb-state");
  if (pill) {
    pill.textContent = label || mode;
    pill.classList.toggle("is-error", mode === "error");
  }
}

function navigate(route) {
  const valid = ["landing", "simulator", ...Object.keys(DASH_TITLES)];
  const target = valid.includes(route) ? route : "landing";
  appState.route = target;
  window.location.hash = target;

  // Toggle mobile sidebar closed on nav
  document.getElementById("sidebar")?.classList.remove("is-mobile-open");

  const expLanding = document.getElementById("exp-landing");
  const expDash = document.getElementById("exp-dashboard");
  const expSim = document.getElementById("exp-simulator");

  expLanding.classList.toggle("is-active", target === "landing");
  expSim.classList.toggle("is-active", target === "simulator");
  expDash.classList.toggle("is-active", target in DASH_TITLES);

  if (target in DASH_TITLES) {
    document.getElementById("dash-title").textContent = DASH_TITLES[target];
    document.querySelectorAll(".sb-item").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.nav === target);
    });
    document.querySelectorAll(".dash-page").forEach((page) => {
      page.classList.toggle("is-active", page.id === `page-${target}`);
    });
  }

  window.scrollTo(0, 0);
  setTimeout(() => window.VoiceAgentOrb?.redraw(), 30);

  if (target === "overview") loadOverview();
  if (target === "simulator") loadVisitsForSelect();
  if (target === "visits") loadVisits();
  if (target === "schedules") loadSchedules();
  if (target === "waiting-list") loadWaitingList();
  if (target === "handoffs") loadHandoffs();
  if (target === "activity") loadActivityLogs();
  if (target === "status") loadStatusAndKB();
  if (target !== "overview" && target !== "activity" && target !== "status") refreshGlobalStatusBadge();
}

function formatDataModeBadge(dataMode) {
  switch (dataMode) {
    case "live_postgres_mongo":
      return { label: "Live PostgreSQL + MongoDB", cls: "pill pill-blue" };
    case "live_postgres_only":
      return { label: "Live PostgreSQL (Mongo Fallback)", cls: "pill pill-blue" };
    case "in_memory_fallback":
      return { label: "In-Memory Fallback", cls: "pill pill-alert" };
    case "in_memory_mock":
      return { label: "Demo / In-Memory Mode", cls: "pill pill-grey" };
    default:
      return { label: dataMode ? String(dataMode) : "Status Unavailable", cls: "pill pill-grey" };
  }
}

function updateGlobalModeBadge(statusPayload) {
  const pill = document.getElementById("global-mode-pill");
  if (!pill) return;
  const { label, cls } = formatDataModeBadge(statusPayload?.data_mode);
  pill.textContent = label;
  pill.className = cls;
  pill.title = statusPayload?.repository_selected
    ? `Repository: ${statusPayload.repository_selected} (${statusPayload.data_mode})`
    : `Data mode: ${statusPayload?.data_mode || "unknown"}`;
}

async function refreshGlobalStatusBadge() {
  try {
    const st = await api("/api/status");
    updateGlobalModeBadge(st);
  } catch {
    updateGlobalModeBadge({ data_mode: null });
  }
}

async function loadOverview() {
  try {
    const [data, sched] = await Promise.all([api("/api/overview"), api("/api/schedules")]);
    updateGlobalModeBadge(data.integration);
    const c = data.counts;
    document.getElementById("dash-date-pill").textContent = data.service_date;

    const badge = document.getElementById("badge-handoffs");
    badge.textContent = String(c.open_handoffs);
    badge.hidden = c.open_handoffs === 0;

    document.getElementById("overview-kpis").innerHTML = [
      ["Daily Capacity", c.total_capacity, "3 technicians × 4 slots", "is-blue"],
      ["Booked / Held", `${c.booked_slots} / ${c.held_slots}`, `${c.open_slots} open slot(s)`, ""],
      ["Confirmed Visits", c.confirmed_visits, `${c.cancelled_visits} cancelled (audit kept)`, ""],
      ["Waiting List", c.waiting_total, `${c.waiting_offered} held offer(s)`, ""],
      ["Open Handoffs", c.open_handoffs, `${c.do_not_call_count} do-not-call flagged`, c.open_handoffs > 0 ? "is-alert" : ""],
      ["Simulated Calls", c.total_calls_simulated, `${c.total_call_events} recorded event(s)`, ""],
    ]
      .map(
        ([label, val, sub, cls]) => `
        <div class="kpi-card ${cls}">
          <div class="kpi-label">${esc(label)}</div>
          <div class="kpi-val">${esc(val)}</div>
          <div class="kpi-sub">${esc(sub)}</div>
        </div>`
      )
      .join("");

    // Clean SVG/CSS slot utilization chart
    document.getElementById("overview-util-chart").innerHTML = sched.technicians
      .map((t) => {
        const slots = sched.grid[t.technician_id] || [];
        const used = slots.filter((s) => s.status !== "OPEN").length;
        const pct = Math.round((used / Math.max(slots.length, 1)) * 100);
        return `
          <div class="util-row">
            <div class="util-meta"><span>${esc(t.full_name)} <span class="mono s-muted">${esc(t.technician_id)}</span></span><span>${used}/${slots.length} slots (${pct}%)</span></div>
            <div class="util-track"><div class="util-fill" style="width:${pct}%"></div></div>
          </div>`;
      })
      .join("");

    const decBox = document.getElementById("overview-decisions");
    decBox.innerHTML = data.recent_decisions.length
      ? data.recent_decisions
          .map((d) => `<div class="log-item"><span class="pill ${lightPill(d.action)}">${esc(d.action)}</span> ${esc(d.reason)}</div>`)
          .join("")
      : `<p class="empty-light">No decisions recorded yet. Launch the Voice Simulator or act on a visit.</p>`;
  } catch (err) {
    showToast(err.message, true);
  }
}

async function loadVisitsForSelect() {
  const data = await api("/api/visits");
  const sel = document.getElementById("sim-visit");
  const prev = sel.value;
  sel.innerHTML = data.visits
    .map(
      (v) =>
        `<option value="${esc(v.visit_id)}">${esc(v.visit_id)} · ${esc(v.customer_name)} (${esc(v.appliance_type)}, ${esc(v.slot_code)})${v.do_not_call ? " [DNC]" : ""}</option>`
    )
    .join("");
  if (prev) sel.value = prev;
}

function renderCallResult(res) {
  const stage = res.current_stage || res.status || "idle";
  const stagePill = document.getElementById("sim-stage-pill");
  stagePill.textContent = stage;
  document.getElementById("sim-llm-mode").textContent = `LLM: ${res.llm_mode || "demo"}`;

  const isErrorOrHazard =
    res.requires_human_handoff ||
    res.status === "persistence_failed" ||
    (res.safety_flags && res.safety_flags.has_safety_risk);
  if (isErrorOrHazard) {
    setOrbState("error", "Alert · Human Review");
    stagePill.className = "pill pill-dark-alert";
  } else if (res.status === "paused") {
    setOrbState("speaking", "Speaking · Awaiting Reply");
    stagePill.className = "pill pill-dark-blue";
  } else {
    setOrbState("idle", "Idle · Call Saved");
    stagePill.className = "pill pill-dark-blue";
  }

  const turns = res.transcript_turns || [];
  document.getElementById("sim-transcript").innerHTML = turns.length
    ? turns
        .map(
          (t) => `
          <div class="turn speaker-${esc(t.speaker)}">
            <div class="turn-meta">${esc(t.speaker)} · ${esc(t.language || "en")}</div>
            <p class="turn-text">${esc(t.text)}</p>
          </div>`
        )
        .join("")
    : `<p class="empty-dark">No transcript turns recorded.</p>`;

  const detailsObj = {
    status: res.status,
    call_id: res.call_id,
    call_response_type: res.call_response_type,
    language_detected: res.language_detected,
    do_not_call_requested: res.do_not_call_requested,
    decision: res.decision,
    extracted_info: res.extracted_info,
    safety_flags: res.safety_flags,
    alternatives: res.alternatives,
    persistence_ok: res.persistence_ok,
    persistence_error: res.persistence_error,
  };
  document.getElementById("sim-details").textContent = JSON.stringify(detailsObj, null, 2);

  const events = res.call_events || [];
  const auditLines = [
    ...events.map((e) => `[event #${e.sequence_no}] ${e.response_type} (option=${e.menu_option ?? "none"})`),
    ...(res.audit_log || []),
  ];
  document.getElementById("sim-event-count").textContent = `${events.length} event(s) · ${auditLines.length} log(s)`;
  document.getElementById("sim-audit").innerHTML = auditLines.length
    ? auditLines.map((line) => `<div class="turn"><p class="turn-text" style="font-size:0.76rem">${esc(line)}</p></div>`).join("")
    : `<p class="empty-dark">No audit events recorded.</p>`;

  const resumeBox = document.getElementById("sim-resume-box");
  if (res.status === "paused" && res.interrupt) {
    appState.currentThreadId = res.thread_id;
    resumeBox.hidden = false;
    resumeBox.classList.toggle("is-alert", res.interrupt.type === "human_handoff");
    document.getElementById("sim-resume-title").textContent =
      res.interrupt.type === "human_handoff" ? "Paused: Human Handoff Review" : "Paused: Multi-Turn Follow-up";
    document.getElementById("sim-resume-prompt").textContent =
      res.interrupt.prompt || (res.interrupt.handoff && res.interrupt.handoff.summary) || "Provide input to resume.";
    document.getElementById("sim-resume-input").focus();
  } else {
    appState.currentThreadId = null;
    resumeBox.hidden = true;
  }
}

async function handleStartCall() {
  const visit_id = document.getElementById("sim-visit").value;
  const menu_option = document.getElementById("sim-menu").value;
  const raw_transcript = document.getElementById("sim-text").value.trim();
  if (!visit_id) return;
  setOrbState("processing", "Processing · LangGraph");
  try {
    const res = await api("/api/call/start", {
      method: "POST",
      body: JSON.stringify({ visit_id, menu_option, raw_transcript }),
    });
    renderCallResult(res);
    showToast(`Call ${res.call_id}: ${res.status}`, res.status === "persistence_failed");
  } catch (err) {
    setOrbState("error", "Error");
    showToast(err.message, true);
  }
}

async function handleResumeCall() {
  if (!appState.currentThreadId) return;
  const val = document.getElementById("sim-resume-input").value.trim();
  if (!val) return showToast("Enter a reply to resume.", true);
  setOrbState("processing", "Processing · Resuming");
  try {
    const res = await api("/api/call/resume", {
      method: "POST",
      body: JSON.stringify({ thread_id: appState.currentThreadId, resume_value: val }),
    });
    document.getElementById("sim-resume-input").value = "";
    renderCallResult(res);
    showToast(`Resumed: ${res.status}`);
  } catch (err) {
    setOrbState("error", "Error");
    showToast(err.message, true);
  }
}

async function loadVisits() {
  const data = await api("/api/visits");
  const q = document.getElementById("visits-search").value.trim().toLowerCase();
  const sf = document.getElementById("visits-status-filter").value;
  const filtered = data.visits.filter((v) => {
    if (sf && v.visit_status !== sf) return false;
    if (!q) return true;
    return `${v.visit_id} ${v.customer_name} ${v.appliance_type} ${v.service_zone} ${v.technician_id}`.toLowerCase().includes(q);
  });

  document.getElementById("visits-tbody").innerHTML = filtered.length
    ? filtered
        .map(
          (v) => `
      <tr>
        <td class="mono">${esc(v.visit_id)}</td>
        <td><strong>${esc(v.customer_name)}</strong>${v.do_not_call ? ` <span class="pill pill-alert">DNC</span>` : ""}<br><span class="s-muted">${esc(v.preferred_language)} · ${esc(v.phone_number)}</span></td>
        <td>${esc(v.appliance_type)}<br><span class="s-muted">${esc(v.service_zone)}</span></td>
        <td>${esc(v.technician_name)}<br><span class="mono s-muted">${esc(v.scheduled_date)} · ${esc(v.slot_code)}</span></td>
        <td><span class="pill ${lightPill(v.visit_status)}">${esc(v.visit_status)}</span></td>
        <td>
          <div class="actions-cell">
            <button class="btn btn-light-ghost btn-sm" data-vact="confirm" data-vid="${esc(v.visit_id)}">Confirm</button>
            <button class="btn btn-light-ghost btn-sm" data-vact="reschedule" data-vid="${esc(v.visit_id)}">→ SLOT_4</button>
            <button class="btn btn-alert btn-sm" data-vact="cancel" data-vid="${esc(v.visit_id)}">Cancel</button>
            <button class="btn btn-light-ghost btn-sm" data-vact="do_not_call" data-vid="${esc(v.visit_id)}">DNC</button>
          </div>
        </td>
      </tr>`
        )
        .join("")
    : `<tr><td colspan="6" class="empty-light">No visits match your filter.</td></tr>`;

  document.getElementById("schedule-audit-tbody").innerHTML = data.schedule_audit
    .map(
      (s) => `
      <tr>
        <td class="mono">${esc(s.schedule_id)}</td>
        <td class="mono">${esc(s.technician_id)}</td>
        <td class="mono">${esc(s.scheduled_date)} · ${esc(s.slot_code)}</td>
        <td class="mono">${esc(s.visit_id)}</td>
        <td><span class="pill ${lightPill(s.schedule_status)}">${esc(s.schedule_status)}</span></td>
        <td class="mono s-muted">${esc(s.released_at || "—")}</td>
      </tr>`
    )
    .join("");
}

async function loadSchedules() {
  const appliance = document.getElementById("sched-appliance").value;
  const zone = document.getElementById("sched-zone").value;
  const qs = new URLSearchParams();
  if (appliance) qs.set("appliance", appliance);
  if (zone) qs.set("zone", zone);
  const data = await api(`/api/schedules?${qs.toString()}`);

  document.getElementById("schedules-grid").innerHTML = data.technicians
    .map((t) => {
      const slots = data.grid[t.technician_id] || [];
      return `
      <article class="s-card">
        <div class="s-card-head">
          <h2>${esc(t.full_name)}</h2>
          <span class="mono s-muted">${esc(t.technician_id)}</span>
        </div>
        <p class="s-muted">${esc(t.skills.join(", "))} · Zones: ${esc(t.service_zones.join(", "))}</p>
        ${slots
          .map(
            (s) => `
          <div class="slot-tile ${s.status === "OPEN" ? "is-open" : s.status === "HELD" ? "is-held" : ""}">
            <div class="slot-head">
              <strong class="mono">${esc(s.slot_code)} · ${esc(s.time_window)}</strong>
              <span class="pill ${lightPill(s.status)}">${esc(s.status)}</span>
            </div>
            <div class="s-muted">${
              s.status === "OPEN"
                ? "Available for matching skill & zone"
                : `${esc(s.visit_id)} · ${esc(s.customer_name)} (${esc(s.appliance_type)}, ${esc(s.service_zone)})`
            }</div>
          </div>`
          )
          .join("")}
      </article>`;
    })
    .join("");

  document.getElementById("open-slots-count").textContent = `${data.available_slots.length} open`;
  document.getElementById("open-slots-list").innerHTML = data.available_slots.length
    ? data.available_slots
        .map((s) => `<span class="pill pill-blue">${esc(s.technician_id)} · ${esc(s.slot_code)} (${esc(s.time_window)})</span>`)
        .join("")
    : `<p class="empty-light">No open slots match the selected appliance and zone.</p>`;
}

async function loadWaitingList() {
  const data = await api("/api/waiting-list");
  document.getElementById("waiting-tbody").innerHTML = data.entries.length
    ? data.entries
        .map(
          (w) => `
      <tr>
        <td class="mono">${esc(w.waiting_id)}</td>
        <td><strong>${esc(w.customer_name)}</strong>${w.do_not_call ? ` <span class="pill pill-alert">DNC</span>` : ""}</td>
        <td><span class="pill ${w.priority === "urgent" ? "pill-navy" : "pill-grey"}">${esc(w.priority)}</span></td>
        <td>${esc(w.appliance_type)}<br><span class="s-muted">${esc(w.service_zone)}</span></td>
        <td><span class="pill ${lightPill(w.waiting_status)}">${esc(w.waiting_status)}</span></td>
        <td class="mono s-muted">${
          w.offered_slot_code
            ? `${esc(w.offered_technician_id)} ${esc(w.offered_slot_code)}<br>${esc((w.offer_expires_at || "").slice(11, 19))} UTC`
            : "—"
        }</td>
        <td>
          <div class="actions-cell">
            ${
              w.waiting_status === "offered"
                ? `<button class="btn btn-primary btn-sm" data-wlact="accept" data-wid="${esc(w.waiting_id)}">Accept</button>
                   <button class="btn btn-alert btn-sm" data-wlact="decline" data-wid="${esc(w.waiting_id)}">Decline</button>`
                : `<span class="s-muted">—</span>`
            }
          </div>
        </td>
      </tr>`
        )
        .join("")
    : `<tr><td colspan="7" class="empty-light">Waiting list is empty.</td></tr>`;
}

async function loadHandoffs() {
  const data = await api("/api/handoffs");
  const filter = document.getElementById("handoff-status-filter").value;
  const rows = data.handoffs.filter((h) => !filter || h.status === filter);
  const el = document.getElementById("handoffs-list");
  if (!rows.length) {
    el.innerHTML = `<article class="s-card"><p class="empty-light">No human handoffs match this filter. Trigger a burning smell, unknown repair cost, or unclear input in the Voice Simulator.</p></article>`;
    return;
  }
  el.innerHTML = rows
    .map(
      (h) => `
    <article class="s-card">
      <div class="s-card-head">
        <h2>${esc(h.handoff_id)} · ${esc(h.reason_code)}</h2>
        <div class="actions-cell">
          <span class="pill ${lightPill(h.severity)}">${esc(h.severity)}</span>
          <span class="pill ${lightPill(h.status)}">${esc(h.status)}</span>
        </div>
      </div>
      <p class="s-muted">Call <code class="mono">${esc(h.call_id)}</code> · Visit <code class="mono">${esc(h.visit_id)}</code> · Queue: <strong>${esc(h.assigned_queue)}</strong></p>
      <p style="margin:8px 0;font-size:0.9rem">${esc(h.summary)}</p>
      ${
        h.status === "open"
          ? `<div class="inline-form">
               <input id="ho-note-${esc(h.handoff_id)}" class="light-input" type="text" placeholder="Resolution note…" aria-label="Resolution note for ${esc(h.handoff_id)}" />
               <button class="btn btn-primary btn-sm" data-resolve="${esc(h.handoff_id)}">Mark Resolved</button>
             </div>`
          : `<p class="s-muted">Resolved: ${esc(h.resolution_notes || "Done")}</p>`
      }
    </article>`
    )
    .join("");
}

function langsmithBadgeClass(status) {
  if (status === "verified" || status === "enabled") return "pill-blue";
  if (status === "error") return "pill-alert";
  return "pill-grey";
}

function renderActivityTracingHeader(langsmith) {
  const pill = document.getElementById("activity-trace-pill");
  const lead = document.getElementById("activity-lead");
  if (!langsmith) return;
  if (pill) {
    pill.textContent = `${langsmith.trace_mode} · ${langsmith.status}`;
    pill.className = `pill ${langsmithBadgeClass(langsmith.status)}`;
    pill.title = langsmith.detail || "";
  }
  if (lead) {
    lead.textContent = `Unified chronological activity log from decisions and workflow traces. LangSmith (${langsmith.status}): ${langsmith.detail}`;
  }
}

async function loadActivityLogs() {
  const [ov, st] = await Promise.all([api("/api/overview"), api("/api/status")]);
  updateGlobalModeBadge(st);
  renderActivityTracingHeader(st.langsmith);
  document.getElementById("activity-decisions").innerHTML = ov.recent_decisions.length
    ? ov.recent_decisions
        .map((d) => `<div class="log-item"><span class="pill ${lightPill(d.action)}">${esc(d.action)}</span> ${esc(d.reason)}</div>`)
        .join("")
    : `<p class="empty-light">No decisions recorded yet.</p>`;

  document.getElementById("trace-log-list").innerHTML = st.trace_log.length
    ? st.trace_log
        .map(
          (t) =>
            `<div class="log-item"><span class="pill ${lightPill(t.status)}">${esc(t.status)}</span> <strong>${esc(t.run_name)}</strong> · <span class="s-muted">${esc(t.trace_mode)}</span>${t.error_type ? ` (${esc(t.error_type)})` : ""}</div>`
        )
        .join("")
    : `<p class="empty-light">No calls traced yet.</p>`;
}

async function loadStatusAndKB() {
  const [st, faq] = await Promise.all([api("/api/status"), api("/api/faq")]);
  updateGlobalModeBadge(st);
  document.getElementById("services-grid").innerHTML = st.services
    .map(
      (s) => `
    <article class="s-card">
      <div class="s-card-head">
        <h2>${esc(s.name)}</h2>
        <span class="pill ${lightPill(s.status)}">${esc(s.status)}</span>
      </div>
      <p class="s-muted">${esc(s.detail)}</p>
      <p class="s-muted mono" style="margin-top:8px;font-size:0.75rem">${esc(s.mode)}</p>
    </article>`
    )
    .join("");

  document.getElementById("faq-kb-list").innerHTML = faq.entries
    .map((e) => `<div class="log-item"><strong>${esc(e.id)} (${esc(e.category)})</strong>: ${esc(e.question)}</div>`)
    .join("");

  document.getElementById("schema-summary").innerHTML =
    `<strong>PostgreSQL Tables:</strong> ${esc(st.schema_summary.postgres_tables.join(" · "))}<br><br>` +
    `<strong>MongoDB Collections:</strong> ${esc(st.schema_summary.mongodb_collections.join(", "))}`;

  const attr = st.orb_attribution;
  document.getElementById("orb-attribution").innerHTML =
    `3D visual inspired by <strong>${esc(attr.reference)}</strong> (${esc(attr.license)}) on <a href="${esc(attr.url)}" target="_blank" rel="noopener noreferrer" style="color:var(--brand-electric)">Spline Community</a>. ${esc(attr.implementation)}`;
}

function setupPushToTalk() {
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  const pill = document.getElementById("ptt-availability-pill");
  const btn = document.getElementById("btn-ptt");

  if (!SpeechRec) {
    pill.textContent = "Text-only mode (Web Speech unavailable)";
    btn.disabled = true;
    btn.title = "Browser Web Speech API is unavailable here; text input works fully.";
    return;
  }

  pill.textContent = "Text + Web Speech PTT (optional)";
  pill.className = "pill pill-dark-blue";
  const rec = new SpeechRec();
  rec.lang = "en-IN";
  rec.interimResults = false;
  rec.maxAlternatives = 1;

  rec.onresult = (ev) => {
    const transcript = ev.results?.[0]?.[0]?.transcript || "";
    document.getElementById("sim-text").value = transcript;
    showToast("Captured speech transcript. Click Send Call.");
  };
  rec.onerror = () => {
    setOrbState("error", "Mic Unavailable");
    showToast("Speech capture unavailable; continuing in text mode.", true);
  };
  rec.onend = () => {
    appState.isRecording = false;
    btn.classList.remove("is-recording");
    btn.setAttribute("aria-pressed", "false");
    btn.textContent = "🎙 Push to Talk";
    if (document.getElementById("sim-orb-state")?.textContent?.includes("Listening")) {
      setOrbState("idle", "Idle");
    }
  };

  btn.addEventListener("click", () => {
    if (appState.isRecording) {
      rec.stop();
    } else {
      appState.isRecording = true;
      btn.classList.add("is-recording");
      btn.setAttribute("aria-pressed", "true");
      btn.textContent = "■ Stop";
      setOrbState("listening", "Listening…");
      rec.start();
    }
  });
}

// Global event wiring
document.addEventListener("click", async (ev) => {
  const navBtn = ev.target.closest("[data-nav]");
  if (navBtn) {
    ev.preventDefault();
    return navigate(navBtn.dataset.nav);
  }

  const preset = ev.target.closest("[data-preset]");
  if (preset) {
    const p = PRESETS[preset.dataset.preset];
    document.getElementById("sim-menu").value = p.menu;
    document.getElementById("sim-text").value = p.text;
    return;
  }

  const vact = ev.target.closest("[data-vact]");
  if (vact) {
    try {
      const action = vact.dataset.vact;
      const payload = { visit_id: vact.dataset.vid, action };
      if (action === "reschedule") payload.preferred_slot_code = "SLOT_4";
      const res = await api("/api/visits/action", { method: "POST", body: JSON.stringify(payload) });
      showToast(res.decision?.reason || res.reason || "Updated.");
      loadVisits();
      loadOverview();
    } catch (err) {
      showToast(err.message, true);
    }
    return;
  }

  const wlact = ev.target.closest("[data-wlact]");
  if (wlact) {
    try {
      const res = await api("/api/waiting-list/action", {
        method: "POST",
        body: JSON.stringify({ waiting_id: wlact.dataset.wid, action: wlact.dataset.wlact }),
      });
      showToast(res.decision?.reason || "Updated.");
      loadWaitingList();
      loadOverview();
    } catch (err) {
      showToast(err.message, true);
    }
    return;
  }

  const resolveBtn = ev.target.closest("[data-resolve]");
  if (resolveBtn) {
    const id = resolveBtn.dataset.resolve;
    const note = document.getElementById(`ho-note-${id}`)?.value || "Reviewed by operator.";
    try {
      await api("/api/handoffs/resolve", {
        method: "POST",
        body: JSON.stringify({ handoff_id: id, status: "resolved", resolution_notes: note }),
      });
      showToast(`Handoff ${id} marked resolved.`);
      loadHandoffs();
      loadOverview();
    } catch (err) {
      showToast(err.message, true);
    }
  }
});

// Sidebar collapse & mobile drawer
document.getElementById("btn-sb-toggle").addEventListener("click", () => {
  const sb = document.getElementById("sidebar");
  const collapsed = sb.classList.toggle("is-collapsed");
  const btn = document.getElementById("btn-sb-toggle");
  btn.textContent = collapsed ? "›" : "‹";
  btn.setAttribute("aria-expanded", String(!collapsed));
});
document.getElementById("btn-mobile-menu").addEventListener("click", () => {
  document.getElementById("sidebar").classList.toggle("is-mobile-open");
});

// Simulator controls
document.getElementById("btn-sim-start").addEventListener("click", handleStartCall);
document.getElementById("btn-sim-resume").addEventListener("click", handleResumeCall);
document.getElementById("sim-text").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter") handleStartCall();
});
document.getElementById("btn-reset").addEventListener("click", async () => {
  await api("/api/reset", { method: "POST" });
  appState.currentThreadId = null;
  document.getElementById("sim-resume-box").hidden = true;
  setOrbState("idle", "AI Core · Idle");
  showToast("Mock workspace reset to Phase 1 seed data.");
  navigate(appState.route);
});

// Filters & actions
document.getElementById("visits-search").addEventListener("input", loadVisits);
document.getElementById("visits-status-filter").addEventListener("change", loadVisits);
document.getElementById("sched-appliance").addEventListener("change", loadSchedules);
document.getElementById("sched-zone").addEventListener("change", loadSchedules);
document.getElementById("handoff-status-filter").addEventListener("change", loadHandoffs);
document.getElementById("btn-wl-process").addEventListener("click", async () => {
  const res = await api("/api/waiting-list/process", { method: "POST", body: JSON.stringify({}) });
  showToast(`Processed ${res.results.length} waiting-list entries.`);
  loadWaitingList();
  loadOverview();
});
document.getElementById("btn-wl-expire").addEventListener("click", async () => {
  const res = await api("/api/waiting-list/expire", { method: "POST", body: JSON.stringify({}) });
  showToast(`Expired ${res.expired_count} stale offer(s) and preserved audit history.`);
  loadWaitingList();
  loadOverview();
});
document.getElementById("btn-faq-ask").addEventListener("click", async () => {
  const query = document.getElementById("faq-input").value.trim();
  const language = document.getElementById("faq-lang").value;
  if (!query) return;
  const res = await api("/api/faq/query", { method: "POST", body: JSON.stringify({ query, language }) });
  const box = document.getElementById("faq-answer");
  box.hidden = false;
  box.className = `faq-box ${res.supported ? "" : "is-alert"}`;
  box.innerHTML = res.supported
    ? `<span class="pill pill-blue">Supported</span><p style="margin:6px 0 0">${esc(res.answer)}</p>`
    : `<span class="pill pill-alert">Escalated</span><p style="margin:6px 0 0">${esc(res.unknown_repair_cost ? "Exact total repair cost is unknown before inspection — will not confuse with inspection fee." : "Unsupported by KB — escalates to human review.")}</p>`;
});

window.addEventListener("hashchange", () => {
  const h = window.location.hash.replace("#", "") || "landing";
  if (["features", "workflow", "safety"].includes(h)) return;
  if (h !== appState.route) navigate(h);
});

setupPushToTalk();
refreshGlobalStatusBadge();
navigate(window.location.hash.replace("#", "") || "landing");
