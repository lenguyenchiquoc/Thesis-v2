# EthicalQuoc

**English** · [Tiếng Việt](README.vi.md)

Decision-support tool for **detecting** insecure deserialization in black-box web applications. It works on HTTP traffic you capture while using the target (a Chrome extension or a HAR file), generates format-specific probe payloads, replays them, and reports where deserialization is *suspected* and how strong the evidence is. It does not exploit anything and does not make the final call — a human tester does.

Two ways to use it, both running the exact same pipeline:

- **Chrome extension** (`Extension/`) + local bridge (`.\ethicalquoc.ps1 serve`) — browse the target, click **Complete**, read the report.
- **CLI** (`.\ethicalquoc.ps1 run --har …`) — scan a HAR exported from DevTools.

New users: read [Supported platforms](#supported-platforms), install with [Installation](#installation), then follow [Usage](#usage) step by step. The OOB part is optional — see [OOB confirmation](#oob-confirmation) for the detection-only setup and the two collector setups.

Built as a Bachelor thesis project at International University — VNU-HCM. Not a production security scanner — intended for lab/CTF/authorized pentest environments only. See [Disclaimer](#disclaimer).

## Table of contents

- [How it works](#how-it-works)
- [Supported serialization formats](#supported-serialization-formats)
- [Supported platforms](#supported-platforms)
- [Installation](#installation)
- [Usage](#usage)
  - [Chrome extension](#chrome-extension-recommended)
  - [CLI](#cli)
  - [OOB confirmation](#oob-confirmation) — Case 1 detection only · Case 2A local target · Case 2B Internet target
- [Configuration](#configuration)
- [Project structure](#project-structure)
- [Known limitations](#known-limitations)
- [Credits](#credits)
- [Disclaimer](#disclaimer)

## How it works

EthicalQuoc runs a black-box analysis pipeline over HTTP traffic captured from a target application. Instead of requiring the tester to manually spot a serialized parameter, identify its format, and hand-craft an exploit (the current state of tools like `ysoserial`/`phpggc`), it automates the pipeline end to end:

```
Stage 1  Input Collection           HAR (from the extension or DevTools) -> raw HTTP vectors
Stage 2  PostFilter                 drop noise: irrelevant locations/headers, keep suspicious values
Stage 3  CleanFilter                strip known prefixes (Bearer, session=, Cookie:, ...)
Stage 4  Normalize                  peel URL-encoding / Base64 / gzip / hex layers (BFS, multi-layer)
Stage 5  Fingerprint                classify against known serialization signatures + confidence score
Stage 6  Exploitability Analysis    map fingerprint -> exploit type, severity, suggested probe
Stage 7  Payload Mutation           generate type-specific probe payloads (ysoserial, phpggc, ysonet, ...)
Stage 8  Replay                     send baseline / mutated / non-serialized control requests, compare responses
Stage 9  OOB confirmation           poll the OOB collector for callbacks carrying the vector's token
Stage 10 Report                     findings ranked by evidence level, exported as JSON
```

`run --dump-stages` writes the intermediate scan/analyze/assess JSON next to the report, so each stage can be inspected separately.

### Evidence levels

A signature match alone (e.g. "this cookie contains `__wakeup`") is not proof in a black-box setting — it only means the *shape* of the data looks dangerous. Every finding therefore carries an `evidence` level:

| `evidence` | Meaning |
|---|---|
| `static-only` | Serialized data was detected, but no payload was replayed (`--no-replay`, the extension's *Send payloads* box unticked, or no request could be delivered). |
| `dynamic-weak` | Payloads were sent, but the response gave no deserialization-specific signal — e.g. the target returned the same error page for a payload and for non-serialized junk (control probe), or a clean 4xx rejection. |
| `dynamic-strong` | At least one payload produced a response the control probe did not: a status/length/content change, a new object class or deserializer error (e.g. `ClassNotFoundException`), or a time delay. |

Independently of these levels, a finding is marked **OOB ✓** (`oob_confirmed`) when the OOB collector received a callback carrying that vector's token. A strong signal means the target *processes* the serialized data; it does not prove that a particular gadget chain is exploitable. A skipped replay (timeout, unreachable target) never turns a finding into "not vulnerable".

## Supported serialization formats

Every format below is fingerprinted and mapped to an exploit type / severity / probe; the last two columns show what is generated for the replay. Every generated payload is replayed and its response compared with the baseline; "OOB canary" payloads additionally make the target call back with a per-vector token, which is only checked when an OOB collector is configured (see [OOB confirmation](#oob-confirmation)).

| Format | Payloads without a callback token | OOB canary payloads (with token) |
|---|---|---|
| Java native serialization (`rO0…` / `AC ED`) | only when a gadget keyword is found in the data: that keyword's ysoserial chains running `whoami` | ysoserial URLDNS + ysoserial chains running `nslookup` / `curl` (the keyword's chains, or by default CommonsCollections6, CommonsCollections1, Spring1, CommonsBeanutils1, CommonsCollections4) |
| Java JSON (Jackson polymorphic typing, Fastjson AutoType) | — | JNDI `ldap://` lookups to the collector's LDAP port: Jackson `JdbcRowSetImpl`, `PropertyPathFactoryBean`, `ArrayList<JdbcRowSetImpl>`; Fastjson `JdbcRowSetImpl`, c3p0 `JndiRefForwardingDataSource`, iBatis `JndiDataSourceFactory` (nothing is generated without an OOB domain) |
| PHP `serialize()` | inline edits of the captured object — one of `flip_boolean` / `modify_string` (username or token → `administrator`/`admin`/`root`/…) / `modify_integer`, picked from the object's fields, plus `type_juggle` (`i:0`); phpggc chains Monolog/RCE1, Laravel/RCE1, Symfony/RCE1 with `system`/`exec`/`passthru`/`unlink` (a framework keyword in the data puts that framework's chains first) | the same phpggc chains running `curl` (`system`/`exec`/`passthru` only) |
| Python pickle | pickle whose `__reduce__` calls `os.system('whoami')` | pickle whose `__reduce__` calls `urllib.request.urlopen(<collector>)` |
| Python jsonpickle | `py/reduce` JSON calling `os.system('whoami')` | `py/reduce` JSON calling `urllib.request.urlopen(<collector>)` |
| YAML | PyYAML `!!python/object/apply`; js-yaml `!!js/function`; Ruby Psych `!ruby/object:OpenStruct` (object injection marker) | PyYAML and js-yaml canaries; Ruby Psych Gem::Requirement → RemoteFetcher (`s3`) detection chain (Ruby ≤ 3.3.3); SnakeYAML `ScriptEngineManager` URL load (without an OOB domain it is still sent, with a placeholder URL and no token) |
| Node.js | node-serialize IIFE running `require('child_process').exec('whoami')`; prototype pollution (the captured JSON plus `__proto__: {isAdmin: true, polluted: true}`) | node-serialize IIFE calling `require('http').get(<collector>)` |
| Ruby Marshal | Marshal dump of a plain `Object` with an `@cmd` field, generated with `ruby -e` (object injection marker, no code runs; needs Ruby) | detection gadget chains (fire on Ruby 3.2.x–3.3.x) generated by the unmodified [ruby-unsafe-deserialization](https://github.com/GitHubSecurityLab/ruby-unsafe-deserialization) scripts in `tools/ruby/` (see `tools/ruby/SOURCE.md`; needs Ruby) |
| Ruby Oj (`mode: :object`) | `{"^o":"Object","@cmd":"whoami"}` — Oj rebuilds a plain `Object` with an `@cmd` field (object injection marker, no code runs) | Gem::Requirement → RemoteFetcher (`s3`) detection chain in Oj JSON (Ruby ≤ 3.3.3): makes one outbound fetch to the collector, no command runs |
| .NET (ViewState / BinaryFormatter / LosFormatter / Json.NET) | ViewState / BinaryFormatter / LosFormatter: ysonet gadgets TypeConfuseDelegate, ActivitySurrogateSelector, PSObject, ObjectDataProvider, WindowsIdentity, TextFormattingRunProperties. Json.NET (`$type`): a hand-built ObjectDataProvider payload | ysonet gadgets above except ActivitySurrogateSelector, running `curl` / `nslookup`; ysonet `ObjRef` / `WbemClassObjectUnmarshal` DNS lookups (no process started); for Json.NET also the hand-built ObjectDataProvider with `curl` / `nslookup`. ysonet needs Windows (see below) |

**Future work — PHP stream wrappers** (`phar://`, `expect://`, `gopher://`, `php://`, `data://`, `glob://`, …). The code detects and classifies them and generates payloads, but this part was set aside from the thesis scope and has not been evaluated on any real target. Replay only puts the payload into the captured parameter, which does not fit `php://input` (needs a raw POST body) or `phar://` (the file must be uploaded first).

All mutation paths that shell out to an external tool (`ysoserial`, `phpggc`, `ysonet`, `ruby`) fail gracefully with a clear error/hint when the tool isn't installed, instead of silently returning nothing.

## Supported platforms

| Platform | Status |
|---|---|
| **Windows 10/11** | Fully supported. Every helper script (`setup.ps1`, `ethicalquoc.ps1`, `start-oob.bat`) is Windows-only. |
| macOS / Linux | Partial. The tool runs through Docker (Option B). **.NET payload generation (ysonet) does not work.** No helper scripts are provided, so the commands must be typed by hand. |

Payloads are generated on the machine that runs the tool (`serve` or `run`), not in the browser. Detection itself works on every platform; only the payload generation of a language whose runtime is missing is skipped.

## Installation

### Option A — Windows via WSL2 (recommended)

```powershell
git clone https://github.com/lenguyenchiquoc/Thesis.git
cd Thesis
.\setup.ps1                 # one time
```

Notes:
- `setup.ps1` installs Ubuntu (WSL2) with java, php, ruby and python3, and sets `phar.readonly=0` in PHP (needed for `phar://` payloads). Safe to re-run.
- No WSL yet? The script prints `wsl --install`: run it as Administrator, restart, run `setup.ps1` again.
- Afterwards use `.\ethicalquoc.ps1 serve` / `.\ethicalquoc.ps1 run …` — they run `main.py` inside Ubuntu.
- Write file paths with `/`, relative to the project folder (e.g. `--har results/capture.har`): arguments are passed to Linux, which drops `\`.
- `.NET` payloads (ysonet) work here; they need Windows.

### Option B — Docker (macOS / Linux)

```bash
git clone https://github.com/lenguyenchiquoc/Thesis.git
cd Thesis
docker build -t ethicalquoc .
docker run --rm -p 127.0.0.1:8099:8099 ethicalquoc serve --host 0.0.0.0
docker run --rm -v "$(pwd)/results:/app/results" ethicalquoc run --har results/capture.har -o results/report.json
```

Notes:
- No `.NET` payloads.
- `serve` needs `--host 0.0.0.0` inside the container.
- Rebuild the image after pulling new code or editing `config.json`.
- Inside the container `localhost` is the container itself, not your machine.

## Usage

Both front-ends call the same `run_pipeline`, so an extension report and a CLI report have the same shape. Only scan applications you are authorized to test.

### Chrome extension (recommended)

One-click workflow: browse the target, click **Complete**, and the captured traffic is scanned by the local tool — no DevTools, no manual HAR export.

```
[Extension]  Start capture -> records traffic via chrome.debugger (no DevTools needed)
             Complete      -> builds a HAR -> POST http://127.0.0.1:8099/scan
[serve]      runs the same pipeline as `.\ethicalquoc.ps1 run`
             (scan -> filter -> fingerprint -> mutate -> replay -> OOB confirm)
             -> the extension polls for the result, plays a sound and shows the findings
```

**Setup (one time)**

1. Start the local bridge and keep the window open while you work:
   ```powershell
   .\ethicalquoc.ps1 serve          # Windows (Option A): runs inside WSL2, where java/php/ruby are installed
   ```
   - Docker (Option B, macOS/Linux): `docker run --rm -p 127.0.0.1:8099:8099 ethicalquoc serve --host 0.0.0.0`.
   - Optional `--port <n>`; then also change `SERVER` at the top of `Extension/popup.js`.

   The bridge listens on `127.0.0.1:8099`. The captured HAR carries real session cookies, so the bridge accepts loopback connections only and must never be exposed.
2. Load the extension: `chrome://extensions` → turn on **Developer mode** (top-right) → **Load unpacked** → select the `Extension/` folder.
3. After pulling new code, click **Reload** on the extension card in `chrome://extensions` — restarting the browser or the PC does not reliably load the new code. If Python code changed, restart `serve` as well.

**Scan**

1. Open the popup and check that it shows **● server connected** (green). If it says *server offline*, start the bridge first — **Complete** stays disabled until it answers.
2. Optional settings in the popup:
   - **OOB domain** — leave empty to use `oob_domain` from `config.json`, or type your own collector domain for this scan (see [OOB confirmation](#oob-confirmation)).
   - **Send payloads (active replay)** — untick for a passive, detection-only scan (no request is sent to the target; findings stay `static-only`).
3. Open the target and log in.
4. Click **Start capture**. Chrome shows a *"… is debugging this browser"* banner while capturing — that is expected; leave it (clicking **Cancel** on it, or **Complete**, detaches the debugger).
5. Use the features of the application you want tested.
6. Click **Complete**. You can close the popup: when the scan finishes the extension plays a short sound and shows a notification (clicking it opens the report).
7. In the popup, **View full report** opens the results page — each finding with its severity, evidence level (`static-only` / `dynamic-weak` / `dynamic-strong`), **OOB ✓** when a callback arrived, and every payload sent with the response it produced. **Download JSON** saves the raw report.

A `dynamic-strong` finding means the target processes the serialized data, not that a given gadget chain works — verify manually. Multipart uploads that carry a file are captured without their body (Chrome does not expose it), so such requests cannot be replayed.

### CLI

Run the whole pipeline on a HAR exported from Chrome DevTools (Network tab → *Export HAR*):

```powershell
.\ethicalquoc.ps1 run --har capture.har -o results/report.json
```

| Flag | Effect |
|---|---|
| `--oob-domain <domain>` | Embed this OOB collector domain in canary payloads (same as the extension's OOB field). Omit to use `config.json` / the `ETHICALQUOC_OOB_DOMAIN` environment variable. |
| `--no-replay` | Static detection only — no request is sent to the target (no replay, no OOB). |
| `--dump-stages` | Also write `<report>.scan.json` / `.analyze.json` / `.assess.json` next to the report for stage-by-stage inspection. |

`-o` is optional. Without it the report goes to `results/<DDMMYYYY>/report_<HHMMSS>.json`. An interactive CLI run rings a short "done" sound at the end.

At the end of a run the terminal prints a summary: `[+] Replay settings: …` (the thresholds in force and the config file read), the vector/finding counts, and `Replay attempts: N | skipped: K` — if every attempt was skipped (target unreachable or timeout too small) a `[!]` line says so, since the findings then fall back to `static-only`. If the CLI crashes, `.\ethicalquoc.ps1` returns its non-zero exit code.

### OOB confirmation

Some payloads (URLDNS, `nslookup`/`curl` canaries, JNDI lookups) make the target call back out of band. The tool embeds a per-vector token in those payloads and, after the replay, polls a collector (`oob_collector_url`) for callbacks. A callback can only be caught if the **target can reach the collector**, so where the collector must run depends on where the target is. Pick one case and edit `config.json` **before** starting `serve` / `run` (the repository's own `config.json` points at the author's VPS collector).

#### Case 1 — Detection only (no collector)

```json
"oob_domain": "",
"oob_collector_url": ""
```
Every detection step and the replay comparison still run. The report shows OOB as `not_configured` ("detect-only run"), and no finding is upgraded by an out-of-band callback.

#### Case 2A — The target runs on your own machine (e.g. a lab in Docker)

1. Set:
   ```json
   "oob_domain": "oob.test",
   "oob_collector_url": "http://127.0.0.1:9000"
   ```
   With Docker (Option B), set `oob_collector_url` to `http://host.docker.internal:9000`, because inside the container `127.0.0.1` is the container, not your machine. (Linux: add `--add-host=host.docker.internal:host-gateway` to `docker run`.)
2. Before scanning, start the collector and leave its window open:
   ```powershell
   .\start-oob.bat
   ```
   On macOS/Linux: `python3 -m Server.oob_collector --http-port 9000 --dns-port 53 --ldap-port 1389`. Port 53 may need administrator rights; if the collector cannot open it, it keeps running with HTTP and LDAP only.
3. The target containers must use this collector as their DNS resolver (e.g. `docker run --dns <your machine's IP> …`).
4. Scan as usual.

#### Case 2B — The target is on the Internet

The target must reach your collector from the Internet. That requires a **VPS** with a public IPv4 address (any small Ubuntu machine is enough) and a **domain** whose DNS panel lets you add an **NS** record.

1. **DNS records** — at your domain's DNS panel, add:

   | Host | Type | Value |
   |---|---|---|
   | `ns1` | A | `<VPS IP>` |
   | `oob` | NS | `ns1.<your-domain>` |

2. **Collector on the VPS** — from your machine (SSH key access as root):
   ```powershell
   scp Server\oob_collector.py Server\setup_vps.sh root@<VPS IP>:/root/
   ssh root@<VPS IP> "bash /root/setup_vps.sh"
   ```
   The script installs the collector as a service (starts on boot, keeps running after you log out), frees port 53, and — if `ufw` is installed — opens ports 22/tcp, 53/udp, 80/tcp, 389/tcp and 443/tcp in the firewall (443 so HTTPS callbacks are refused at once instead of hanging). It is safe to re-run. Collector logs: `journalctl -u oob-collector -f`.
3. **Check that the chain works** (`test123` is any test token):
   ```powershell
   nslookup test123.oob.<your-domain> 8.8.8.8
   curl.exe "http://<VPS IP>/_hits?token=test123"
   ```
   The second command must return `"count"` ≥ 1.
4. **Point the tool at the VPS** in `config.json`:
   ```json
   "oob_domain": "oob.<your-domain>",
   "oob_collector_url": "http://<VPS IP>"
   ```
   Instead of editing `oob_domain`, you can also type the domain into the extension's OOB field or pass `run --oob-domain`.

> The collector's read endpoints (`/_hits`, `/_all`) have no authentication. Anyone who knows the VPS IP can read the recorded callbacks.

#### What the report shows

- `stats.oob.status` is `ran` (with `tokens_polled` / `confirmed`), `not_configured`, `no_canaries` (nothing OOB-capable was sent) or `collector_unreachable` (the tool could not reach the collector — check that it is running and that `oob_collector_url` is correct).
- A finding with a callback is marked **OOB ✓** and includes the line *"OOB callback received (N hit(s)) on token …"*.
- Each vector gets **one token**, so a callback identifies the vector but not which gadget chain fired (documented design limitation).

## Configuration

All settings live in `config.json` at the project root (read by `tool_config.py`). Third-party tools are resolved through it instead of a fixed absolute path:

```json
{
    "tools": {
        "ysoserial": "tools/java/ysoserial-all.jar",
        "phpggc": "tools/phpggc/phpggc",
        "ysonet": "tools/dotnet/ysonet.exe",
        "ruby_gadgets": "tools/ruby"
    },
    "oob_domain": "oob.<your-domain>",
    "oob_collector_url": "http://<collector-ip-or-host>",
    "oob_wait_seconds": 6,
    "replay": {
        "time_delay_threshold_sec": 4,
        "content_similarity_threshold": 0.8,
        "length_change_ratio": 0.5,
        "request_timeout_sec": 10
    }
}
```

- **Every value is validated at startup.** A wrong type or out-of-range value is reported with a `[!]` line and replaced by its built-in default (the scan keeps running); an unknown key — e.g. a typo like `oob_wait_second` — is reported with a "did you mean …?" hint. Keys starting with `_` (e.g. `"_comment"`) are free-form notes and never reported. Deliberate "off" values are kept: a tool path of `""` disables that tool, and `"oob_collector_url": ""` disables OOB auto-confirmation; `null` for a tool path means "use the default". `oob_ldap_port` must be a port 1–65535. A file that cannot be parsed (e.g. a trailing comma) is reported once and **all** settings fall back to their defaults — including the OOB domain and collector. The replay values actually used are printed at the start of every scan.
- Relative paths are resolved against the project root, so the tool works regardless of the drive letter or clone location.
- To point at tools installed elsewhere, either edit `config.json` directly or set the `ETHICALQUOC_CONFIG` environment variable to a different config file path.
- `ysoserial-all.jar`, `phpggc`, and [ysonet](https://github.com/irsdl/ysonet) (actively maintained fork/replacement of the now largely inactive `pwntester/ysoserial.net`) are all vendored under `tools/` — cloning the repo is enough, nothing to download separately for Java/PHP/.NET mutation.
- `ysonet.exe` targets .NET Framework — it runs out of the box on Windows 10/11, which ship .NET Framework 4.8 pre-installed as an OS component (no separate .NET install needed). It does **not** run on Linux/macOS or inside the Docker image (see [Known limitations](#known-limitations)); on those platforms, `.NET` mutation returns a clear error/hint instead of a payload.
- `replay` — thresholds of the replay oracle (baseline / mutated / control comparison in `Replay/replay_request.py`). Edit them here instead of in the code; a missing section or key uses the default shown, and an invalid value (wrong type, out of range, `Infinity` / `NaN`, unknown key) is reported at startup and replaced by its default:

  | Key | Default | Meaning |
  |---|---|---|
  | `time_delay_threshold_sec` | `4` | Mutated response at least this many seconds slower than baseline → time-based **strong** signal |
  | `content_similarity_threshold` | `0.8` | Body similarity (0–1) for "small localized content change" and for the control-probe downgrade |
  | `length_change_ratio` | `0.5` | Length change above this fraction of the baseline length → "length changed significantly" |
  | `request_timeout_sec` | `10` | HTTP timeout per replayed request (at most `2147483`, the largest timeout every OS accepts) |

  `time_delay_threshold_sec` must stay **below** `request_timeout_sec`, otherwise the request is cut off before it can exceed the threshold and the time-based signal never fires (the tool warns about this). The defaults are the values the tool was evaluated with — changing them changes what is flagged: lower similarity / ratio → more findings and more false positives; a higher delay threshold → slow-but-real sinks may be missed.
- `oob_wait_seconds` (default `6`) — after replay, the tool waits this long **once per scan** before polling the OOB collector for callbacks, since out-of-band lookups can lag the request that triggered them. `0` polls immediately (may miss slow DNS / async callbacks); a negative, non-numeric or non-finite value, or one above `2147483`, is reported and replaced by `6`.
- OOB keys (see [OOB confirmation](#oob-confirmation)):
  - `oob_domain` — domain embedded in canary payloads as `<token>.<oob_domain>` (or `<host:port>/<token>` for a local collector). The extension's OOB field and `run --oob-domain` override it for one scan; `ETHICALQUOC_OOB_DOMAIN` overrides it from the environment. If it is empty (`""`), the host:port of `oob_collector_url` is used instead, so no canaries are generated only when **both** `oob_domain` and `oob_collector_url` are `""`.
  - `oob_collector_url` — where the tool polls for callbacks (`/_hits?token=…`). Built-in default `http://127.0.0.1:9000` (the local collector from `start-oob.bat`); `ETHICALQUOC_OOB_COLLECTOR` overrides it from the environment; `""` disables OOB confirmation.
  - `oob_ldap_port` (default `1389`) — port of the collector's LDAP catcher, used in JNDI canaries.
  - The repository's own `config.json` points at the author's collector. Replace both values with your own collector, or set them to `""` for a detection-only setup.

## Project structure

```
main.py                     CLI entry point: `run` (scan a HAR) and `serve` (bridge for the extension)
tool_config.py               config.json loading + validation, tool paths, OOB settings
config.json                  tool paths, OOB collector, replay thresholds
start-oob.bat                starts the local OOB collector (HTTP :9000, DNS :53, LDAP :1389)
note.md                      running fix log (before/after code, root cause, how verified)
setup.ps1                    one-time Windows setup: installs Ubuntu (WSL2) + java/php/ruby/python3
setup-wsl.sh                 apt-get install + phar.readonly=0, run inside WSL by setup.ps1
ethicalquoc.ps1              runs main.py inside Ubuntu WSL, forwarding all arguments and its exit code
Dockerfile, .dockerignore    cross-platform Docker build (Option B) — everything except .NET

Scanner/
  har_loader.py               parses HAR files into HTTP vectors

Analyze/
  postfiltered.py             Stage 2 — location/header/heuristic filtering
  cleanfilter.py               Stage 3 — prefix/whitespace normalization
  normalize.py                 Stage 4 — multi-layer decode (BFS)
  finderprint.py                Stage 5 — serialization fingerprinting
  ExploitabilityAnalysis.py    Stage 6 — exploit type, severity, suggested probe
  payloadMutation.py           Stage 7 — payload generation per format

Replay/
  replay_request.py            Stage 8 — baseline / mutated / control replay, strong/weak signal
  oob_confirm.py               Stage 9 — per-vector OOB tokens, polling the collector

Server/
  serve.py                     local bridge for the extension (127.0.0.1:8099, same pipeline as `run`)
  oob_collector.py             self-hosted OOB collector (HTTP / DNS / LDAP catchers)
  setup_vps.sh                 installs the collector as a service on a VPS

Extension/                     Chrome extension (capture -> HAR -> bridge -> results page); see Usage

eval/
  evaluate.py                  precision/recall against labelled HARs (eval/labels.json)
  label_extract.py             ground-truth label extraction, independent of the tool's own code

Input/, Output/                schema-validated JSON load/save helpers
Utility/
  signatures.py                 shared serialization signatures (single source of
                                 truth for postfiltered.py, cleanfilter.py, finderprint.py)
  schemas.py                    TypedDict schemas for every stage's I/O
  transforms.py                 reversible transform steps (how a candidate was cut out of a request
                                 slot), used by replay to put the payload back in the same place

tools/                          vendored ysoserial-all.jar, phpggc, ysonet, GHSL Ruby scripts (not
                                 project source — external tools, see Configuration above)

docs/
  PAYLOAD_MUTATION_REVIEW.md    Stage 7 design review — idea, per-format implementation detail

results/                       saved reports and HARs; `run` without -o writes
                                results/<DDMMYYYY>/report_<HHMMSS>.json; only result1.json is real captured lab data
                                (PortSwigger) — result2.json is mostly synthetic test data,
                                not real traffic
TestCase/
  generate_comprehensive_har.py  regenerates comprehensive.har (reproducible, not a static blob)
  comprehensive.har               benchmark fixture: synthetic realistic requests (mostly noise) +
                                   malicious payloads for 8 format families (PHP, Java, Python pickle,
                                   Ruby Marshal, Node.js, .NET, YAML, wrappers) and known edge cases
  test_*.py                       unit tests (run: python -m unittest discover -s TestCase)
```

## Known limitations

- Static signature matching (e.g. detecting `monolog`/`laravel` keywords, magic method names) infers exploitability from the *shape* of the payload, not from confirmed knowledge of the target's classpath/dependencies — this is an inherent limitation of black-box analysis, not something the tool can fully resolve. The evidence levels (`static-only` / `dynamic-weak` / `dynamic-strong`, plus OOB ✓) exist specifically to keep this honest; every finding remains a suspicion for a human to verify.
- Attacks requiring a prerequisite step (e.g. forging an HMAC-signed cookie, leaking a signing key such as Django's `SECRET_KEY` or Rails' `secret_key_base`) are out of scope — the tool assumes the observed payload is directly mutable.
- OOB confirmation needs a collector the **target** can reach. Lab targets that block outbound traffic (e.g. PortSwigger Web Security Academy, which only allows Burp Collaborator) never produce callbacks. Each vector gets one token, so a callback identifies the vector but not which gadget chain fired.
- The replay oracle uses hand-set thresholds (`replay` in `config.json`). A target that answers every invalid value with the same generic error page is downgraded to `dynamic-weak` by the control probe, even when the payload was deserialized.
- Detection needs serialized data to appear in the captured traffic. Sinks that only receive serialized data the application never sends itself (e.g. a PHAR upload referenced later via `phar://`), encrypted blobs (e.g. Apache Shiro `rememberMe`) and multipart file uploads (Chrome does not expose their body to the extension) are not covered.
- `.NET` mutation (`ysonet`) only runs on Windows. `mono` cannot run it on Linux/macOS or inside the Docker image — tested directly on 3 of the gadgets: `ObjectDataProvider` fails because it depends on WPF (`PresentationFramework`), which mono never implemented, and `TypeConfuseDelegate`/`ActivitySurrogateSelector` fail with unrelated errors, since mono is an independent reimplementation of .NET Framework rather than a 1:1 port and doesn't replicate every low-level reflection trick these gadgets rely on.

## Credits

Payload generation for Java, PHP, and .NET builds on top of:
- [ysoserial](https://github.com/frohoff/ysoserial) — Java deserialization gadget chains
- [phpggc](https://github.com/ambionics/phpggc) — PHP deserialization gadget chains
- [ysonet](https://github.com/irsdl/ysonet) — .NET deserialization gadget chains (fork/replacement of [ysoserial.net](https://github.com/pwntester/ysoserial.net))
- [ruby-unsafe-deserialization](https://github.com/GitHubSecurityLab/ruby-unsafe-deserialization) (GitHub Security Lab, MIT; technique by vakzz) — Ruby Marshal detection gadget chains (scripts vendored unmodified in `tools/ruby/`) and the Oj/YAML detection chains (re-implemented in `Analyze/payloadMutation.py`)

## Disclaimer

This tool was built for academic/research purposes as part of a Bachelor thesis project. It is **not** intended for use against systems you do not own or do not have explicit authorization to test. Use only in controlled lab environments (e.g. PortSwigger Web Security Academy) or authorized penetration testing engagements.
