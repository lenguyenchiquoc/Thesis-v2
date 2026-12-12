# EthicalQuoc — User Guide

This guide is for someone who has never used EthicalQuoc. It covers two cases:

- **Case 1 — Detection only (no OOB confirmation).** This is the simplest setup.
- **Case 2 — Detection + OOB confirmation.** You also run an OOB collector that the target can reach.

EthicalQuoc **detects and flags suspected** insecure-deserialization points. It does not exploit them, and it does not make the final decision. Only scan applications you are authorized to test.

---

## Supported platforms (known limitations)

| Platform | Status |
|---|---|
| **Windows 10/11** | Fully supported. Every helper script (`setup.ps1`, `ethicalquoc.ps1`, `start-oob.bat`, the lab's `start-all.bat`) is Windows-only. |
| macOS / Linux | Partial. The tool runs through Docker or a manual install. **.NET payload generation (ysonet) does not work.** No helper scripts are provided, so the commands must be typed by hand. |

If you are on macOS and want the full feature set, use a Windows machine.

---

## Common setup (both cases)

### Step 1 — Get the tool
```powershell
git clone https://github.com/lenguyenchiquoc/Thesis.git
cd Thesis
```
ysoserial, phpggc and ysonet are already included under `tools/`. Nothing else needs to be downloaded.

### Step 2 — Install the runtimes (Windows, one time)
```powershell
.\setup.ps1
```
This installs Ubuntu (WSL2) and puts java, php, ruby and python3 inside it. If WSL itself is missing, the script prints the exact command to run as Administrator (`wsl --install`). Run that command, restart the machine, then run `setup.ps1` again.

*Manual alternative (any OS):* install Python 3.10+ and put `java`, `php` and `ruby` on PATH. The core pipeline needs no extra Python packages. If a runtime is missing, only payload generation for that language is skipped; every other step still works.

### Step 3 — Start the local bridge (keep this window open)
```powershell
.\ethicalquoc.ps1 serve
```
`ethicalquoc.ps1` runs the tool inside the Ubuntu environment from Step 2, where java, php and ruby are installed. If you chose the manual install instead, run `python main.py serve`.

*macOS/Linux with Docker:* `docker build -t ethicalquoc .` once, then `docker run --rm -p 127.0.0.1:8099:8099 ethicalquoc serve --host 0.0.0.0`. Inside the container the bridge must listen on `0.0.0.0` for the port mapping to reach it; the mapping keeps it reachable from your own machine only. Rebuild the image after editing `config.json`.

The bridge listens on `127.0.0.1:8099`. It only accepts connections from your own machine, because captured traffic contains real session cookies.

### Step 4 — Load the browser extension (Chrome, one time)
1. Open `chrome://extensions`.
2. Turn on **Developer mode** (top-right corner).
3. Click **Load unpacked** and select the `Extension/` folder of the tool.

After pulling new code, click **Reload** on the extension card.

### Step 5 — Scan
1. Open the extension popup and check that it shows **● server connected**. If it says *server offline*, go back to Step 3.
2. Open the target web application and log in.
3. Click **Start capture**. Chrome shows a *"… is debugging this browser"* banner while the capture runs.
4. Use the features of the application that you want tested.
5. Click **Complete**. The popup lists each finding with its evidence level and a full report.

**Without the extension:** export a HAR from Chrome DevTools (Network tab → *Export HAR*), then run:
```powershell
.\ethicalquoc.ps1 run --har capture.har -o results/report.json
```
(Manual install: `python main.py run --har capture.har -o results/report.json`.)
Add `--no-replay` to analyse the HAR statically without sending any request to the target.

---

## Case 1 — Detection only (no OOB confirmation)

Use this case if you do not want to run a collector. Before Step 3, edit `config.json` in the project root and set:
```json
"oob_domain": "",
"oob_collector_url": ""
```
Then follow Steps 3–5.

Every detection step and the replay comparison still run. The report shows OOB as `not_configured` ("detect-only run"), and no finding is upgraded by an out-of-band callback.

---

## Case 2 — Detection + OOB confirmation

Some payloads (for example URLDNS or `nslookup`/`curl` canaries) make the target call back out of band. A callback can only be caught if the target can **reach** a collector that you run. Where the collector must run depends on where the target is.

### 2A — The target runs on your own machine (for example, the provided lab in Docker)
1. Set these two values in `config.json` (the repository's copy points at the author's VPS collector, see 2B):
   ```json
   "oob_domain": "oob.test",
   "oob_collector_url": "http://127.0.0.1:9000"
   ```
2. Before scanning, start the collector and leave its window open:
   ```powershell
   .\start-oob.bat
   ```
   On macOS or Linux, run `python -m Server.oob_collector --http-port 9000 --dns-port 53 --ldap-port 1389` instead. Port 53 may need administrator rights; if the collector cannot open it, it keeps running with HTTP and LDAP only.
3. The target containers must use this collector as their DNS resolver. The lab's `start-all.bat` already does this with `--dns`.
4. Follow Steps 3–5.

### 2B — The target is on the Internet
The target must reach your collector from the Internet. That requires:
- a **VPS** with a public IPv4 address. Any provider with a small Ubuntu machine is enough.
- a **domain** whose DNS panel lets you add an **NS** record.

Setup (one time):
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
   The script installs the collector as a service (it starts on boot and keeps running after you log out), frees port 53, and opens ports 22, 53/udp, 80 and 389 in the firewall. You can re-run it safely.

3. **Check that the chain works** (`test123` is any test token):
   ```powershell
   nslookup test123.oob.<your-domain> 8.8.8.8
   curl.exe "http://<VPS IP>/_hits?token=test123"
   ```
   The second command must return `"count"` ≥ 1.

4. **Point the tool at the VPS.** Edit `config.json`:
   ```json
   "oob_domain": "oob.<your-domain>",
   "oob_collector_url": "http://<VPS IP>"
   ```
   Then follow Steps 3–5. As an alternative to editing `oob_domain`, you can type the domain into the OOB field of the extension popup.

Collector logs on the VPS: `journalctl -u oob-collector -f`.

> The collector's read endpoints (`/_hits`, `/_all`) have no authentication. Anyone who knows the VPS IP can read the recorded callbacks.

### What the report shows
- `stats.oob.status = ran`, together with `tokens_polled` and `confirmed`.
- A finding with a callback is marked **OOB ✓** and includes the line *"OOB callback received (N hit(s)) on token …"*.
- Each vector gets **one token**, so a callback identifies the vector but not which gadget chain fired. This is a documented design limitation.
- `collector_unreachable` means the bridge could not reach the collector. Check that the collector is running and that `oob_collector_url` is correct.
