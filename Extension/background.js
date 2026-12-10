// Service worker: captures a tab's traffic via chrome.debugger (no DevTools) and
// buffers it in chrome.storage.session, NOT in memory — MV3 can recycle the worker
// at any time, which would otherwise lose the capture and leave "Complete" dead.
// Event listeners are registered at top level so they survive a worker restart.

const PROTOCOL_VERSION = "1.3";
const keyFor = (tabId) => `cap_${tabId}`;

// Serialize read-modify-write so concurrent network events don't clobber storage.
let writeChain = Promise.resolve();
function update(tabId, fn) {
  writeChain = writeChain.then(async () => {
    const key = keyFor(tabId);
    const data = (await chrome.storage.session.get(key))[key] || { capturing: false, requests: {} };
    fn(data);
    await chrome.storage.session.set({ [key]: data });
  }).catch(() => {});
  return writeChain;
}
async function read(tabId) {
  const key = keyFor(tabId);
  return (await chrome.storage.session.get(key))[key] || { capturing: false, requests: {} };
}

function target(tabId) { return { tabId }; }

function sendCommand(tabId, method, params) {
  return new Promise((resolve, reject) => {
    chrome.debugger.sendCommand(target(tabId), method, params || {}, (res) => {
      if (chrome.runtime.lastError) reject(new Error(chrome.runtime.lastError.message));
      else resolve(res);
    });
  });
}

// ---- capture ----
chrome.debugger.onEvent.addListener((source, method, params) => {
  const tabId = source.tabId;
  if (method === "Network.requestWillBeSent") {
    const r = params.request;
    update(tabId, (d) => {
      if (!d.capturing) return;
      // Redirect (2026-12-06): Chrome reports every hop of a redirect chain under the SAME
      // requestId, the later hop carrying `redirectResponse` (DevTools' own NetworkManager.ts
      // appendRedirect() keeps the earlier hop as a separate request). Without this the follow-up
      // GET overwrote the original request, so every POST answered by 302 (login, change-email,
      // /my-account/delete…) vanished from the HAR and its cookie/body vectors were never scanned.
      const prev = d.requests[params.requestId];
      if (params.redirectResponse && prev) {
        d.redirectSeq = (d.redirectSeq || 0) + 1;
        const hopKey = `${params.requestId}:redirect${d.redirectSeq}`;
        prev.response.status = params.redirectResponse.status;
        prev.cdpRequestId = params.requestId;
        d.requests[hopKey] = prev;
        if (d.extraHeaders && d.extraHeaders[params.requestId]) {
          d.extraHeaders[hopKey] = d.extraHeaders[params.requestId];
          delete d.extraHeaders[params.requestId];
        }
      }
      d.requests[params.requestId] = {
        startedDateTime: new Date().toISOString(),
        request: { method: r.method, url: r.url, headers: r.headers || {},
                   postData: r.postData, hasPostData: r.hasPostData || false },
        response: { status: 0 },
      };
    });
  } else if (method === "Network.responseReceived") {
    update(tabId, (d) => {
      if (d.requests[params.requestId]) d.requests[params.requestId].response.status = params.response.status;
    });
  } else if (method === "Network.requestWillBeSentExtraInfo") {
    update(tabId, (d) => {
      if (!d.capturing) return;
      d.extraHeaders = d.extraHeaders || {};
      d.extraHeaders[params.requestId] = params.headers || {};
    });
  }
});

chrome.debugger.onDetach.addListener((source) => {
  // Keep the buffer (user may still Complete), just mark not capturing.
  update(source.tabId, (d) => { d.capturing = false; });
});

