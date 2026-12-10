function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
}

function sevPill(sev) {
  const s = String(sev || "").toLowerCase();
  let cls = "low";
  if (s.includes("critical")) cls = "crit";
  else if (s.includes("high")) cls = "high";
  else if (s.includes("medium")) cls = "med";
  return `<span class="pill ${cls}">${esc(sev || "?")}</span>`;
}

function confPill(conf) {
  const c = String(conf || "").toLowerCase();
  const cls = c.includes("high") ? "conf-high" : c.includes("medium") ? "conf-med" : "conf-low";
  return `<span class="pill ${cls}">${esc(conf || "?")}</span>`;
}

function statusCode(code) {
  const c = Number(code) || 0;
  const cls = c >= 500 ? "err" : c >= 400 ? "warn" : c >= 200 ? "ok" : "";
  return `<span class="code ${cls}">${esc(code)}</span>`;
}

function deltaSpan(base, mut) {
  const d = (Number(mut) || 0) - (Number(base) || 0);
  if (!d) return "";
  return ` <span class="delta ${d > 0 ? "up" : "down"}">(${d > 0 ? "+" : ""}${d}b)</span>`;
}

function isStrongInd(t) {
  const s = String(t || "").toLowerCase();
  return s.includes("content differs") || s.includes("status code changed")
      || s.includes("error/exception") || s.includes("time-based")
      || s.includes("length changed significantly");
}

function evPill(ev) {
  const map = {
    "dynamic-strong": ["ev-strong", "dynamic: strong"],
    "dynamic-weak": ["ev-weak", "dynamic: weak"],
    "static-only": ["ev-static", "static only"],
  };
  const [cls, label] = map[ev] || ["ev-static", esc(ev || "static only")];
  return `<span class="pill ${cls}">${label}</span>`;
}

function sigBadge(sig) {
  if (sig === "strong") return ` <span class="badge vuln">strong</span>`;
  if (sig === "weak") return ` <span class="badge safe">weak</span>`;
  return "";
}

const OOB_NO_HIT_NOTE = "No callback ≠ not vulnerable: the target's outbound network (egress firewall, proxy, internal-only DNS) may block the callback.";

function oobLine(oob) {
  if (!oob) return "";
  if (oob.status === "ran") {
    const col = oob.confirmed ? "#dc2626" : "#6b7280";
    // 2026-12-05: a token without a hit is NOT proof of safety — the callback needs the target's
    // outbound network. Same sentence as popup.js OOB_NO_HIT_NOTE.
    const noHit = (oob.confirmed || 0) < (oob.tokens_polled || 0)
      ? `<div class="kv" style="margin-top:2px;color:#6b7280">${esc(OOB_NO_HIT_NOTE)}</div>` : "";
    return `<div class="kv" style="margin-top:4px">OOB: <b style="color:${col}">${oob.confirmed} confirmed</b> ` +
           `/ ${oob.tokens_polled} polled · collector ${esc(oob.collector)} reachable</div>` + noHit;
  }
  if (oob.status === "collector_unreachable")
    return `<div class="kv" style="margin-top:4px;color:#b45309">OOB: collector unreachable — ${esc(oob.detail || "")}</div>`;
  if (oob.status === "no_canaries")
    return `<div class="kv" style="margin-top:4px;color:#6b7280">OOB: configured, but no canary was sent in this scan (0 polled)</div>`;
  return `<div class="kv" style="margin-top:4px;color:#6b7280">OOB: not configured (detect-only)</div>`;
}

// Which attempts carry an OOB canary, and what the collector result says about them. The
// token is per vector, so with 2+ canaries a hit cannot be pinned on one of them.
function oobSourcesHtml(f) {
  if (!Array.isArray(f.oob_attempts)) return "";   // report from before 2026-11-30: no data
  const att = f.attempts || [];
  const idx = f.oob_attempts;
  if (!idx.length) return `<div class="kv">OOB canaries sent: none on this vector</div>`;
  const list = idx.map((i) => `<code>[${i}]</code> ${esc(att[i].payload_type)}` +
    (att[i].chain ? ` · ${esc(att[i].chain)}` : "") + ` (${esc(att[i].oob_kind)})`).join(", ");
  let verdict;
  if (!f.oob_confirmed) verdict = "→ none of them called back";
  else if (idx.length === 1) verdict = `→ the callback came from <code>[${idx[0]}]</code> (only canary sent)`;
  else verdict = "→ the callback came from one or more of these (they share the token, so which one fired is unknown)";
  return `<div class="kv">OOB canaries sent: ${list} <b>${verdict}</b></div>`;
}

