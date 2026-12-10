"""
Unit test cho Replay/replay_request.py (ReplayRequest._compare()).

Regression: truoc fix, "likely_vulnerable" duoc tinh bang len(indicators) > 0
- tuc la BAT KY indicator nao (ke ca loai yeu nhat, "content differs in a
small way") cung lam likely_vulnerable=True, giong het nhu khi co bang chung
manh (status/error/time). Case thuc te gay nham lan: cookie `ref_tag` tren
java-vuln-app chi duoc PortalApiController.java doc + urlDecode() roi echo
thang ra JSON (KHONG he unserialize/ObjectInputStream) - nhung vi gia tri bi
doi van duoc echo lai, _compare() van sinh ra dung 1 indicator "content
differs in a small way", khien likely_vulnerable=True y het nhu case
`session` cookie (co ClassCastException + OOB callback xac nhan thuc).

Fix: tach rieng "co indicator" (de hien thi, van giu nguyen) voi
"strong_signal" (dung de quyet dinh likely_vulnerable) - content-similarity
diff mot minh KHONG du manh.
"""

import base64
import os
import sys
import unittest
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from Replay.replay_request import ReplayRequest


def sample(status=200, elapsed_sec=0.01, length=100, body_sample="") -> dict:
    return {"status": status, "elapsed_sec": elapsed_sec, "length": length, "body_sample": body_sample}