async function startCapture(tabId) {
  let origin = null;
  try { const tab = await chrome.tabs.get(tabId); origin = new URL(tab.url).origin; } catch (_) {}
  await new Promise((resolve, reject) => {
    chrome.debugger.attach(target(tabId), PROTOCOL_VERSION, () => {
      if (chrome.runtime.lastError) reject(new Error(chrome.runtime.lastError.message));
      else resolve();
    });
  });
  await sendCommand(tabId, "Network.enable");
  // Bypass the HTTP cache while capturing (= DevTools "Disable cache"). Without it Chrome serves static
  // pages (Spring/Express send Last-Modified without Cache-Control -> heuristic freshness ~10% of age)
  // straight from disk cache: no request hits the network, no requestWillBeSentExtraInfo fires, so the
  // page request carries no Cookie and its cookie vectors vanish -> finding counts drift run to run.
  // Scoped to this debugger session: Chrome drops the override when stopCapture detaches.
  // Non-fatal: if this ever fails, still capture (just with the cache on) instead of aborting the scan.
  try { await sendCommand(tabId, "Network.setCacheDisabled", { cacheDisabled: true }); } catch (_) {}
  await update(tabId, (d) => { d.capturing = true; d.requests = {}; d.extraHeaders = {}; d.redirectSeq = 0; d.origin = origin; });
}

// ---- HAR building ----
const IGNORE_EXT = /\.(css|js|png|jpe?g|gif|svg|ico|woff2?|ttf|map|mp4|mp3)(\?|$)/i;
const headerArray = (o) => Object.entries(o || {}).map(([name, value]) => ({ name, value: String(value) }));
// ExtraInfo (requestWillBeSentExtraInfo) = the headers really sent on the wire, incl. Cookie, so when
// it exists it REPLACES the base requestWillBeSent headers (same as DevTools' own HAR). It used to be a
// union, but for a redirect hop the base headers still carry the original request's Content-Type/Origin
// (verified 2026-12-07: POST →302→ GET came out with Content-Type: multipart/… on the GET), and the
// union kept them. Base headers are used only when no ExtraInfo arrived (e.g. served from cache).
function mergeHeaders(base, extra) {
  if (extra && Object.keys(extra).length) return { ...extra };
  return { ...(base || {}) };
}
function parseCookies(headers) {
  const h = Object.entries(headers || {}).find(([k]) => k.toLowerCase() === "cookie");
  if (!h) return [];
  return h[1].split(";").map((p) => {
    const i = p.indexOf("="); return i < 0 ? null : { name: p.slice(0, i).trim(), value: p.slice(i + 1).trim() };
  }).filter(Boolean);
}
function parseQuery(url) {
  try { return [...new URL(url).searchParams.entries()].map(([name, value]) => ({ name, value })); }
  catch (_) { return []; }
}
const contentTypeOf = (h) => { const c = Object.entries(h || {}).find(([k]) => k.toLowerCase() === "content-type"); return c ? c[1] : "application/octet-stream"; };

async function buildHar(tabId, data) {
  const entries = [];
  const origin = data.origin;
  for (const [requestId, e] of Object.entries(data.requests || {})) {
    const r = e.request;
    if (IGNORE_EXT.test(r.url) || !/^https?:/i.test(r.url)) continue;
    // Only the app under test — drop third-party analytics/CDN noise that would
    // otherwise blow the scan up to thousands of irrelevant vectors.
    if (origin) { try { if (new URL(r.url).origin !== origin) continue; } catch (_) { continue; } }
    const mergedHeaders = mergeHeaders(r.headers, (data.extraHeaders || {})[requestId] || {});
    let postData;
    // Known limit (2026-12-07): multipart/form-data uploads that carry a file come back with NO body —
    // requestWillBeSent omits postData and getRequestPostData answers "No post data available for the
    // request" even when asked immediately (tested on a real lab). Such requests are kept without a body.
    if (r.postData !== undefined) {
      postData = { mimeType: contentTypeOf(mergedHeaders), text: r.postData };
    } else if (r.hasPostData) {
      try { const res = await sendCommand(tabId, "Network.getRequestPostData", { requestId: e.cdpRequestId || requestId });
            if (res && res.postData) postData = { mimeType: contentTypeOf(mergedHeaders), text: res.postData }; }
      catch (_) {}
    }
    const entry = {
      startedDateTime: e.startedDateTime,
      request: { method: r.method, url: r.url, httpVersion: "HTTP/1.1",
        headers: headerArray(mergedHeaders), queryString: parseQuery(r.url), cookies: parseCookies(mergedHeaders),
        headersSize: -1, bodySize: postData ? (postData.text || "").length : 0 },
      response: { status: e.response.status, statusText: "", httpVersion: "HTTP/1.1",
        headers: [], cookies: [], content: {}, redirectURL: "", headersSize: -1, bodySize: -1 },
      cache: {}, timings: { send: 0, wait: 0, receive: 0 },
    };
    if (postData) entry.request.postData = postData;
    entries.push(entry);
  }
  return { log: { version: "1.2", creator: { name: "EthicalQuoc Capture", version: "1.0" }, entries } };
}

