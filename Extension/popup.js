const SERVER = "http://127.0.0.1:8099";
const OOB_NO_HIT_NOTE = "No callback ≠ not vulnerable: the target's outbound network (egress firewall, proxy, internal-only DNS) may block the callback.";

const $ = (id) => document.getElementById(id);
let tabId = null;

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  return tab;
}

function send(msg) {
  return new Promise((resolve) => chrome.runtime.sendMessage(msg, resolve));
}

async function checkServer() {
  try {
    const r = await fetch(`${SERVER}/health`, { method: "GET" });
    const j = await r.json();
    if (j.status === "ok") {
      $("serverDot").textContent = "● server connected";
      $("serverDot").style.color = "#059669";
      $("hint").style.display = "none";
      return true;
    }
  } catch (_) { /* not running */ }
  $("serverDot").textContent = "● server offline";
  $("serverDot").style.color = "#dc2626";
  $("hint").style.display = "block";
  return false;
}

function setCapturing(on, count) {
  $("capDot").className = "dot " + (on ? "live" : "idle");
  $("capText").textContent = on ? "Capturing…" : "Idle — ready to capture.";
  $("capCount").textContent = on && count ? `(${count} requests)` : "";
  $("startBtn").style.display = on ? "none" : "inline-block";
  $("completeBtn").disabled = !on;
  $("cancelBtn").style.display = on ? "inline-block" : "none";
}

let lastReport = null;


// Run date/time + duration from the server's stats (2026-12-07). Same helper in popup.js and results.js.
function scanTimeText(s) {
  if (!s || s.duration_seconds == null) return "";
  const d = Math.round(s.duration_seconds), m = Math.floor(d / 60), sec = String(d % 60).padStart(2, "0");
  const start = s.started_at ? new Date(s.started_at).toLocaleString() : "?";
  return `scanned ${start} · took ${m}m${sec}s`;
}
function renderResults(data) {
  lastReport = data;
  const s = data.stats || {};
  $("summary").style.display = "block";
  $("reportRow").style.display = "flex";
  const oob = s.oob || null;
  let oobTxt = "";
  if (oob && oob.status === "ran") {
    oobTxt = ` · <span style="color:${oob.confirmed ? "#dc2626" : "#6b7280"}">OOB ${oob.confirmed}✓</span>`;
    // 2026-12-05: same sentence as results.js OOB_NO_HIT_NOTE (no hit is not proof of safety).
    if ((oob.confirmed || 0) < (oob.tokens_polled || 0))
      oobTxt += `<div class="muted" style="margin-top:2px">${OOB_NO_HIT_NOTE}</div>`;
  }
  else if (oob && oob.status === "collector_unreachable")
    oobTxt = ` · <span style="color:#b45309">OOB collector down</span>`;
  else if (oob && oob.status === "no_canaries")   // same status as results.js oobLine
    oobTxt = ` · <span style="color:#6b7280">OOB: no canary sent</span>`;
  $("summary").innerHTML =
    `Target <b>${data.target || "?"}</b> — ${s.findings} findings, ` +
    `<span style="color:${s.dynamic_strong ? "#dc2626" : "#059669"}">` +
    `${s.dynamic_strong || 0} strong dynamic signal</span>${oobTxt} ` +
    `<span class="muted">(${s.vectors_scanned} vectors scanned${scanTimeText(s) ? " · " + scanTimeText(s) : ""})</span>`;

  const box = $("results");
  box.innerHTML = "";
  for (const f of data.findings || []) {
    const div = document.createElement("div");
    div.className = "finding" + (f.evidence === "dynamic-strong" ? " vuln" : "");
    const badge = evBadge(f.evidence) + (f.oob_confirmed ? ` <span class="badge vuln">OOB ✓</span>` : "");
    const label = f.subtype || f.exploit_type || f.type || "?";
    const occ = Number(f.occurrences) > 1 ? ` <span class="muted">·${f.occurrences}×</span>` : "";
    div.innerHTML =
      `<div class="top"><span class="tag"><b>${f.type}</b> · ${label} ` +
      `<span class="muted">(click for detail)</span></span>${badge}</div>` +
      `<div class="ep">${f.method} ${f.url} <span class="muted">[${f.location}/${f.name}]</span>${occ}</div>` +
      (f.indicators && f.indicators.length
        ? `<div class="muted" style="margin-top:4px;">${esc(f.indicators[0])}</div>` : "") +
      `<div class="detail" style="display:none;"></div>`;
    const detail = div.querySelector(".detail");
    div.onclick = () => {
      if (detail.style.display === "none") { detail.innerHTML = detailHtml(f); detail.style.display = "block"; }
      else detail.style.display = "none";
    };
    box.appendChild(div);
  }
  if (!(data.findings || []).length) {
    box.innerHTML = `<div class="muted">No deserialization-related vectors found.</div>`;
  }
}

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
}