class TestLikelyVulnerableWeighting(unittest.TestCase):
    def setUp(self):
        self.r = ReplayRequest()

    def test_identical_responses_produce_no_indicators_and_not_vulnerable(self):
        baseline = sample(body_sample="hello world")
        mutated = sample(body_sample="hello world")
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertEqual(indicators, [])
        self.assertFalse(strong)

    def test_weak_content_echo_alone_is_not_strong_signal(self):
        baseline = sample(body_sample='{"referral_tag":"organic","username":"wiener"}')
        mutated = sample(body_sample='{"referral_tag":"admin","username":"wiener"}')
        indicators, strong = self.r._compare(baseline, mutated, injected_value="admin")
        self.assertEqual(len(indicators), 1)
        self.assertIn("content differs in a small", indicators[0])
        self.assertFalse(strong, "Echo thuan cua chinh gia tri da inject thi KHONG duoc tinh la likely_vulnerable")

    def test_derived_value_not_matching_injected_payload_is_strong_signal(self):
        baseline = sample(body_sample='{"username":"wiener","role":"user"}')
        mutated = sample(body_sample='{"username":"wiener","role":"admin"}')
        injected = 'O:4:"User":2:{s:8:"username";s:6:"wiener";s:5:"admin";b:1;}'
        indicators, strong = self.r._compare(baseline, mutated, injected)
        self.assertTrue(strong, "Gia tri 'role':'admin' khong phai echo cua payload da gui -> phai la strong signal")

    def test_reflection_check_handles_json_escaped_quotes(self):
        injected = 'O:3:"Tag":1:{s:4:"name";s:5:"admin";}'
        baseline = sample(body_sample='{"referral_tag":"O:3:\\"Tag\\":1:{s:4:\\"name\\";s:7:\\"organic\\";}"}')
        mutated = sample(body_sample='{"referral_tag":"O:3:\\"Tag\\":1:{s:4:\\"name\\";s:5:\\"admin\\";}"}')
        indicators, strong = self.r._compare(baseline, mutated, injected)
        self.assertFalse(strong, "Echo thuan van la echo du body JSON co escape dau nhay kep")

    def test_reflection_check_handles_json_unicode_escaped_control_bytes(self):
        injected = (
            'O:32:"Monolog\\Handler\\SyslogUdpHandler":1:{s:9:"\x00*\x00socket";'
            'O:29:"Monolog\\Handler\\BufferHandler":7:{s:10:"\x00*\x00handler";'
            's:13:"\x00*\x00bufferSize";i:-1;s:6:"whoami";}}'
        )
        echoed = (
            injected.replace("\\", "\\\\").replace('"', '\\"').replace("\x00", "\\u0000")
        )
        baseline = sample(length=224, body_sample='{"referral_tag":"O:3:\\"Tag\\":1:{s:4:\\"name\\";s:7:\\"organic\\";}"}')
        mutated = sample(length=633, body_sample='{"referral_tag":"' + echoed + '"}')
        indicators, strong = self.r._compare(baseline, mutated, injected)
        self.assertTrue(any("length changed significantly" in i.lower() for i in indicators),
                        "length tang >50% phai sinh indicator length")
        self.assertFalse(strong, "Gadget to bi echo nguyen van (NUL->\\u0000) van la reflection -> KHONG strong")

    def test_status_code_change_is_strong_signal(self):
        baseline = sample(status=200)
        mutated = sample(status=500)
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertTrue(any("Status code changed" in i for i in indicators))
        self.assertTrue(strong)

    def test_error_disclosure_is_strong_signal(self):
        baseline = sample(status=200, body_sample='{"role":"user"}')
        mutated = sample(
            status=500,
            body_sample='{"error":"failed to deserialize session via ObjectInputStream: java.lang.ClassCastException"}',
        )
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertTrue(any("Error/exception disclosure" in i for i in indicators))
        self.assertTrue(strong)

    def test_significant_length_change_is_strong_signal(self):
        baseline = sample(length=35, body_sample="x" * 35)
        mutated = sample(length=170, body_sample="y" * 170)
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertTrue(any("length changed significantly" in i for i in indicators))
        self.assertTrue(strong)

    def test_time_based_delay_is_strong_signal(self):
        baseline = sample(elapsed_sec=0.01)
        mutated = sample(elapsed_sec=5.0)
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertTrue(any("Time-based" in i for i in indicators))
        self.assertTrue(strong)

    def test_clean_4xx_rejection_without_exception_is_weak(self):
        baseline = sample(status=200, length=120, body_sample='{"username":"wiener","role":"user"}')
        mutated = sample(status=401, length=28, body_sample='{"error":"Not authenticated"}')
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertTrue(any("Status code changed" in i for i in indicators))
        self.assertFalse(strong, "4xx sach (khong lo exception) la tu choi phong thu, khong phai strong signal")

    def test_clean_4xx_rejection_secure_theme_is_weak(self):
        baseline = sample(status=200, length=101, body_sample='{"success":true,"name":"custom","backgroundType":"x"}')
        mutated = sample(status=400, length=25, body_sample='{"error":"Invalid theme"}')
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertFalse(strong)

    def test_4xx_that_leaks_exception_is_still_strong(self):
        baseline = sample(status=200, length=100, body_sample='{"success":true}')
        mutated = sample(
            status=400, length=400,
            body_sample='{"error":"...com.fasterxml.jackson.databind.exc.InvalidTypeIdException: denied resolution"}',
        )
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertTrue(any("Error/exception disclosure" in i for i in indicators))
        self.assertTrue(strong, "4xx co lo exception/stacktrace thi van la strong")

    def test_constant_baseline_error_is_not_strong(self):
        # Ca thuc te: cookie PHP `ref_tag` bi browser dinh len endpoint Java
        # /api/integration/receive. Endpoint do LUON 500 kem "ObjectInputStream"
        # (loi hang so cua endpoint, co san o baseline). Mutation ref_tag KHONG
        # thay doi gi -> baseline == mutated -> KHONG duoc tinh la strong.
        err = '{"error":"failed to read request via ObjectInputStream: StreamCorruptedException"}'
        baseline = sample(status=500, length=len(err), body_sample=err)
        mutated = sample(status=500, length=len(err), body_sample=err)
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertFalse(strong, "Loi hang so co san o baseline KHONG phai tin hieu do mutation gay ra")
        self.assertTrue(any("present in BOTH baseline and mutated" in i for i in indicators),
                        "Phai ghi nhan la loi hang so (co o ca baseline lan mutated), khong phai disclosure moi")

    def test_new_error_keyword_absent_in_baseline_is_strong(self):
        # Doi chung: baseline da co MOT loi hang so (exception), nhung mutation
        # lam bung them keyword deser-specific MOI (objectinputstream) chua tung
        # co o baseline -> van la strong (loi moi do mutation gay ra).
        baseline = sample(status=500, length=60, body_sample='{"error":"generic exception while routing"}')
        mutated = sample(
            status=500, length=90,
            body_sample='{"error":"generic exception while routing: ObjectInputStream rejected type"}',
        )
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertTrue(strong, "Keyword deser MOI (objectinputstream) khong co o baseline -> strong")
        self.assertTrue(any("Error/exception disclosure" in i and "objectinputstream" in i.lower()
                            for i in indicators))

    def test_timestamp_only_diff_is_not_flagged(self):
        baseline = sample(status=404, length=100,
                          body_sample='{"timestamp":"2026-10-15T08:05:58.094+00:00","status":404,"error":"Not Found","path":"/favicon.ico"}')
        mutated = sample(status=404, length=100,
                         body_sample='{"timestamp":"2026-10-15T08:05:58.100+00:00","status":404,"error":"Not Found","path":"/favicon.ico"}')
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertEqual(indicators, [], "Khac biet duy nhat la timestamp -> khong co indicator nao")
        self.assertFalse(strong)

    # 2026-12-10, RailsGoat `POST /password_resets`: the benign "Marshal.dump helper" attempt came back
    # 200 with the very same login page except the per-render Rails CSRF token, and the content-diff
    # branch called it strong (risk foreseen in note ~2727: CSRF/nonce not in VOLATILE_PATTERNS).
    # Token markup below follows each framework's own output.
    # Real pages are long (RailsGoat login 16 780 chars), so a token is a tiny, localized edit and the
    # content-diff similarity stays above the threshold — that is exactly the branch that misfired.
    PAGE_FILLER = "<nav>" + "<li><a href=/page>Menu entry</a></li>" * 120 + "</nav>"

    def _token_only_diff(self, base_body, mut_body):
        base_body, mut_body = self.PAGE_FILLER + base_body, self.PAGE_FILLER + mut_body
        baseline = sample(status=200, length=len(base_body), body_sample=base_body)
        mutated = sample(status=200, length=len(mut_body), body_sample=mut_body)
        return self.r._compare(baseline, mutated)

    def test_rails_authenticity_token_only_diff_is_not_flagged(self):
        page = '<form action="/login"><input type="hidden" name="authenticity_token" value="{}" autocomplete="off" /><input name="email"></form>'
        indicators, strong = self._token_only_diff(
            page.format("EISiDOOvRmT5F7lCF6QzLCcklV3w0uhpgx0v3c7ArKJ8xcOieZFrD0siJBw8sI4XrzyHyDTvef4XokmvV6JcDw"),
            page.format("ZHGATb9vnOTraseNB439OiK09SUuFOa6vsQS_MbVK1gIMOHjJVGxj1lfWtMsmUABqqznsOopdy0qe3SOX7fb9Q"))
        self.assertFalse(strong)
        self.assertEqual(indicators, [])

    def test_csrf_meta_tag_and_script_nonce_only_diff_is_not_flagged(self):
        page = '<head><meta name="csrf-token" content="{0}" /><script nonce="{1}">x()</script></head><p>hi</p>'
        _, strong = self._token_only_diff(page.format("aaaaBBBBccccDDDD1111", "n0nceA1"),
                                          page.format("zzzzYYYYxxxxWWWW9999", "n0nceZ9"))
        self.assertFalse(strong)

    def test_portswigger_django_dotnet_value_before_name_tokens_are_masked(self):
        page = ('<input required type="hidden" name="csrf" value="{0}">'
                '<input type="hidden" name="csrfmiddlewaretoken" value="{0}">'
                '<input value="{0}" name="__RequestVerificationToken" type="hidden" />')
        _, strong = self._token_only_diff(page.format("Q1w2E3r4T5y6U7i8O9p0Aa"), page.format("Zz9Yy8Xx7Ww6Vv5Uu4Tt3S"))
        self.assertFalse(strong)

    def test_real_change_next_to_a_token_is_still_strong(self):
        page = '<input type="hidden" name="csrf" value="{0}"><p>My Account: wiener</p>{1}'
        _, strong = self._token_only_diff(page.format("Q1w2E3r4T5y6U7i8O9p0Aa", ""),
                                          page.format("Zz9Yy8Xx7Ww6Vv5Uu4Tt3S", "<a href=/admin>Admin panel</a>"))
        self.assertTrue(strong, "masking the token must not hide the admin link")

    def test_non_token_hidden_field_change_is_still_strong(self):
        page = '<input type="hidden" name="role" value="{}"><p>profile</p>'
        _, strong = self._token_only_diff(page.format("user"), page.format("admin"))
        self.assertTrue(strong)

    def test_minor_length_change_is_observation_not_strong(self):
        baseline = sample(status=200, length=3307, body_sample="A" * 100)
        mutated = sample(status=200, length=3376, body_sample="A" * 100)
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertTrue(any("Observation: response length changed" in i for i in indicators))
        self.assertFalse(strong, "Thay doi length nho + same status = observation, khong auto-confirm")

    def test_deep_content_diff_beyond_body_sample_is_detected(self):
        head = "X" * 2500
        base_body = head + "<p>My Account: wiener</p>"
        mut_body = head + "<p>My Account: wiener</p><a href=/admin>Admin panel</a>"
        baseline = {"status": 200, "elapsed_sec": 0.01, "length": len(base_body),
                    "body_sample": base_body[:2000], "body_compare": base_body}
        mutated = {"status": 200, "elapsed_sec": 0.01, "length": len(mut_body),
                   "body_sample": mut_body[:2000], "body_compare": mut_body}
        injected = 'O:4:"User":2:{s:8:"username";s:6:"wiener";s:5:"admin";b:1;}'
        indicators, strong = self.r._compare(baseline, mutated, injected)
        self.assertTrue(any("content differs" in i.lower() for i in indicators))
        self.assertTrue(strong, "Diff sau 2000 ky tu (admin link) phai bat duoc qua body_compare")

    def test_deser_marker_beyond_body_sample_blocks_control_downgrade(self):
        # 2026-12-07: PortSwigger "Apache Commons" lab — the 500 page prints
        # "java.lang.ClassNotFoundException: ..." at char ~2403, past body_sample[:2000]. The marker
        # scan must read body_compare (same response, 20000 window) like the content-diff branch.
        head = "H" * 2390
        base_body = head + "<p>Welcome wiener</p>" + "B" * 8000
        mut_body = head + "<p class=is-warning>java.lang.ClassNotFoundException: org.apache.commons.collections.keyvalue.TiedMapEntry</p>"
        ctrl_body = head + "<p class=is-warning>java.io.StreamCorruptedException: invalid stream header: 636F6E74</p>"
        baseline = {"status": 200, "elapsed_sec": 0.01, "length": len(base_body),
                    "body_sample": base_body[:2000], "body_compare": base_body}
        mutated = {"status": 500, "elapsed_sec": 0.01, "length": len(mut_body),
                   "body_sample": mut_body[:2000], "body_compare": mut_body}
        control = {"status": 500, "elapsed_sec": 0.01, "length": len(ctrl_body),
                   "body_sample": ctrl_body[:2000], "body_compare": ctrl_body}
        indicators, strong = self.r._compare(baseline, mutated, "rO0ABXNy", control)
        self.assertTrue(any("classnotfoundexception" in i.lower() for i in indicators))
        self.assertFalse(any("Control probe" in i for i in indicators))
        self.assertTrue(strong, "Marker sau 2000 ky tu phai duoc thay qua body_compare -> khong bi ha weak")

    def test_generic_500_beyond_body_sample_still_downgraded(self):
        # Same layout but the server prints NO deserializer-specific marker (generic error page):
        # the wider window must not change the control-probe downgrade.
        head = "H" * 2390
        base_body = head + "<p>Welcome wiener</p>" + "B" * 8000
        mut_body = head + "<p class=is-warning>Internal Server Error</p>"
        baseline = {"status": 200, "elapsed_sec": 0.01, "length": len(base_body),
                    "body_sample": base_body[:2000], "body_compare": base_body}
        mutated = {"status": 500, "elapsed_sec": 0.01, "length": len(mut_body),
                   "body_sample": mut_body[:2000], "body_compare": mut_body}
        control = dict(mutated)
        indicators, strong = self.r._compare(baseline, mutated, "rO0ABXNy", control)
        self.assertTrue(any("Control probe" in i for i in indicators))
        self.assertFalse(strong)

    def test_control_probe_downgrades_generic_500(self):
        body500 = "<html><h1>Internal Server Error</h1></html>"
        baseline = sample(status=200, length=100, body_sample="<html>welcome</html>")
        mutated = sample(status=500, length=len(body500), body_sample=body500)
        control = sample(status=500, length=len(body500), body_sample=body500)
        indicators, strong = self.r._compare(baseline, mutated, control=control)
        self.assertFalse(strong, "500 giong het control rac -> downgrade")
        self.assertTrue(any("Control probe" in i for i in indicators))

    def test_control_probe_keeps_strong_when_deser_marker_present(self):
        baseline = sample(status=200, length=100, body_sample="<html>welcome</html>")
        mutated = sample(status=500, length=200,
                         body_sample="java.io.ObjectInputStream.readObject ClassCastException trace")
        control = sample(status=500, length=40, body_sample="<html>Internal Server Error</html>")
        indicators, strong = self.r._compare(baseline, mutated, control=control)
        self.assertTrue(strong, "500 co ObjectInputStream = bang chung deser that -> giu strong")

    def test_control_probe_clean_reject_keeps_strong(self):
        baseline = sample(status=200, length=100, body_sample="<html>welcome</html>")
        mutated = sample(status=500, length=120, body_sample="<html>oops page here</html>")
        control = sample(status=401, length=30, body_sample='{"msg":"unauthorized"}')
        indicators, strong = self.r._compare(baseline, mutated, control=control)
        self.assertTrue(strong, "Control 401 sach vs attack 500 -> giu strong")

    def test_strong_and_weak_indicators_can_coexist(self):
        baseline = sample(status=200, body_sample='{"role":"user"}')
        mutated = sample(status=500, body_sample='{"error":"exception: bad object"}')
        indicators, strong = self.r._compare(baseline, mutated)
        self.assertGreaterEqual(len(indicators), 1)
        self.assertTrue(strong)

    def test_reconstructed_object_repr_new_class_is_strong_signal(self):
        baseline = sample(length=69, body_sample='{"success":true,"restored":"{\\"theme\\"=>\\"dark\\"}"}')
        mutated = sample(length=70, body_sample='{"success":true,"restored":"#<Object:0x000075118edeb6c8 @cmd=\\"id\\">"}')
        indicators, strong = self.r._compare(baseline, mutated, injected_value=None)
        self.assertTrue(strong)
        self.assertTrue(any("reconstructed object" in i for i in indicators))

    def test_reconstructed_object_class_swap_is_strong_signal(self):
        baseline = sample(body_sample='{"restored":"#<OpenStruct theme=\\"dark\\", lang=\\"en\\">"}')
        mutated = sample(body_sample='{"restored":"#<Object:0x000075118ed56500>"}')
        indicators, strong = self.r._compare(baseline, mutated, injected_value=None)
        self.assertTrue(strong)
        self.assertTrue(any("reconstructed object" in i for i in indicators))

    def test_reconstructed_object_repr_python_object(self):
        baseline = sample(body_sample='{"restored":{"theme":"dark"}}')
        mutated = sample(body_sample='{"restored":"<__main__.Preferences object at 0x7f0012ab34cd>"}')
        indicators, strong = self.r._compare(baseline, mutated, injected_value=None)
        self.assertTrue(strong)
        self.assertTrue(any("reconstructed object" in i for i in indicators))

    def test_same_object_class_does_not_trigger_reconstructed_indicator(self):
        baseline = sample(body_sample='{"config":"#<OpenStruct theme=\\"dark\\">"}')
        mutated = sample(body_sample='{"config":"#<OpenStruct theme=\\"light\\">"}')
        indicators, _ = self.r._compare(baseline, mutated, injected_value=None)
        self.assertFalse(any("reconstructed object" in i for i in indicators))