function oobCanaryTitle(f, a) {
  // Bug R (2026-12-05): payload_sent = request reached the target, only the response timed out.
  if (a.skipped && !a.payload_sent) return "OOB canary — not sent (skipped)";
  if (!f.oob_confirmed) return "This payload calls back out-of-band; no callback was received for this vector's token";
  const n = (f.oob_attempts || []).length;
  return n > 1 ? `A callback was received on this vector's token; ${n} canaries share it, so it may or may not be this one`
               : "The callback received on this vector's token came from this payload (only canary sent)";
}

// What the attempt's sink actually runs, for the attempt header — the chain name alone hides it
// (Monolog/RCE1 with `whoami` vs with `curl <oob>` looked identical). PHP phpggc also records
// the sink function: system("whoami"). URL-only canaries (URLDNS, pickle/node fetch) show
// "fetch <url>". Mutations without a command (modify_string, fastjson/Jackson JNDI) show nothing.
// Label + value for "what was sent" (2026-12-10; same helper in popup.js — keep in sync). Shows
// sent_value = the exact value placed in the slot, e.g. `O:32:"Monolog\…"` in url_param r, not
// the mutation's storage form (phpggc base64 "TzozMjoi…", which the old "Payload sent" showed).
// Control bytes (\0 in PHP protected props, Java/.NET binary) are shown as \xNN. Reports made
// before sent_value existed fall back to the old field and label.
function sentLabelValue(f, a) {
  const show = (s) => String(s).replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g,
    (c) => "\\x" + c.charCodeAt(0).toString(16).padStart(2, "0"));
  const slot = `${f.name} (${f.location})`;
  if (a.sent_value != null) return [`Sent in ${slot}:`, show(a.sent_value)];
  if (!a.payload) return null;
  if (a.skipped && !a.payload_sent) return ["Payload (generated, not sent):", show(a.payload)];
  return ["Payload sent:", show(a.payload)];
}

function attemptCmdLabel(a) {
  const cmd = a.command == null ? "" : String(a.command);
  if (!cmd) return "";
  // 2026-12-02: a lookup canary with a bare host (.NET Wbem) only resolves/connects to it —
  // "$ host" read like a shell command, so it is labelled "lookup host".
  let text = a.function ? `${a.function}("${cmd}")` : /^[a-z]+:\/\//i.test(cmd) ? `fetch ${cmd}`
           : a.oob_kind === "lookup" ? `lookup ${cmd}` : `$ ${cmd}`;
  const full = text;
  if (text.length > 70) text = text.slice(0, 67) + "…";
  // esc() leaves quotes alone; the label contains them (system("whoami")) and sits in title="…"
  return ` <code class="cmd" title="${esc(full).replace(/"/g, "&quot;")}">${esc(text)}</code>`;
}

// Per-attempt canary pill. "token hit ✓" + dark style ONLY when this is the vector's sole
// canary (then the hit is provably this payload). With 2+ canaries sharing the token the
// pill stays neutral ("shared token hit") — the collector cannot tell which one fired.
function oobCanaryPill(f, a) {
  const hit = f.oob_confirmed && (!a.skipped || a.payload_sent);
  const sole = (f.oob_attempts || []).length === 1;
  let cls = "pill oob-canary", suffix = "";
  if (hit && sole) { cls += " fired"; suffix = " · token hit ✓"; }
  else if (hit) { cls += " shared"; suffix = " · shared token hit"; }
  return ` <span class="${cls}" title="${esc(oobCanaryTitle(f, a))}">OOB canary · ${esc(a.oob_kind)}${suffix}</span>`;
}