// Same helper as results.js sentLabelValue (keep the two in sync): label + exact value placed in
// the slot (sent_value), control bytes as \xNN; old reports fall back to "payload".
function sentLabelValue(f, a) {
  const show = (s) => String(s).replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g,
    (c) => "\\x" + c.charCodeAt(0).toString(16).padStart(2, "0"));
  const slot = `${f.name} (${f.location})`;
  if (a.sent_value != null) return [`Sent in ${slot}:`, show(a.sent_value)];
  if (!a.payload) return null;
  if (a.skipped && !a.payload_sent) return ["Payload (generated, not sent):", show(a.payload)];
  return ["Payload sent:", show(a.payload)];
}

// Same label as results.js attemptCmdLabel (keep the two in sync): what the sink runs.
function attemptCmdLabel(a) {
  const cmd = a.command == null ? "" : String(a.command);
  if (!cmd) return "";
  // 2026-12-02: a lookup canary with a bare host (.NET Wbem) only resolves/connects to it —
  // "$ host" read like a shell command, so it is labelled "lookup host".
  let text = a.function ? `${a.function}("${cmd}")` : /^[a-z]+:\/\//i.test(cmd) ? `fetch ${cmd}`
           : a.oob_kind === "lookup" ? `lookup ${cmd}` : `$ ${cmd}`;
  const full = text;
  if (text.length > 60) text = text.slice(0, 57) + "…";
  return ` <span class="copy" title="${esc(full).replace(/"/g, "&quot;")}">${esc(text)}</span>`;
}

function evBadge(ev) {
  if (ev === "dynamic-strong") return `<span class="badge vuln">dynamic: strong</span>`;
  if (ev === "dynamic-weak") return `<span class="badge safe">dynamic: weak</span>`;
  return `<span class="badge safe">static only</span>`;
}

function detailHtml(f) {
  let h = `<div style="margin-top:6px; border-top:1px dashed #e5e7eb; padding-top:6px;">`;
  h += `<div class="muted">Severity: ${esc(f.severity)} · evidence=${esc(f.evidence)} · probe=${esc(f.suggested_probe)}</div>`;
  if (f.notes) h += `<div class="muted" style="margin-top:4px;">${esc(f.notes)}</div>`;
  if (f.normalized && f.normalized.length)
    h += `<div style="margin-top:4px;">Normalized: <span class="copy">${esc(String(f.normalized[0]).slice(0, 160))}</span></div>`;
  const idx = f.oob_attempts || [];
  if (f.oob_token && Array.isArray(f.oob_attempts)) {
    const verdict = !idx.length ? "none sent"
      : !f.oob_confirmed ? "no callback"
      : idx.length === 1 ? `callback from [${idx[0]}]`
      : "callback from one of these (shared token)";
    h += `<div class="muted" style="margin-top:4px;">OOB canaries: ${idx.map((i) => "[" + i + "]").join(", ") || "-"} — ${esc(verdict)}</div>`;
  }
  (f.attempts || []).forEach((a, i) => {
    h += `<div style="margin-top:6px; padding:6px; background:#fff; border:1px solid #eef0f3; border-radius:6px;">`;
    h += `<div><span class="muted">[${i}]</span> <b>${esc(a.payload_type)}</b>${a.chain ? " · " + esc(a.chain) : ""}` + attemptCmdLabel(a) +
         (a.signal === "strong" ? ` <span class="badge vuln">strong</span>` : "") +
         (a.oob_canary ? ` <span class="badge oob-canary">OOB canary · ${esc(a.oob_kind)}</span>` : "") +
         (a.skipped ? ` <span class="badge safe">skipped</span>` : "") + `</div>`;
    const sent = sentLabelValue(f, a);
    if (sent) h += `<div class="muted" style="margin-top:3px;">${esc(sent[0])}</div>` +
                   `<div class="copy" style="white-space:pre-wrap; word-break:break-all;">${esc(sent[1].slice(0, 300))}</div>`;
    if (a.reason) h += `<div class="muted">skip: ${esc(a.reason)}</div>`;
    if (a.baseline) h += `<div class="muted" style="margin-top:3px;">baseline ${a.baseline.status} (${a.baseline.length}b) → mutated ${a.mutated.status} (${a.mutated.length}b)</div>`;
    if (a.mutated && a.mutated.body_sample)
      h += `<div class="copy" style="margin-top:3px; white-space:pre-wrap; word-break:break-all;">${esc(a.mutated.body_sample.slice(0, 300))}</div>`;
    for (const ind of (a.indicators || [])) h += `<div class="muted">• ${esc(ind)}</div>`;
    h += `</div>`;
  });
  h += `</div>`;
  return h;
}