class TestSendEncodesContextBodyAsUtf8(unittest.TestCase):
    """GAP A regression: captured request body is UTF-8 text (har_loader reads the HAR as
    UTF-8). Before the fix _send() re-encoded it with latin-1, so a genuine non-Latin-1 char
    in the recorded body (e.g. "ẻ" / U+1EBB on ruby-vuln /api/login) raised UnicodeEncodeError
    and every mutation on that vector was skipped. After the fix the body round-trips as UTF-8."""

    def test_context_body_with_vietnamese_char_is_sent_as_utf8_not_skipped(self):
        import urllib.request
        from unittest import mock

        captured = {}

        class _FakeResp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"ok"

        def _fake_urlopen(req, timeout=None):
            captured["data"] = req.data
            return _FakeResp()

        body = '{"username":"nguyẻn","password":"x"}'
        ctx = {"headers": {"Content-Type": "application/json"}, "cookies": {}, "body": body}

        r = ReplayRequest()
        with mock.patch.object(urllib.request, "urlopen", _fake_urlopen):
            out = r._send(
                "http://localhost/api/login", "POST", "cookie", "ref_tag",
                "TzozOiJUYWciOjE6e3M6NDoibmFtZSI7czo1OiJhZG1pbiI7fQ==", ctx,
            )

        self.assertEqual(out["status"], 200)
        self.assertEqual(captured["data"], body.encode("utf-8"))