async function stopCapture(tabId) {
  const data = await read(tabId);
  const har = await buildHar(tabId, data);
  try { await new Promise((resolve) => chrome.debugger.detach(target(tabId), () => resolve())); } catch (_) {}
  await chrome.storage.session.remove(keyFor(tabId));
  return har;
}

// ---- messaging ----
async function setScan(state) { await chrome.storage.local.set({ scan: state }); }

// Builds the HAR and hands it to the server, which runs the (possibly slow) scan
// in its OWN thread and returns a job id immediately. The popup then polls the
// server for the result — so neither the service worker nor the popup needs to
// stay alive through a long scan.
async function runScan(tabId, server, oob, replay) {
  chrome.action.setBadgeText({ text: "" });          // clear the previous scan's badge
  await setScan({ status: "scanning", phase: "Building HAR…", server });
  const har = await stopCapture(tabId);
  const count = har.log.entries.length;
  if (!count) { await setScan({ status: "empty" }); return; }
  try {
    const body = { har, replay: replay !== false };   // detect-only when the popup toggle is off
    if (oob) body.oob_domain = oob;
    const r = await fetch(`${server}/scan`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!r.ok) throw new Error("server HTTP " + r.status);
    const data = await r.json();
    if (data.error || !data.job_id) throw new Error(data.error || "no job id");
    await setScan({ status: "scanning", phase: `Captured ${count} requests — scanning…`, count,
                    server, job: data.job_id });
    startWatch();
  } catch (e) {
    await setScan({ status: "error", error: String((e && e.message) || e) });
  }
}

// ---- finish watcher + notification (2026-12-10, user: popup closed while watching YouTube ⇒
// nothing told them the report was ready). Before, ONLY the open popup polled /result, so with
// the popup closed nobody noticed the job had finished. The service worker now polls too:
//  - every 2 s; each loop calls chrome.storage (an extension API), which resets the 30 s idle
//    timer, so the worker stays up for the whole scan;
//  - a 30 s alarm (Chrome's minimum) restarts the loop if the worker was killed anyway.
// Whoever sees "done" first (this loop or the open popup) writes the same `scan` key; the
// notification is raised from storage.onChanged, so it fires exactly once per finished scan.
const WATCH_ALARM = "eq-watch-job";
let watchingJob = null;   // job polled by THIS worker instance (guards against a second loop)

function startWatch() {
  chrome.alarms.create(WATCH_ALARM, { periodInMinutes: 0.5 });
  watchJob();
}