function downloadBlob(filename, text, mime) {
  const blob = new Blob([text], { type: mime });
  const url = URL.createObjectURL(blob);
  chrome.downloads.download({ url, filename, saveAs: true }, () => setTimeout(() => URL.revokeObjectURL(url), 10000));
}

function say(msg) {
  $("summary").style.display = "block";
  $("summary").textContent = msg;
  console.log("[EthicalQuoc]", msg);
}

let pollTimer = null;
function stopPoll() { if (pollTimer) { clearInterval(pollTimer); pollTimer = null; } }

async function tick() {
  const { scan } = await chrome.storage.local.get("scan");
  if (!scan) { stopPoll(); return; }
  if (scan.status === "empty") { stopPoll(); stopElapsed(); say("No requests captured for this app. Click Start, use the site, then Complete — on the SAME tab."); return; }
  if (scan.status === "error") { stopPoll(); stopElapsed(); showFinalElapsed("Failed"); say("Scan failed: " + scan.error + " — is the server running?"); return; }
  if (scan.status === "done") { stopPoll(); stopElapsed(); showFinalElapsed("Completed"); renderResults(scan.data); return; }
  if (scan.status === "scanning") {
    if (!scan.job) { say(scan.phase || "Preparing…"); return; }   // still building HAR / POSTing
    say(scan.phase || "Scanning…");
    try {
      const r = await fetch(`${scan.server}/result?job=${scan.job}`);
      if (!r.ok) throw new Error("HTTP " + r.status);
      const job = await r.json();
      // Stop the clock here too (2026-12-10): this is the path taken when the popup stays open
      // for the whole scan; before, only the stored-status branches above stopped it, so
      // "Elapsed" kept counting after the report appeared and "Completed in" never showed.
      if (job.status === "done") {
        stopPoll(); stopElapsed();
        await chrome.storage.local.set({ scan: { status: "done", data: job.result }, scanFinishedAt: Date.now() });
        showFinalElapsed("Completed");
        renderResults(job.result);
      } else if (job.status === "error") {
        stopPoll(); stopElapsed(); say("Scan failed: " + job.error);
        await chrome.storage.local.set({ scan: { status: "error", error: job.error }, scanFinishedAt: Date.now() });
        showFinalElapsed("Failed");
      }
      // else still running — keep polling
    } catch (e) {
      say("Waiting for server… (" + (e.message || e) + ")");
    }
  }
}
function startPoll() { stopPoll(); tick(); pollTimer = setInterval(tick, 1000); }
function applyScanState() { tick(); }