def _capture_send(ctx, location="cookie", name="ref_tag", value="x", url="http://localhost/api/x"):
    import urllib.request
    from unittest import mock
    captured = {}

    class _FakeResp:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b"ok"

    def _fake_urlopen(req, timeout=None):
        captured["data"] = req.data
        captured["headers"] = {k.lower(): v for k, v in req.header_items()}
        return _FakeResp()

    with mock.patch.object(urllib.request, "urlopen", _fake_urlopen):
        ReplayRequest()._send(url, "POST", location, name, value, ctx)
    return captured


class TestSendKeepsBinaryContextBodyByteExact(unittest.TestCase):
    """Bug A (2026-11-21) regression: a binary body (Java ObjectInputStream, HAR stores it one char
    per byte: \\xac\\xed -> "¬í") was re-encoded as UTF-8 by the GAP-A fix, so the BASELINE reached the
    server as C2 AC C3 AD ("invalid stream header: C2ACC3AD"). A binary Content-Type must go out
    latin-1 (byte-exact) while text bodies stay UTF-8."""

    JAVA_BODY = "\xac\xed\x00\x05t\x00\x05hello"

    def test_java_serialized_body_is_sent_byte_exact(self):
        ctx = {"headers": {"Content-Type": "application/x-java-serialized-object"},
               "cookies": {}, "body": self.JAVA_BODY}
        data = _capture_send(ctx)["data"]
        self.assertEqual(data[:4], b"\xac\xed\x00\x05")
        self.assertEqual(data, self.JAVA_BODY.encode("latin-1"))

    def test_octet_stream_body_is_sent_byte_exact(self):
        ctx = {"headers": {"content-type": "application/octet-stream"}, "cookies": {}, "body": "\x00\x01\xff\xfe"}
        self.assertEqual(_capture_send(ctx)["data"], b"\x00\x01\xff\xfe")

    def test_text_body_with_latin1_range_char_stays_utf8(self):
        body = '{"name":"café"}'
        ctx = {"headers": {"Content-Type": "application/json"}, "cookies": {}, "body": body}
        self.assertEqual(_capture_send(ctx)["data"], body.encode("utf-8"))

    def test_binary_content_type_with_non_latin1_char_falls_back_to_utf8(self):
        body = "nguyẻn"
        ctx = {"headers": {"Content-Type": "application/octet-stream"}, "cookies": {}, "body": body}
        self.assertEqual(_capture_send(ctx)["data"], body.encode("utf-8"))