// Run date/time + duration from the server's stats (2026-12-07). Same helper in popup.js and results.js.
function scanTimeText(s) {
  if (!s || s.duration_seconds == null) return "";
  const d = Math.round(s.duration_seconds), m = Math.floor(d / 60), sec = String(d % 60).padStart(2, "0");
  const start = s.started_at ? new Date(s.started_at).toLocaleString() : "?";
  return `scanned ${start} · took ${m}m${sec}s`;
}

function render(data) {
  const s = data.stats || {};
  document.getElementById("sub").innerHTML =
    `Target <b>${esc(data.target)}</b> · ${s.findings} findings · ` +
    `<span style="color:${s.dynamic_strong ? "#dc2626" : "#059669"}">${s.dynamic_strong || 0} with strong dynamic signal</span> · ` +
    `${s.vectors_scanned} vectors scanned · ${scanTimeText(s) || `generated ${new Date().toLocaleString()}`}` +
    oobLine(s.oob) +
    (data.disclaimer ? `<div class="kv" style="margin-top:6px">${esc(data.disclaimer)}</div>` : "");

  const box = document.getElementById("findings");
  box.innerHTML = "";
  if (!(data.findings || []).length) { box.innerHTML = `<div class="empty">No deserialization-related vectors found.</div>`; return; }

  for (const f of data.findings) {
    // Collapsed by default: <summary> is the one-line overview, the body opens on click.
    const det = document.createElement("details");
    det.className = "finding" + (f.evidence === "dynamic-strong" ? " vuln" : "");
    const oobPill = f.oob_confirmed ? `<span class="pill ev-oob">OOB confirmed ✓</span>` : "";
    const occ = Number(f.occurrences) > 1 ? ` <span class="pill occ">captured ${f.occurrences}×, tested once</span>` : "";
    let h = `<summary>` +
            `<div class="ftop"><div><b>${esc(f.type)}</b> · ${esc(f.subtype || f.exploit_type || "-")}</div>` +
            `<div class="pills">${sevPill(f.severity)}${evPill(f.evidence)}${oobPill}</div></div>` +
            `<div class="ep">${esc(f.method)} ${esc(f.url)} &nbsp;[${esc(f.location)}/${esc(f.name)}]${occ}</div>` +
            `</summary><div class="fbody">`;
    if (f.oob_token) {
      const oobStat = f.oob_confirmed
        ? `<span class="pill ev-oob">callback received ✓</span>`
        : `<span class="pill ev-static">no callback</span>`;
      h += `<div class="kv">OOB token: <code>${esc(f.oob_token)}</code> ${oobStat} <span class="kv" style="display:inline">(match dòng collector <code>start-oob.bat</code>)</span></div>`;
      h += oobSourcesHtml(f);
    }
    h += `<div class="meta">` +
         `<span class="label">Severity</span>${sevPill(f.severity)}` +
         `<span class="label">confidence</span>${confPill(f.confidence)}` +
         `<span class="label">probe</span><span class="pill probe">${esc(f.suggested_probe)}</span>` +
         `</div>`;
    if (f.severity_note) h += `<div class="kv">⬆ ${esc(f.severity_note)}</div>`;
    if (f.notes) h += `<div class="kv">${esc(f.notes)}</div>`;
    if (f.normalized && f.normalized.length) h += `<div class="kv">Normalized candidate:</div><pre>${esc(f.normalized[0])}</pre>`;

    const attempts = f.attempts || [];
    if (attempts.length) {
      const nStrong = attempts.filter((a) => a.signal === "strong").length;
      const nSkipped = attempts.filter((a) => a.signal === "skipped" || a.skipped).length;
      const nOob = attempts.filter((a) => a.oob_canary).length;
      h += `<details class="attempts"><summary>Attempts (${attempts.length})` +
           (nStrong ? ` · <span class="code err">${nStrong} strong</span>` : "") +
           (nOob ? ` · ${nOob} OOB canar${nOob > 1 ? "ies" : "y"}` : "") +
           (nSkipped ? ` · ${nSkipped} skipped` : "") + `</summary>`;
      attempts.forEach((a, i) => {
        const codes = a.baseline && a.mutated
          ? ` <span class="kv" style="display:inline">${statusCode(a.baseline.status)} → ${statusCode(a.mutated.status)}</span>`
          : "";
        h += `<details class="attempt"><summary>` +
             `<span class="kv" style="display:inline">[${i}]</span> ` +
             `<span class="pill ptype">${esc(a.payload_type)}</span>${a.chain ? ` <span class="kv" style="display:inline">· ${esc(a.chain)}</span>` : ""}` +
             attemptCmdLabel(a) +
             sigBadge(a.signal) +
             (a.oob_canary ? oobCanaryPill(f, a) : "") +
             (a.signal === "skipped" || a.skipped ? ` <span class="badge safe">skipped</span>` : "") + codes +
             `</summary>`;
        const sent = sentLabelValue(f, a);
        if (sent) h += `<div class="kv">${esc(sent[0])}</div><pre>${esc(sent[1])}</pre>`;
        if (a.reason) h += `<div class="kv">Skipped: ${esc(a.reason)}</div>`;
        if (a.baseline) {
          h += `<div class="kv">Baseline → Mutated: ${statusCode(a.baseline.status)} (${a.baseline.length}b) → ${statusCode(a.mutated.status)} (${a.mutated.length}b)${deltaSpan(a.baseline.length, a.mutated.length)}</div>`;
          if (a.mutated.body_sample) h += `<div class="kv">Mutated response:</div><pre>${esc(a.mutated.body_sample)}</pre>`;
        }
        for (const ind of (a.indicators || [])) h += `<div class="ind${isStrongInd(ind) ? " strong" : ""}">• ${esc(ind)}</div>`;
        h += `</details>`;
      });
      h += `</details>`;
    }
    h += `</div>`;
    det.innerHTML = h;
    box.appendChild(det);
  }
}