// ---- elapsed-time display: from clicking Complete until the report shows ----
let elapsedTimer = null;
const fmtSecs = (ms) => (ms / 1000).toFixed(1) + "s";
function startElapsed(startedAt) {
  stopElapsed();
  $("timing").style.display = "block";
  const tickTime = () => { $("timing").textContent = "Elapsed: " + fmtSecs(Date.now() - startedAt); };
  tickTime();
  elapsedTimer = setInterval(tickTime, 100);
}
function stopElapsed() { if (elapsedTimer) { clearInterval(elapsedTimer); elapsedTimer = null; } }
async function showFinalElapsed(label) {
  try {
    // End = the moment the result was first seen (by this popup or by the background watcher),
    // NOT now: reopening the popup minutes later must not inflate "Completed in" (bug 2, 2026-12-10).
    const { scanStartedAt, scanFinishedAt } = await chrome.storage.local.get(["scanStartedAt", "scanFinishedAt"]);
    if (scanStartedAt) {
      const end = scanFinishedAt && scanFinishedAt >= scanStartedAt ? scanFinishedAt : Date.now();
      $("timing").style.display = "block";
      $("timing").textContent = (label || "Completed") + " in " + fmtSecs(end - scanStartedAt);
    }
  } catch (_) {}
}

async function onComplete() {
  $("completeBtn").disabled = true;
  setCapturing(false);
  const startedAt = Date.now();
  await chrome.storage.local.set({ scanStartedAt: startedAt });
  await chrome.storage.local.remove("scanFinishedAt");   // previous scan's end mark
  startElapsed(startedAt);
  say("Building HAR…");
  const oob = ($("oobInput").value || "").trim();
  const replay = $("replayToggle").checked;
  const res = await send({ cmd: "scan", tabId, server: SERVER, oob, replay });
  if (!res || !res.ok) { stopElapsed(); say("Could not start scan: " + (res ? res.error : "no response")); return; }
  startPoll();
}

async function init() {
  const tab = await activeTab();
  tabId = tab.id;
  await checkServer();
  const st = await send({ cmd: "status", tabId });
  setCapturing(st && st.capturing, st && st.count);

  try {
    const { oobDomain, replayOn } = await chrome.storage.local.get(["oobDomain", "replayOn"]);
    if (oobDomain) $("oobInput").value = oobDomain;
    $("replayToggle").checked = replayOn !== false;   // default ON
  } catch (_) {}
  $("oobInput").onchange = () => {
    chrome.storage.local.set({ oobDomain: ($("oobInput").value || "").trim() });
  };
  $("replayToggle").onchange = () => {
    chrome.storage.local.set({ replayOn: $("replayToggle").checked });
  };

  // If a scan is running or finished (popup was closed during it), resume it.
  const { scan } = await chrome.storage.local.get("scan");
  if (scan && scan.status === "scanning") {
    const { scanStartedAt } = await chrome.storage.local.get("scanStartedAt");
    if (scanStartedAt) startElapsed(scanStartedAt);   // keep the timer ticking across popup reopen
    startPoll();
  }
  else if (scan && (scan.status === "done" || scan.status === "error" || scan.status === "empty")) tick();

  $("startBtn").onclick = async () => {
    const ok = await checkServer();
    if (!ok) { say("Server offline — run `python main.py serve` first."); return; }
    const res = await send({ cmd: "start", tabId });
    if (res && res.ok) { setCapturing(true, 0); say("Capturing — use the site, then reopen and click Complete."); }
    else { say("Could not start capture: " + (res ? res.error : "?") + " (close DevTools on this tab if open)"); }
  };
  $("completeBtn").onclick = onComplete;
  $("cancelBtn").onclick = async () => { await send({ cmd: "cancel", tabId }); setCapturing(false); };

  $("downloadBtn").onclick = () => {
    if (!lastReport) return;
    const ts = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
    downloadBlob(`ethicalquoc-report-${ts}.json`, JSON.stringify(lastReport, null, 2), "application/json");
  };
  // results.html reads the report straight from the `scan` key (already stored when the scan
  // finished) — do NOT copy it into a second key: a large report stored twice blows the
  // chrome.storage quota, set() rejects and the tab silently never opens.
  $("reportBtn").onclick = async () => {
    if (!lastReport) return;
    try {
      await chrome.tabs.create({ url: chrome.runtime.getURL("results.html") });
    } catch (e) {
      say("Could not open report: " + (e.message || e));
    }
  };
  chrome.storage.local.remove("lastReport");   // drop the old duplicate key from earlier versions
}

init();