class TestContextBodyCharsetAndMagicFallback(unittest.TestCase):
    """Bug A refinement (2026-11-21): an explicit `charset=` wins; a binary body whose
    Content-Type is missing/mislabelled is still caught by its serialized-stream magic bytes."""

    enc = staticmethod(ReplayRequest._encode_context_body)

    def test_charset_iso_8859_1_sends_latin1(self):
        self.assertEqual(self.enc("café", {"Content-Type": "text/plain; charset=iso-8859-1"}), b"caf\xe9")

    def test_charset_utf8_sends_utf8(self):
        self.assertEqual(self.enc("café", {"Content-Type": "text/plain; charset=UTF-8"}), b"caf\xc3\xa9")

    def test_quoted_charset_is_parsed(self):
        self.assertEqual(self.enc("café", {"Content-Type": 'text/plain; charset="ISO-8859-1"'}), b"caf\xe9")

    def test_char_outside_declared_charset_falls_back_to_utf8(self):
        self.assertEqual(self.enc("ẻ", {"Content-Type": "text/plain; charset=iso-8859-1"}), "ẻ".encode("utf-8"))

    def test_unknown_charset_falls_back_to_utf8(self):
        self.assertEqual(self.enc("café", {"Content-Type": "text/plain; charset=no-such-codec"}), b"caf\xc3\xa9")

    def test_mislabelled_java_body_caught_by_magic(self):
        body = "\xac\xed\x00\x05t\x00\x05hello"
        self.assertEqual(self.enc(body, {"Content-Type": "text/plain"}), body.encode("latin-1"))

    def test_unlabelled_pickle_body_caught_by_magic(self):
        body = "\x80\x04\x95\x10\x00"
        self.assertEqual(self.enc(body, {}), body.encode("latin-1"))

    def test_plain_json_without_charset_stays_utf8(self):
        self.assertEqual(self.enc('{"a":"é"}', {"Content-Type": "application/json"}), '{"a":"é"}'.encode("utf-8"))