function setAllOpen(open) {
  document.querySelectorAll("#findings details").forEach((d) => { d.open = open; });
}

// Print / Save PDF must show everything: open all before printing, restore the user's view after.
let _openBeforePrint = null;
window.addEventListener("beforeprint", () => {
  const all = [...document.querySelectorAll("#findings details")];
  _openBeforePrint = all.map((d) => d.open);
  all.forEach((d) => { d.open = true; });
});
window.addEventListener("afterprint", () => {
  if (!_openBeforePrint) return;
  document.querySelectorAll("#findings details").forEach((d, i) => { d.open = !!_openBeforePrint[i]; });
  _openBeforePrint = null;
});

function download(filename, text, mime) {
  const blob = new Blob([text], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url; a.download = filename; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

function toHtml(data) {
  // Self-contained HTML snapshot = the current page's rendered report.
  return "<!doctype html><meta charset='utf-8'><title>EthicalQuoc Report</title>" +
    "<style>" + document.querySelector("style").textContent + "</style>" +
    "<body><h1>EthicalQuoc — Scan Report</h1><div class='sub'>" +
    document.getElementById("sub").innerHTML + "</div>" +
    "<div>" + document.getElementById("findings").innerHTML + "</div></body>";
}

// Report lives in the `scan` key written by popup.js when the scan finished (single copy).
chrome.storage.local.get("scan", ({ scan }) => {
  const lastReport = scan && scan.status === "done" ? scan.data : null;
  if (!lastReport) { document.getElementById("findings").innerHTML = "<div class='empty'>No report data.</div>"; return; }
  render(lastReport);
  const ts = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
  document.getElementById("dlJson").onclick = () => download(`ethicalquoc-report-${ts}.json`, JSON.stringify(lastReport, null, 2), "application/json");
  document.getElementById("dlHtml").onclick = () => download(`ethicalquoc-report-${ts}.html`, toHtml(lastReport), "text/html");
  document.getElementById("print").onclick = () => window.print();
  document.getElementById("expandAll").onclick = () => setAllOpen(true);
  document.getElementById("collapseAll").onclick = () => setAllOpen(false);
});
