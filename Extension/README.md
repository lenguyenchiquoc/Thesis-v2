# EthicalQuoc Capture — Chrome extension

One-click workflow: browse the target, click **Complete**, and the captured traffic
is scanned by the local EthicalQuoc tool — no DevTools, no manual HAR export.

## How it works

```
[Extension]  Start capture -> records traffic via chrome.debugger (no DevTools needed)
             Complete      -> builds a HAR -> POST http://127.0.0.1:8099/scan
[ethicalquoc serve]  runs the same pipeline as `main.py run`
             (scan -> filter -> fingerprint -> mutate -> replay -> OOB confirm)
             -> extension polls for the result, plays a sound and shows the findings
```

The bridge binds to `127.0.0.1` only. The HAR carries real session cookies, so it
never leaves your machine.

## Setup (one time)

1. **Start the local bridge** (keep the window open while you work):
   ```powershell
   cd <path-to>\Thesis
   .\ethicalquoc.ps1 serve        # Windows: runs inside WSL2, where java/php/ruby are installed
   ```
   - Manual install: `python main.py serve`.
   - Docker (macOS/Linux): `docker run --rm -p 127.0.0.1:8099:8099 ethicalquoc serve --host 0.0.0.0`.
   - Optional: `--port 9000` (then also change `SERVER` at the top of `popup.js`).

2. **Load the extension** in Chrome:
   - Open `chrome://extensions`
   - Turn on **Developer mode** (top-right)
   - **Load unpacked** → select this `Extension/` folder

3. **After updating the code**, click **Reload** on the extension card in
   `chrome://extensions`. Restarting the browser or the PC does not reliably load the
   new code. If you changed Python code, restart `serve` as well.

## Use

1. Make sure the popup shows **● server connected** (green). If it says *server
   offline*, start the bridge first — **Complete** stays disabled until it answers.
2. Optional settings:
   - **OOB domain** — leave empty to use `oob_domain` from `config.json`; type a
     domain to use your own collector for this scan.
   - **Send payloads (active replay)** — untick for a passive, detection-only scan
     (no request is sent to the target; findings stay `static-only`).
3. Open the target site and log in.
4. Click **Start capture**. Chrome shows a *"…is debugging this browser"* banner —
   that is the capture running, leave it.
5. Use the site normally (click the features you want tested).
6. Click **Complete**. You can close the popup; when the scan finishes the extension
   plays a short sound and shows a notification (clicking it opens the report).
7. In the popup, **View full report** opens the results page: each finding with its
   severity, evidence level (`static-only` / `dynamic-weak` / `dynamic-strong`),
   **OOB ✓** when a callback arrived, and every payload sent with the response it
   produced. **Download JSON** saves the raw report.

## Notes

- The tool **detects** suspected deserialization points; it does not exploit them.
  A `dynamic-strong` finding means the target processes the serialized data, not that a
  given gadget chain works — verify manually.
- The debugger banner is expected; click **Cancel** (or Complete) to detach.
- Payload generation runs on the machine running `serve`: Java/PHP/Ruby payloads need
  `java` / `php` / `ruby` there (already installed in WSL2 by `setup.ps1` and in the
  Docker image); .NET payloads (ysonet) need Windows. Detection works regardless.
- Multipart uploads that carry a file are captured without their body (Chrome does not
  expose it), so such requests cannot be replayed.
- To change the bridge address, edit `SERVER` at the top of `popup.js`.