class TestSendDropsConditionalHeaders(unittest.TestCase):
    """Bug E (2026-11-21): If-None-Match / If-Modified-Since copied from the HAR made the server
    answer every baseline AND mutated request with an empty 304, so nothing could be compared."""

    def test_conditional_headers_are_not_forwarded(self):
        ctx = {"headers": {"If-None-Match": 'W/"abc"', "If-Modified-Since": "Sat, 21 Nov 2026 00:00:00 GMT",
                           "X-Keep": "1"}, "cookies": {}, "body": None}
        headers = _capture_send(ctx)["headers"]
        self.assertNotIn("if-none-match", headers)
        self.assertNotIn("if-modified-since", headers)
        self.assertEqual(headers.get("x-keep"), "1")


class TestReflectionLabelOnEveryIndicator(unittest.TestCase):
    """2026-12-01 reports (Java /api/profile, PHP /api/profile.php, cookie ref_tag): an echo-only
    endpoint produced "Observation: … possible behavioral change" and "Response content differs …"
    with no reflection label — only the large-length branch said "merely reflects … weak". The
    signal was already weak; now the text says why on every indicator it applies to."""

    SUFFIX = "response merely reflects the injected payload — weak"

    def setUp(self):
        self.r = ReplayRequest()

    def test_small_length_echo_observation_is_labelled(self):
        base = '{"referral_tag":"organic","username":"wiener","email":"wiener@acme-portal.test"}'
        mut = '{"referral_tag":"administrator","username":"wiener","email":"wiener@acme-portal.test"}'
        indicators, strong = self.r._compare(sample(length=len(base), body_sample=base),
                                             sample(length=len(mut), body_sample=mut),
                                             injected_value="administrator")
        obs = [i for i in indicators if i.startswith("Observation: response length changed")]
        self.assertEqual(len(obs), 1, indicators)
        self.assertIn(self.SUFFIX, obs[0])
        self.assertNotIn("possible behavioral change", obs[0])
        diff = [i for i in indicators if "content differs" in i.lower()]
        self.assertEqual(len(diff), 1, indicators)
        self.assertIn(self.SUFFIX, diff[0])
        self.assertFalse(strong)

    def test_non_reflected_changes_keep_original_wording(self):
        base = '{"username":"wiener","role":"user"}'
        mut = '{"username":"wiener","role":"admin!"}'
        indicators, strong = self.r._compare(sample(length=len(base), body_sample=base),
                                             sample(length=len(mut), body_sample=mut),
                                             injected_value='O:4:"User":1:{s:5:"admin";b:1;}')
        obs = [i for i in indicators if i.startswith("Observation:")]
        self.assertTrue(obs and "possible behavioral change, verify manually" in obs[0], indicators)
        self.assertFalse(any(self.SUFFIX in i for i in indicators), indicators)
        self.assertTrue(strong, "content diff that is not an echo stays strong")


