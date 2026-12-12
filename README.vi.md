# EthicalQuoc

[English](README.md) · **Tiếng Việt**

Công cụ hỗ trợ ra quyết định, dùng để **phát hiện** lỗ hổng insecure deserialization trong ứng dụng web theo kiểu black-box. Công cụ làm việc trên lưu lượng HTTP bạn ghi lại khi dùng ứng dụng mục tiêu (qua Chrome extension hoặc file HAR), sinh payload thăm dò theo từng định dạng, gửi lại (replay) và báo cáo những chỗ *nghi ngờ* có deserialization cùng mức độ mạnh của bằng chứng. Công cụ không khai thác gì cả và không đưa ra kết luận cuối cùng — việc đó do người kiểm thử quyết định.

Có hai cách dùng, cả hai chạy đúng cùng một pipeline:

- **Chrome extension** (`Extension/`) + bridge cục bộ (`.\ethicalquoc.ps1 serve`) — duyệt ứng dụng mục tiêu, bấm **Complete**, đọc báo cáo.
- **CLI** (`.\ethicalquoc.ps1 run --har …`) — quét một file HAR xuất từ DevTools.

Người mới: đọc [Nền tảng hỗ trợ](#nền-tảng-hỗ-trợ), cài theo [Cài đặt](#cài-đặt), rồi làm theo [Sử dụng](#sử-dụng) từng bước. Phần OOB là tuỳ chọn — xem [Xác nhận OOB](#xác-nhận-oob) cho cấu hình chỉ phát hiện và hai cách dựng collector.

Đây là đồ án tốt nghiệp (Bachelor thesis) tại Trường Đại học Quốc tế — ĐHQG-HCM. Không phải công cụ quét bảo mật cho môi trường production — chỉ dùng cho lab/CTF/pentest có ủy quyền. Xem [Tuyên bố miễn trừ](#tuyên-bố-miễn-trừ).

## Mục lục

- [Cách hoạt động](#cách-hoạt-động)
- [Các định dạng serialization được hỗ trợ](#các-định-dạng-serialization-được-hỗ-trợ)
- [Nền tảng hỗ trợ](#nền-tảng-hỗ-trợ)
- [Cài đặt](#cài-đặt)
- [Sử dụng](#sử-dụng)
  - [Chrome extension](#chrome-extension-khuyên-dùng)
  - [CLI](#cli)
  - [Xác nhận OOB](#xác-nhận-oob) — Trường hợp 1 chỉ phát hiện · 2A target trên máy mình · 2B target trên Internet
- [Cấu hình](#cấu-hình)
- [Cấu trúc dự án](#cấu-trúc-dự-án)
- [Giới hạn đã biết](#giới-hạn-đã-biết)
- [Ghi công](#ghi-công)
- [Tuyên bố miễn trừ](#tuyên-bố-miễn-trừ)

## Cách hoạt động

EthicalQuoc chạy một pipeline phân tích black-box trên lưu lượng HTTP ghi được từ ứng dụng mục tiêu. Thay vì bắt người kiểm thử tự tìm tham số bị serialize, tự nhận diện định dạng và tự viết exploit (cách làm hiện nay với các công cụ như `ysoserial`/`phpggc`), công cụ tự động hoá toàn bộ:

```
Stage 1  Input Collection           HAR (từ extension hoặc DevTools) -> các vector HTTP thô
Stage 2  PostFilter                 bỏ nhiễu: vị trí/header không liên quan, giữ giá trị đáng ngờ
Stage 3  CleanFilter                bỏ tiền tố đã biết (Bearer, session=, Cookie:, ...)
Stage 4  Normalize                  bóc các lớp URL-encoding / Base64 / gzip / hex (BFS, nhiều lớp)
Stage 5  Fingerprint                so với chữ ký serialization đã biết + điểm tin cậy
Stage 6  Exploitability Analysis    fingerprint -> loại exploit, mức độ nghiêm trọng, probe đề xuất
Stage 7  Payload Mutation           sinh payload thăm dò theo từng loại (ysoserial, phpggc, ysonet, ...)
Stage 8  Replay                     gửi request baseline / mutated / control (không serialize), so sánh response
Stage 9  OOB confirmation           hỏi OOB collector xem có callback mang token của vector không
Stage 10 Report                     các finding xếp theo mức bằng chứng, xuất ra JSON
```

`run --dump-stages` ghi thêm các file JSON trung gian scan/analyze/assess cạnh báo cáo, để xem riêng từng stage.

### Mức bằng chứng

Chỉ khớp chữ ký (VD "cookie này chứa `__wakeup`") thì chưa phải bằng chứng trong bối cảnh black-box — nó chỉ cho biết *hình dạng* dữ liệu trông nguy hiểm. Vì vậy mỗi finding có một mức `evidence`:

| `evidence` | Ý nghĩa |
|---|---|
| `static-only` | Phát hiện dữ liệu serialize nhưng không replay payload nào (`--no-replay`, bỏ tick ô *Send payloads* trong extension, hoặc không gửi được request nào). |
| `dynamic-weak` | Đã gửi payload nhưng response không có tín hiệu riêng của deserialization — VD target trả cùng một trang lỗi cho payload và cho chuỗi rác không serialize (control probe), hoặc từ chối gọn bằng 4xx. |
| `dynamic-strong` | Ít nhất một payload tạo ra response mà control probe không tạo ra: đổi status/độ dài/nội dung, xuất hiện class object mới hoặc lỗi của deserializer (VD `ClassNotFoundException`), hoặc bị trễ thời gian. |

Độc lập với các mức trên, finding được đánh dấu **OOB ✓** (`oob_confirmed`) khi OOB collector nhận được callback mang token của vector đó. Tín hiệu strong nghĩa là target *có xử lý* dữ liệu serialize; nó không chứng minh một gadget chain cụ thể khai thác được. Replay bị bỏ qua (timeout, không tới được target) không bao giờ biến finding thành "không có lỗ hổng".

## Các định dạng serialization được hỗ trợ

Mọi định dạng dưới đây đều được fingerprint và ánh xạ sang loại exploit / mức độ / probe; hai cột cuối cho biết payload nào được sinh ra để replay. Mọi payload sinh ra đều được replay và so response với baseline; payload "OOB canary" còn khiến target gọi ngược về với token riêng của từng vector — phần này chỉ được kiểm tra khi đã cấu hình OOB collector (xem [Xác nhận OOB](#xác-nhận-oob)).

| Định dạng | Payload không có token callback | Payload OOB canary (có token) |
|---|---|---|
| Java native serialization (`rO0…` / `AC ED`) | chỉ khi dữ liệu có keyword gadget: các chain ysoserial của keyword đó chạy `whoami` | ysoserial URLDNS + các chain ysoserial chạy `nslookup` / `curl` (chain của keyword, hoặc mặc định CommonsCollections6, CommonsCollections1, Spring1, CommonsBeanutils1, CommonsCollections4) |
| Java JSON (Jackson polymorphic typing, Fastjson AutoType) | — | gadget tra cứu JNDI / LDAP |
| PHP `serialize()` | sửa tại chỗ: `flip_boolean`, `modify_string`, `modify_integer`, `type_juggle` (`i:0`, gồm cả username + `i:0`); chain phpggc Monolog/RCE1, Laravel/RCE1, Symfony/RCE1 (keyword framework trong dữ liệu đưa chain của framework đó lên trước) | cùng các chain phpggc đó chạy `curl` |
| Python pickle | payload `__reduce__` | canary `__reduce__` |
| Python jsonpickle | payload JSON `py/reduce` | canary `py/reduce` |
| YAML | PyYAML `!!python/object/apply`; js-yaml `!!js/function`; Ruby Psych `!ruby/object:OpenStruct` (marker object injection) | canary PyYAML và js-yaml; SnakeYAML `ScriptEngineManager` tải URL |
| Node.js | node-serialize IIFE; prototype pollution (`__proto__`) | canary node-serialize IIFE |
| Ruby Marshal | object trợ giúp sinh bằng `ruby -e` (cần Ruby) | gadget chain dạng detection (chạy trên Ruby 3.2.x–3.3.x) sinh bởi các script [ruby-unsafe-deserialization](https://github.com/GitHubSecurityLab/ruby-unsafe-deserialization) giữ nguyên bản trong `tools/ruby/` (xem `tools/ruby/SOURCE.md`) |
| Ruby Oj (`mode: :object`) | JSON object-mode `^o` (marker object injection) | — |
| .NET (ViewState / BinaryFormatter / LosFormatter / Json.NET) | gadget ysonet (TypeConfuseDelegate, ActivitySurrogateSelector, PSObject, ObjectDataProvider, WindowsIdentity, TextFormattingRunProperties); payload Json.NET `$type` dựng tại chỗ | cùng các gadget đó trừ ActivitySurrogateSelector, chạy `nslookup` / `curl` (chỉ Windows, xem dưới) |
| Wrapper (`phar://`, `expect://`, `gopher://`, `php://`, `data://`, `glob://`, …) | dựng tại chỗ, output phpggc `-p phar`, Gopherus (tuỳ chọn) | canary blind-SSRF |

Mọi nhánh mutation gọi công cụ ngoài (`ysoserial`, `phpggc`, `ysonet`, `Gopherus`) đều báo lỗi/gợi ý rõ ràng khi công cụ chưa cài, thay vì im lặng trả về rỗng.

## Nền tảng hỗ trợ

| Nền tảng | Tình trạng |
|---|---|
| **Windows 10/11** | Hỗ trợ đầy đủ. Mọi script tiện ích (`setup.ps1`, `ethicalquoc.ps1`, `start-oob.bat`) chỉ chạy trên Windows. |
| macOS / Linux | Một phần. Chạy qua Docker (Cách B) hoặc cài tay (Cách C). **Không sinh được payload .NET (ysonet).** Không có script tiện ích, phải gõ lệnh bằng tay. |

Payload được sinh trên máy chạy công cụ (`serve` hoặc `run`), không phải trong trình duyệt. Phần phát hiện chạy được trên mọi nền tảng; chỉ có phần sinh payload của ngôn ngữ thiếu runtime là bị bỏ qua.

## Cài đặt

### Cách A — Windows qua WSL2 (khuyên dùng trên Windows: ysoserial, phpggc, Ruby và ysonet đều chạy sau một lệnh cài)

```powershell
git clone https://github.com/lenguyenchiquoc/Thesis.git
cd Thesis
.\setup.ps1                 # một lần: cài Ubuntu (WSL2) + java/php/ruby/python3 bên trong
.\ethicalquoc.ps1 serve     # bridge cho Chrome extension (giữ cửa sổ này mở)
.\ethicalquoc.ps1 run --har capture.har -o results/report.json   # hoặc: quét HAR bằng CLI
```
`setup.ps1` chạy lại nhiều lần vẫn an toàn — nó cài distro WSL `Ubuntu` nếu chưa có, rồi cài `java`/`php`/`ruby`/`python3` bên trong và bật `phar.readonly=0` cho phpggc. Sau đó `ethicalquoc.ps1 <tham số>` chạy `main.py` bên trong môi trường Ubuntu WSL đó cho mọi lệnh — tham số được chuyển nguyên vẹn, VD `.\ethicalquoc.ps1 run --har TestCase/comprehensive.har -o results/report.json`.

Cách này giúp **cả 4 nhánh mutation chạy được sau một lệnh** (`ysoserial`, `phpggc`, Ruby Marshal, `ysonet`). Mấu chốt: WSL2 có sẵn cơ chế interop với Windows, nên tiến trình Linux bên trong có thể chạy trực tiếp `tools/dotnet/ysonet.exe` (file chạy Windows thật) — khác với Docker container, vốn tách biệt khỏi Windows và phải dùng `mono` (đã thử và không chạy được với các gadget của công cụ, xem [Giới hạn đã biết](#giới-hạn-đã-biết)). Cần Windows 10 (2004+) hoặc 11 đã bật ảo hoá. Nếu máy chưa có WSL, `setup.ps1` in ra lệnh cần chạy bằng quyền Administrator (`wsl --install`); chạy lệnh đó, khởi động lại máy, rồi chạy lại `setup.ps1`.

### Cách B — Docker (đa nền tảng, nhưng không có mutation `.NET`)

```bash
git clone https://github.com/lenguyenchiquoc/Thesis.git
cd Thesis
docker build -t ethicalquoc .

# Bridge cho Chrome extension. Bên trong container, bridge phải nghe trên 0.0.0.0,
# nếu không thì port mapping không tới được; bản thân mapping vẫn gắn vào 127.0.0.1
# nên bridge chỉ truy cập được từ chính máy bạn.
docker run --rm -p 127.0.0.1:8099:8099 ethicalquoc serve --host 0.0.0.0

# CLI: đặt file HAR trong results/ rồi quét
docker run --rm -v "$(pwd)/results:/app/results" ethicalquoc run --har results/capture.har -o results/report.json
```
Image có sẵn Python, Java (JRE), PHP CLI và Ruby — mọi nhánh mutation trừ `.NET`/`ysonet` chạy được ngay. Dùng cách này trên macOS/Linux, hoặc trên Windows nếu không muốn cài WSL2.

Image chứa bản sao mã nguồn và `config.json` tại thời điểm build — build lại (`docker build …`) sau khi kéo code mới hoặc sửa `config.json`. Bên trong container, `localhost` / `127.0.0.1` là chính container, nên target chạy trên máy bạn không truy cập được qua các tên đó; target trên Internet (VD lab PortSwigger) vẫn chạy bình thường.

**Mutation `.NET` (`ysonet`) không chạy trong Docker container.** `ysonet.exe` là file chạy .NET Framework của Windows; chạy trên Linux phải dùng `mono`, và thử nghiệm cho thấy cả 3 gadget đã thử (`ObjectDataProvider`, `TypeConfuseDelegate`, `ActivitySurrogateSelector`) đều lỗi dưới `mono` — `ObjectDataProvider` vì phụ thuộc WPF (`PresentationFramework`) mà mono chưa bao giờ hiện thực, còn `TypeConfuseDelegate`/`ActivitySurrogateSelector` lỗi vì lý do khác (mono là bản hiện thực lại độc lập của .NET Framework, không phải bản port 1:1, và các gadget này dựa vào thủ thuật reflection cấp thấp mà mono không tái tạo chính xác).

### Cách C — Cài tay (không dùng script bọc, toàn quyền kiểm soát)

Cần Python 3.10+. Pipeline lõi (`run`, `serve`) chỉ dùng thư viện chuẩn (`json`, `re`, `base64`, `subprocess`, `urllib`) — không cần cài thêm gói Python nào. Runtime khác chỉ cần cho tính năng gọi tới chúng:

| Tính năng | Cần |
|---|---|
| Mutation Java (`ysoserial`) | `java` trong PATH |
| Mutation PHP (`phpggc`) | `php` trong PATH |
| Mutation Ruby (payload Marshal) | `ruby` trong PATH |
| Mutation .NET (`ysonet`) | có sẵn trong repo, chạy ngay trên Windows 10/11 — không dùng được trên Linux/macOS (`mono` không chạy được, xem [Giới hạn đã biết](#giới-hạn-đã-biết)) |

Nếu thiếu runtime, nhánh mutation tương ứng trả về `{"error": ..., "hint": ...}` rõ ràng thay vì lỗi im lặng — phần còn lại của pipeline vẫn chạy. Khi cài tay, dùng `python main.py serve` / `python main.py run …` ở mọi chỗ README ghi `.\ethicalquoc.ps1 …`.

## Sử dụng

Cả hai giao diện gọi cùng `run_pipeline`, nên báo cáo từ extension và từ CLI có cùng cấu trúc. Chỉ quét ứng dụng bạn được phép kiểm thử.

### Chrome extension (khuyên dùng)

Quy trình một cú bấm: duyệt ứng dụng mục tiêu, bấm **Complete**, lưu lượng đã ghi được công cụ cục bộ quét — không cần DevTools, không cần tự xuất HAR.

```
[Extension]  Start capture -> ghi lưu lượng qua chrome.debugger (không cần DevTools)
             Complete      -> dựng HAR -> POST http://127.0.0.1:8099/scan
[serve]      chạy cùng pipeline với `.\ethicalquoc.ps1 run`
             (scan -> filter -> fingerprint -> mutate -> replay -> OOB confirm)
             -> extension hỏi kết quả, phát âm báo và hiện các finding
```

**Cài đặt (một lần)**

1. Chạy bridge cục bộ và giữ cửa sổ mở trong lúc làm việc:
   ```powershell
   .\ethicalquoc.ps1 serve          # Windows (Cách A): chạy trong WSL2, nơi đã cài java/php/ruby
   ```
   - Cài tay (Cách C): `python main.py serve`.
   - Docker (Cách B, macOS/Linux): `docker run --rm -p 127.0.0.1:8099:8099 ethicalquoc serve --host 0.0.0.0`.
   - Tuỳ chọn `--port <n>`; khi đó sửa luôn `SERVER` ở đầu file `Extension/popup.js`.

   Bridge nghe trên `127.0.0.1:8099`. HAR ghi được chứa cookie phiên thật, nên bridge chỉ nhận kết nối loopback và tuyệt đối không được mở ra ngoài.
2. Nạp extension: `chrome://extensions` → bật **Developer mode** (góc trên phải) → **Load unpacked** → chọn thư mục `Extension/`.
3. Sau khi kéo code mới, bấm **Reload** trên thẻ extension trong `chrome://extensions` — khởi động lại trình duyệt hay máy tính không chắc nạp được code mới. Nếu code Python thay đổi, chạy lại `serve`.

**Quét**

1. Mở popup, kiểm tra hiện **● server connected** (xanh). Nếu hiện *server offline*, chạy bridge trước — nút **Complete** bị khoá cho tới khi bridge trả lời.
2. Tuỳ chọn trong popup:
   - **OOB domain** — để trống thì dùng `oob_domain` trong `config.json`, hoặc gõ domain collector của bạn cho lần quét này (xem [Xác nhận OOB](#xác-nhận-oob)).
   - **Send payloads (active replay)** — bỏ tick để quét thụ động, chỉ phát hiện (không gửi request nào tới target; finding giữ mức `static-only`).
3. Mở ứng dụng mục tiêu và đăng nhập.
4. Bấm **Start capture**. Chrome hiện thanh *"… is debugging this browser"* trong lúc ghi — đó là bình thường, cứ để yên (bấm **Cancel** trên thanh đó, hoặc **Complete**, sẽ tách debugger ra).
5. Dùng các chức năng của ứng dụng mà bạn muốn kiểm thử.
6. Bấm **Complete**. Có thể đóng popup: khi quét xong extension phát âm báo ngắn và hiện thông báo (bấm vào thông báo để mở báo cáo).
7. Trong popup, **View full report** mở trang kết quả — mỗi finding kèm mức độ nghiêm trọng, mức bằng chứng (`static-only` / `dynamic-weak` / `dynamic-strong`), **OOB ✓** khi có callback, và mọi payload đã gửi cùng response nhận được. **Download JSON** lưu báo cáo thô.

Finding `dynamic-strong` nghĩa là target có xử lý dữ liệu serialize, không phải một gadget chain cụ thể chạy được — cần kiểm tra thủ công. Upload multipart có kèm file được ghi lại mà không có body (Chrome không cung cấp), nên các request đó không replay được.

### CLI

Chạy toàn bộ pipeline trên file HAR xuất từ Chrome DevTools (tab Network → *Export HAR*):

```powershell
.\ethicalquoc.ps1 run --har capture.har -o results/report.json     # cài tay: python main.py run ...
```

| Cờ | Tác dụng |
|---|---|
| `--oob-domain <domain>` | Nhúng domain OOB collector này vào payload canary (giống ô OOB của extension). Bỏ qua thì dùng `config.json` / biến môi trường `ETHICALQUOC_OOB_DOMAIN`. |
| `--no-replay` | Chỉ phát hiện tĩnh — không gửi request nào tới target (không replay, không OOB). |
| `--dump-stages` | Ghi thêm `<report>.scan.json` / `.analyze.json` / `.assess.json` cạnh báo cáo để xem từng stage. |

`-o` là tuỳ chọn. Không có `-o` thì báo cáo được ghi vào `results/<DDMMYYYY>/report_<HHMMSS>.json`. Khi chạy CLI trong terminal tương tác, cuối lần chạy có một tiếng "done" ngắn.

### Xác nhận OOB

Một số payload (URLDNS, canary `nslookup`/`curl`, tra cứu JNDI) khiến target gọi ngược ra ngoài (out of band). Công cụ nhúng token riêng của từng vector vào các payload đó và, sau khi replay, hỏi collector (`oob_collector_url`) xem có callback không. Chỉ bắt được callback khi **target gọi tới được collector**, nên collector phải chạy ở đâu tuỳ vào target ở đâu. Chọn một trường hợp và sửa `config.json` **trước khi** chạy `serve` / `run` (`config.json` trong repo đang trỏ tới collector VPS của tác giả).

#### Trường hợp 1 — Chỉ phát hiện (không có collector)

```json
"oob_domain": "",
"oob_collector_url": ""
```
Mọi bước phát hiện và so sánh replay vẫn chạy. Báo cáo ghi OOB là `not_configured` ("detect-only run"), và không finding nào được nâng mức nhờ callback.

#### Trường hợp 2A — Target chạy trên máy của bạn (VD lab trong Docker)

1. Đặt:
   ```json
   "oob_domain": "oob.test",
   "oob_collector_url": "http://127.0.0.1:9000"
   ```
2. Trước khi quét, chạy collector và giữ cửa sổ mở:
   ```powershell
   .\start-oob.bat
   ```
   Trên macOS/Linux: `python -m Server.oob_collector --http-port 9000 --dns-port 53 --ldap-port 1389`. Port 53 có thể cần quyền administrator; nếu collector không mở được port này, nó vẫn chạy với HTTP và LDAP.
3. Các container target phải dùng collector này làm DNS resolver (VD `docker run --dns …`; `start-all.bat` của lab đi kèm đã làm sẵn).
4. Quét như bình thường.

#### Trường hợp 2B — Target nằm trên Internet

Target phải gọi tới được collector của bạn từ Internet. Cần có một **VPS** có IPv4 công khai (máy Ubuntu nhỏ bất kỳ là đủ) và một **domain** mà trang quản lý DNS cho phép thêm bản ghi **NS**.

1. **Bản ghi DNS** — tại trang quản lý DNS của domain, thêm:

   | Host | Type | Value |
   |---|---|---|
   | `ns1` | A | `<IP VPS>` |
   | `oob` | NS | `ns1.<domain-của-bạn>` |

2. **Collector trên VPS** — từ máy của bạn (SSH bằng key, user root):
   ```powershell
   scp Server\oob_collector.py Server\setup_vps.sh root@<IP VPS>:/root/
   ssh root@<IP VPS> "bash /root/setup_vps.sh"
   ```
   Script cài collector thành service (tự chạy khi khởi động, vẫn chạy sau khi bạn thoát SSH), giải phóng port 53, và — nếu có `ufw` — mở các port 22/tcp, 53/udp, 80/tcp, 389/tcp và 443/tcp trên firewall (443 để callback HTTPS bị từ chối ngay thay vì treo). Chạy lại vẫn an toàn. Log collector: `journalctl -u oob-collector -f`.
3. **Kiểm tra chuỗi hoạt động** (`test123` là token thử bất kỳ):
   ```powershell
   nslookup test123.oob.<domain-của-bạn> 8.8.8.8
   curl.exe "http://<IP VPS>/_hits?token=test123"
   ```
   Lệnh thứ hai phải trả về `"count"` ≥ 1.
4. **Trỏ công cụ tới VPS** trong `config.json`:
   ```json
   "oob_domain": "oob.<domain-của-bạn>",
   "oob_collector_url": "http://<IP VPS>"
   ```
   Thay vì sửa `oob_domain`, bạn cũng có thể gõ domain vào ô OOB của extension hoặc dùng `run --oob-domain`.

> Các endpoint đọc của collector (`/_hits`, `/_all`) không có xác thực. Ai biết IP VPS đều đọc được các callback đã ghi.

#### Báo cáo hiển thị gì

- `stats.oob.status` là `ran` (kèm `tokens_polled` / `confirmed`), `not_configured`, `no_canaries` (không gửi payload OOB nào) hoặc `collector_unreachable` (công cụ không tới được collector — kiểm tra collector đang chạy và `oob_collector_url` đúng).
- Finding có callback được đánh dấu **OOB ✓** và có dòng *"OOB callback received (N hit(s)) on token …"*.
- Mỗi vector chỉ có **một token**, nên callback cho biết vector nào nhưng không cho biết gadget chain nào đã chạy (giới hạn thiết kế đã ghi nhận).

## Cấu hình

Mọi thiết lập nằm trong `config.json` ở thư mục gốc (đọc bởi `tool_config.py`). Công cụ bên thứ ba được tìm qua file này thay vì đường dẫn tuyệt đối cố định:

```json
{
    "tools": {
        "ysoserial": "tools/java/ysoserial-all.jar",
        "phpggc": "tools/phpggc/phpggc",
        "ysonet": "tools/dotnet/ysonet.exe",
        "gopherus": "tools/gopherus/gopherus.py",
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

- **Mọi giá trị được kiểm tra khi khởi động.** Sai kiểu hoặc ngoài phạm vi thì báo bằng dòng `[!]` và thay bằng giá trị mặc định (quét vẫn tiếp tục); key lạ — VD gõ nhầm `oob_wait_second` — được báo kèm gợi ý "did you mean …?". Key bắt đầu bằng `_` (VD `"_comment"`) là ghi chú tự do, không bị báo. Giá trị "tắt" có chủ ý được giữ: đường dẫn tool là `""` thì tắt tool đó, `"oob_collector_url": ""` thì tắt tự xác nhận OOB; `null` cho đường dẫn tool nghĩa là "dùng mặc định". `oob_ldap_port` phải là port 1–65535.
- Đường dẫn tương đối được tính từ thư mục gốc dự án, nên công cụ chạy được bất kể ổ đĩa hay vị trí clone.
- Muốn trỏ tới tool cài ở nơi khác: sửa trực tiếp `config.json` hoặc đặt biến môi trường `ETHICALQUOC_CONFIG` trỏ tới file config khác.
- `ysoserial-all.jar`, `phpggc` và [ysonet](https://github.com/irsdl/ysonet) (bản fork/thay thế đang được duy trì của `pwntester/ysoserial.net`, vốn gần như ngừng phát triển) đều có sẵn trong `tools/` — clone repo là đủ, không phải tải riêng gì cho mutation Java/PHP/.NET. Gopherus cũng có sẵn (`tools/gopherus/`), nhưng là script Python 2: chỉ được dùng khi tìm thấy trình thông dịch Python 2 (`python2`, `py -2`, `C:\Python27\python.exe`); nếu không, nhánh wrapper sinh payload `gopher://` dự phòng thay thế. Không cách cài đặt nào cài Python 2.
- `ysonet.exe` dùng .NET Framework — chạy ngay trên Windows 10/11, vốn có sẵn .NET Framework 4.8 là thành phần của hệ điều hành (không cần cài .NET riêng). Nó **không** chạy trên Linux/macOS hay trong Docker image (xem [Giới hạn đã biết](#giới-hạn-đã-biết)); trên các nền tảng đó, mutation `.NET` trả về lỗi/gợi ý rõ ràng thay vì payload.
- `replay` — các ngưỡng của replay oracle (so sánh baseline / mutated / control trong `Replay/replay_request.py`). Sửa ở đây thay vì trong code; thiếu section hoặc key thì dùng mặc định bên dưới, giá trị không hợp lệ (sai kiểu, ngoài phạm vi, key lạ) được báo khi khởi động và thay bằng mặc định:

  | Key | Mặc định | Ý nghĩa |
  |---|---|---|
  | `time_delay_threshold_sec` | `4` | Response mutated chậm hơn baseline ít nhất chừng này giây → tín hiệu **strong** theo thời gian |
  | `content_similarity_threshold` | `0.8` | Độ giống nhau của body (0–1) dùng cho "thay đổi nội dung nhỏ, cục bộ" và cho việc hạ mức bằng control probe |
  | `length_change_ratio` | `0.5` | Độ dài đổi hơn tỉ lệ này so với baseline → "độ dài thay đổi đáng kể" |
  | `request_timeout_sec` | `10` | Timeout HTTP cho mỗi request replay |

  `time_delay_threshold_sec` phải **nhỏ hơn** `request_timeout_sec`, nếu không request bị cắt trước khi vượt ngưỡng và tín hiệu thời gian không bao giờ xuất hiện (công cụ có cảnh báo). Giá trị mặc định là giá trị đã dùng khi đánh giá công cụ — đổi chúng sẽ đổi kết quả: giảm similarity / ratio → nhiều finding hơn và nhiều false positive hơn; tăng ngưỡng trễ → có thể bỏ sót sink thật nhưng chậm.
- `oob_wait_seconds` (mặc định `6`) — sau replay, công cụ chờ chừng này giây **một lần mỗi lần quét** rồi mới hỏi OOB collector, vì tra cứu out-of-band có thể tới trễ hơn request gây ra nó. `0` hỏi ngay (có thể sót callback DNS chậm / bất đồng bộ); giá trị âm hoặc không phải số được báo và thay bằng `6`.
- Các key OOB (xem [Xác nhận OOB](#xác-nhận-oob)):
  - `oob_domain` — domain nhúng vào payload canary dạng `<token>.<oob_domain>` (hoặc `<host:port>/<token>` với collector cục bộ). Ô OOB của extension và `run --oob-domain` ghi đè nó cho một lần quét; `ETHICALQUOC_OOB_DOMAIN` ghi đè từ biến môi trường. Nếu để trống (`""`), host:port của `oob_collector_url` được dùng thay thế, nên chỉ khi **cả hai** `oob_domain` và `oob_collector_url` đều là `""` thì mới không sinh canary.
  - `oob_collector_url` — nơi công cụ hỏi callback (`/_hits?token=…`). Mặc định sẵn `http://127.0.0.1:9000` (collector cục bộ của `start-oob.bat`); `ETHICALQUOC_OOB_COLLECTOR` ghi đè từ biến môi trường; `""` tắt xác nhận OOB.
  - `oob_ldap_port` (mặc định `1389`) — port của bộ bắt LDAP trên collector, dùng trong canary JNDI.
  - `config.json` trong repo đang trỏ tới collector của tác giả. Thay cả hai giá trị bằng collector của bạn, hoặc đặt `""` để chỉ phát hiện.

## Cấu trúc dự án

```
main.py                     điểm vào CLI: `run` (quét HAR) và `serve` (bridge cho extension)
tool_config.py               đọc + kiểm tra config.json, đường dẫn tool, thiết lập OOB
config.json                  đường dẫn tool, OOB collector, ngưỡng replay
start-oob.bat                chạy OOB collector cục bộ (HTTP :9000, DNS :53, LDAP :1389)
note.md                      nhật ký sửa lỗi liên tục (code trước/sau, nguyên nhân, cách kiểm chứng)
setup.ps1                    cài đặt Windows một lần: cài Ubuntu (WSL2) + java/php/ruby/python3
setup-wsl.sh                 apt-get install + phar.readonly=0, setup.ps1 chạy nó trong WSL
ethicalquoc.ps1              chạy main.py trong Ubuntu WSL, chuyển nguyên mọi tham số
Dockerfile, .dockerignore    build Docker đa nền tảng (Cách B) — mọi thứ trừ .NET

Scanner/
  har_loader.py               đọc file HAR thành các vector HTTP

Analyze/
  postfiltered.py             Stage 2 — lọc theo vị trí/header/heuristic
  cleanfilter.py               Stage 3 — chuẩn hoá tiền tố/khoảng trắng
  normalize.py                 Stage 4 — giải mã nhiều lớp (BFS)
  finderprint.py                Stage 5 — fingerprint định dạng serialization
  ExploitabilityAnalysis.py    Stage 6 — loại exploit, mức độ, probe đề xuất
  payloadMutation.py           Stage 7 — sinh payload theo từng định dạng

Replay/
  replay_request.py            Stage 8 — replay baseline / mutated / control, tín hiệu strong/weak
  oob_confirm.py               Stage 9 — token OOB theo vector, hỏi collector

Server/
  serve.py                     bridge cục bộ cho extension (127.0.0.1:8099, cùng pipeline với `run`)
  oob_collector.py             OOB collector tự dựng (bắt HTTP / DNS / LDAP)
  setup_vps.sh                 cài collector thành service trên VPS

Extension/                     Chrome extension (ghi -> HAR -> bridge -> trang kết quả); xem Sử dụng

eval/
  evaluate.py                  precision/recall trên các HAR đã gán nhãn (eval/labels.json)
  label_extract.py             trích nhãn ground-truth, độc lập với code của công cụ

Input/, Output/                hàm đọc/ghi JSON có kiểm tra schema
Utility/
  signatures.py                 chữ ký serialization dùng chung (nguồn duy nhất cho
                                 postfiltered.py, cleanfilter.py, finderprint.py)
  schemas.py                    schema TypedDict cho I/O của mọi stage
  transforms.py                 các bước biến đổi đảo ngược được (candidate được cắt ra từ slot
                                 request như thế nào), replay dùng để đặt payload lại đúng chỗ

tools/                          ysoserial-all.jar, phpggc, ysonet, script Ruby của GHSL (không phải
                                 mã nguồn dự án — công cụ ngoài, xem Cấu hình)

docs/
  PAYLOAD_MUTATION_REVIEW.md    review thiết kế Stage 7 — ý tưởng, chi tiết hiện thực từng định dạng

results/                       báo cáo và HAR đã lưu; `run` không có -o ghi vào
                                results/<DDMMYYYY>/report_<HHMMSS>.json; chỉ result1.json là dữ liệu lab
                                ghi thật (PortSwigger) — result2.json phần lớn là dữ liệu tổng hợp,
                                không phải lưu lượng thật
TestCase/
  generate_comprehensive_har.py  sinh lại comprehensive.har (tái lập được, không phải file tĩnh)
  comprehensive.har               fixture benchmark: request tổng hợp giống thật (phần lớn là nhiễu) +
                                   payload độc hại phủ cả 8 định dạng và các edge case đã biết
  test_*.py                       unit test (chạy: python -m unittest discover -s TestCase)
```

## Giới hạn đã biết

- Khớp chữ ký tĩnh (VD phát hiện keyword `monolog`/`laravel`, tên magic method) suy ra khả năng khai thác từ *hình dạng* payload, không phải từ hiểu biết đã xác nhận về classpath/thư viện của target — đây là giới hạn cố hữu của phân tích black-box, công cụ không thể giải quyết hoàn toàn. Các mức bằng chứng (`static-only` / `dynamic-weak` / `dynamic-strong`, cộng OOB ✓) tồn tại chính để giữ sự trung thực đó; mọi finding vẫn là nghi ngờ để con người kiểm chứng.
- Các tấn công cần bước tiền đề (VD giả cookie ký HMAC, lộ khoá ký như `SECRET_KEY` của Django hay `secret_key_base` của Rails) nằm ngoài phạm vi — công cụ giả định payload quan sát được có thể sửa trực tiếp.
- Xác nhận OOB cần collector mà **target** gọi tới được. Target lab chặn kết nối ra ngoài (VD PortSwigger Web Security Academy, chỉ cho phép Burp Collaborator) không bao giờ tạo callback. Mỗi vector có một token, nên callback cho biết vector nào nhưng không cho biết gadget chain nào đã chạy.
- Replay oracle dùng ngưỡng đặt tay (`replay` trong `config.json`). Target trả cùng một trang lỗi chung cho mọi giá trị không hợp lệ sẽ bị control probe hạ xuống `dynamic-weak`, kể cả khi payload đã được deserialize.
- Phát hiện cần dữ liệu serialize xuất hiện trong lưu lượng ghi được. Không phủ: sink chỉ nhận dữ liệu serialize mà ứng dụng không bao giờ tự gửi (VD file PHAR upload rồi được gọi sau qua `phar://`), blob mã hoá (VD `rememberMe` của Apache Shiro), và upload multipart có file (Chrome không cung cấp body cho extension).
- Mutation `.NET` (`ysonet`) chỉ chạy trên Windows. `mono` không chạy được nó trên Linux/macOS hay trong Docker image — đã thử trực tiếp 3 gadget: `ObjectDataProvider` lỗi vì phụ thuộc WPF (`PresentationFramework`) mà mono chưa bao giờ hiện thực, còn `TypeConfuseDelegate`/`ActivitySurrogateSelector` lỗi vì lý do khác, do mono là bản hiện thực lại độc lập của .NET Framework chứ không phải bản port 1:1 và không tái tạo mọi thủ thuật reflection cấp thấp mà các gadget này dựa vào.

## Ghi công

Phần sinh payload cho Java, PHP và .NET dựa trên:
- [ysoserial](https://github.com/frohoff/ysoserial) — gadget chain deserialization Java
- [phpggc](https://github.com/ambionics/phpggc) — gadget chain deserialization PHP
- [ysonet](https://github.com/irsdl/ysonet) — gadget chain deserialization .NET (fork/thay thế của [ysoserial.net](https://github.com/pwntester/ysoserial.net))
- [ruby-unsafe-deserialization](https://github.com/GitHubSecurityLab/ruby-unsafe-deserialization) (GitHub Security Lab, MIT; kỹ thuật của vakzz) — gadget chain detection cho Ruby Marshal (script giữ nguyên bản trong `tools/ruby/`) và các chain detection Oj/YAML (viết lại trong `Analyze/payloadMutation.py`)

## Tuyên bố miễn trừ

Công cụ được xây dựng cho mục đích học thuật/nghiên cứu trong khuôn khổ đồ án tốt nghiệp (Bachelor thesis). Công cụ **không** dùng để tấn công hệ thống bạn không sở hữu hoặc không có ủy quyền kiểm thử rõ ràng. Chỉ dùng trong môi trường lab có kiểm soát (VD PortSwigger Web Security Academy) hoặc các đợt kiểm thử xâm nhập có ủy quyền.