async function watchJob() {
  const { scan } = await chrome.storage.local.get("scan");
  if (!scan || scan.status !== "scanning" || !scan.job) { chrome.alarms.clear(WATCH_ALARM); return; }
  if (watchingJob === scan.job) return;
  watchingJob = scan.job;
  try {
    for (;;) {
      const { scan: cur } = await chrome.storage.local.get("scan");
      if (!cur || cur.status !== "scanning" || cur.job !== watchingJob) break;   // finished elsewhere / new scan
      let job = null;
      try {
        const r = await fetch(`${cur.server}/result?job=${cur.job}`);
        if (r.ok) job = await r.json();
      } catch (_) { /* server busy or restarting — try again next round */ }
      if (job && job.status === "done") {
        await chrome.storage.local.set({ scan: { status: "done", data: job.result }, scanFinishedAt: Date.now() });
        break;
      }
      if (job && job.status === "error") {
        await chrome.storage.local.set({ scan: { status: "error", error: job.error }, scanFinishedAt: Date.now() });
        break;
      }
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
  } finally {
    watchingJob = null;
  }
  chrome.alarms.clear(WATCH_ALARM);
}

chrome.alarms.onAlarm.addListener((alarm) => { if (alarm.name === WATCH_ALARM) watchJob(); });
watchJob();   // worker (re)started mid-scan: resume

// Audible cue that does NOT depend on Windows notification settings (2026-12-10: on the user's PC
// toasts are off — ToastEnabled=0 — so the notification showed nothing and made no sound; only the
// badge changed). A service worker has no DOM, so the sound plays in an offscreen document.
async function playSound(kind) {
  try {
    const url = chrome.runtime.getURL("offscreen.html");
    const open = await chrome.runtime.getContexts({ contextTypes: ["OFFSCREEN_DOCUMENT"], documentUrls: [url] });
    if (!open.length) {
      await chrome.offscreen.createDocument({
        url: "offscreen.html", reasons: ["AUDIO_PLAYBACK"],
        justification: "Play a short sound when an EthicalQuoc scan finishes",
      });
    }
    const msg = { target: "offscreen", cmd: "play", sound: kind };
    try {
      await chrome.runtime.sendMessage(msg);
    } catch (_) {   // document still loading its script — one short retry
      await new Promise((resolve) => setTimeout(resolve, 300));
      await chrome.runtime.sendMessage(msg);
    }
  } catch (e) {
    console.warn("[EthicalQuoc] could not play sound:", e);
  }
}

chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local" || !changes.scan) return;
  const before = changes.scan.oldValue, after = changes.scan.newValue;
  if (!before || before.status !== "scanning" || !after) return;
  if (after.status === "done") {
    const s = (after.data && after.data.stats) || {};
    const oob = s.oob && s.oob.status === "ran" ? ` · OOB confirmed ${s.oob.confirmed || 0}` : "";
    chrome.action.setBadgeBackgroundColor({ color: "#16a34a" });
    chrome.action.setBadgeText({ text: String(s.findings ?? "✓") });
    playSound("done");
    chrome.notifications.create("eq-scan-done", {
      type: "basic", iconUrl: "icons/icon128.png", priority: 2,
      title: "EthicalQuoc — scan finished",
      message: `${s.findings ?? 0} finding(s) · ${s.dynamic_strong ?? 0} dynamic-strong${oob}`,
      contextMessage: "Click to open the report",
    });
  } else if (after.status === "error") {
    chrome.action.setBadgeBackgroundColor({ color: "#dc2626" });
    chrome.action.setBadgeText({ text: "!" });
    playSound("error");
    chrome.notifications.create("eq-scan-failed", {
      type: "basic", iconUrl: "icons/icon128.png", priority: 2,
      title: "EthicalQuoc — scan failed",
      message: String(after.error || "unknown error"),
    });
  }
});

chrome.notifications.onClicked.addListener((id) => {
  chrome.notifications.clear(id);
  if (id === "eq-scan-done") chrome.tabs.create({ url: chrome.runtime.getURL("results.html") });
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    try {
      if (msg.cmd === "start") {
        await startCapture(msg.tabId);
        await setScan({ status: "idle" });
        sendResponse({ ok: true, capturing: true });
      } else if (msg.cmd === "scan") {
        // Fire-and-forget: run in background, popup polls chrome.storage for result.
        runScan(msg.tabId, msg.server, msg.oob, msg.replay);
        sendResponse({ ok: true, started: true });
      } else if (msg.cmd === "status") {
        const d = await read(msg.tabId);
        sendResponse({ ok: true, capturing: !!d.capturing, count: Object.keys(d.requests || {}).length });
      } else if (msg.cmd === "cancel") {
        await stopCapture(msg.tabId);
        await setScan({ status: "idle" });
        sendResponse({ ok: true });
      } else {
        sendResponse({ ok: false, error: "unknown cmd" });
      }
    } catch (e) {
      sendResponse({ ok: false, error: String((e && e.message) || e) });
    }
  })();
  return true; // keep the message channel open for the async sendResponse
});