class TestTimeoutAfterPayloadSentIsMarked(unittest.TestCase):
    """Bug R (2026-12-05): a read timeout on the MUTATED request means the payload already
    reached the server (urllib wraps connect/send failures in URLError; a bare TimeoutError is
    raised while waiting for the response). Such an attempt stays skipped (no response to
    compare) but must say payload_sent=True so its OOB token is still polled. Ruby lab via VPS:
    443 DROPPED -> RemoteFetcher hung -> 'Request failed: timed out' -> 0/21 although the
    collector had 10-15 DNS hits per token."""

    PAYLOAD = {"url": "http://localhost/api/x", "location": "cookie", "name": "s",
               "method": "GET", "type": "ruby_marshal_oob", "payload": "YQ=="}
    OK = {"status": 200, "elapsed_sec": 0.01, "length": 2, "body_sample": "ok", "body_compare": "ok"}

    def _replay(self, side_effect):
        from unittest import mock
        r = ReplayRequest()
        with mock.patch.object(r, "_send", side_effect=side_effect):
            return r.replay(dict(self.PAYLOAD))

    def test_read_timeout_on_mutated_marks_payload_sent(self):
        res = self._replay([self.OK, TimeoutError("timed out")])
        self.assertTrue(res.get("skipped"))
        self.assertTrue(res.get("payload_sent"))
        self.assertIn("timed out", res["reason"])

    def test_timeout_on_baseline_is_not_sent(self):
        res = self._replay([TimeoutError("timed out")])
        self.assertTrue(res.get("skipped"))
        self.assertFalse(res.get("payload_sent", False))

    def test_connect_failure_on_mutated_is_not_sent(self):
        import urllib.error
        for err in (urllib.error.URLError(ConnectionRefusedError("refused")),
                    urllib.error.URLError(TimeoutError("timed out")),   # connect timeout
                    ConnectionRefusedError("refused")):
            with self.subTest(err=repr(err)):
                res = self._replay([self.OK, err])
                self.assertTrue(res.get("skipped"))
                self.assertFalse(res.get("payload_sent", False))


class TestSentValueIsWhatTheSlotCarries(unittest.TestCase):
    """2026-12-10: the report showed the mutation's storage form ("Payload sent: TzozMjoi…" =
    phpggc base64) although XVWA's `r` received the raw gadget `O:32:"Monolog\\…"` (Apache log).
    replay() now returns sent_value = the exact value put in the slot; it must match what really
    goes on the wire (after the one %-encoding of url_param / the cookie header)."""

    GADGET = 'O:32:"Monolog\\Handler\\SyslogUdpHandler":1:{s:9:"\x00*\x00socket";i:1;}'
    B64 = base64.b64encode(GADGET.encode("latin-1")).decode()

    def _run(self, location, name, slot_value, url):
        from unittest import mock
        from Analyze.normalize import DataNormalizer
        n = DataNormalizer(slot_value)
        candidate = n.normalize()[0]
        mutation = {"url": url, "method": "GET", "location": location, "name": name,
                    "type": "php_object", "encoding": "base64", "payload": self.B64,
                    "slot_value": slot_value, "transform_chain": n.get_transform_chain(candidate)}
        wire = []

        class _Resp:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b"page"

        def _urlopen(req, timeout=None):
            wire.append({"url": req.full_url, "cookie": dict(req.header_items()).get("Cookie", "")})
            return _Resp()

        with mock.patch.object(urllib.request, "urlopen", _urlopen):
            res = ReplayRequest().replay(mutation)
        return res, wire

    def test_url_param_sent_value_is_raw_gadget_and_matches_the_wire(self):
        res, wire = self._run("url_param", "r", 'a:2:{i:0;s:4:"XVWA";}',
                              'http://h/x/?r=a:2:{i:0;s:4:%22XVWA%22;}')
        self.assertEqual(res["sent_value"], self.GADGET)           # not the base64 storage form
        self.assertNotEqual(res["sent_value"], self.B64)
        mutated_url = wire[1]["url"]                                # [0] baseline, [1] mutated, [2] control
        self.assertIn("r=" + urllib.parse.quote(self.GADGET, safe="", encoding="latin-1"), mutated_url)

    def test_base64_cookie_sent_value_is_the_base64_the_cookie_carries(self):
        slot = base64.b64encode(b'O:4:"User":1:{s:4:"name";s:6:"wiener";}').decode()
        res, wire = self._run("cookie", "session", slot, "http://h/x")
        self.assertEqual(base64.b64decode(res["sent_value"]).decode("latin-1"), self.GADGET)
        self.assertIn("session=" + res["sent_value"], wire[1]["cookie"])

    def test_timeout_after_send_keeps_sent_value_but_baseline_failure_has_none(self):
        from unittest import mock
        r = ReplayRequest()
        ok = {"status": 200, "elapsed_sec": 0.01, "length": 2, "body_sample": "ok", "body_compare": "ok"}
        payload = {"url": "http://h/x", "location": "cookie", "name": "s", "method": "GET",
                   "type": "php_object", "payload_raw": self.GADGET}
        with mock.patch.object(r, "_send", side_effect=[ok, TimeoutError("timed out")]):
            sent = r.replay(dict(payload))
        self.assertTrue(sent.get("payload_sent"))
        self.assertEqual(sent.get("sent_value"), self.GADGET)
        with mock.patch.object(r, "_send", side_effect=[TimeoutError("timed out")]):
            not_sent = r.replay(dict(payload))
        self.assertNotIn("sent_value", not_sent)


if __name__ == "__main__":
    unittest.main(verbosity=2)
