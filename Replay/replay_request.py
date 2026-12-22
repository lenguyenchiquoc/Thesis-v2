import base64
import difflib
import gzip
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import cast

from Utility import signatures
from Utility.schemas import HttpProbeSample, Mutation, RequestContext, ReplayResult, ReplaySkipped
from Utility.transforms import TransformError, rebuild
from tool_config import get_replay_settings


class ReplayRequest:
    ERROR_KEYWORDS = [
        "exception", "stack trace", "stacktrace", "traceback",
        "fatal error", "unserialize()", "objectinputstream",
        "invalidclassexception", "classnotfoundexception",
        "yaml.constructor", "pickle.unpicklingerror", "syntaxerror",
        "internal server error", "500 internal", "segmentation fault",
    ]

    DESER_SPECIFIC_MARKERS = (
        "unserialize()", "objectinputstream", "invalidclassexception",
        "classnotfoundexception", "yaml.constructor", "pickle.unpicklingerror",
    )

    def __init__(self, timeout: float | None = None, verify_tls: bool = True):
        # Thresholds come from config.json "replay" (tool_config.get_replay_settings); their
        # defaults live ONLY in tool_config._DEFAULT_REPLAY — no copy here to drift from.
        settings = get_replay_settings()
        self.TIME_DELAY_THRESHOLD_SEC = settings["time_delay_threshold_sec"]
        self.CONTENT_DIFF_SIMILARITY_THRESHOLD = settings["content_similarity_threshold"]
        self.LENGTH_CHANGE_RATIO = settings["length_change_ratio"]
        self.timeout = timeout if timeout is not None else settings["request_timeout_sec"]
        self.verify_tls = verify_tls

    def replay(self, payload: Mutation) -> ReplayResult:
        url = cast("str | None", payload.get("url"))
        location = cast("str | None", payload.get("location"))
        name = cast("str | None", payload.get("name"))
        method = (cast("str | None", payload.get("method")) or "GET").upper()
        if location in ("body", "form_body") and method == "GET":
            method = "POST"

        if not url or not location or not name:
            return self._skip_result(payload, "Missing url/location/name — cannot reconstruct request")

        try:
            raw_payload = self._select_payload_value(payload)
        except TransformError as e:
            return self._skip_result(payload, f"Cannot faithfully rebuild the request slot: {e}")
        if raw_payload is None:
            return self._skip_result(payload, "No usable payload value found")

        comparison_value = self._decode_raw_value(payload)
        request_context = cast("RequestContext | None", payload.get("request_context"))

        try:
            baseline = self._send(url, method, location, name, value=None, request_context=request_context)
        except (urllib.error.URLError, OSError, ValueError) as e:
            return self._skip_result(payload, f"Request failed: {e}")
        try:
            mutated = self._send(url, method, location, name, value=raw_payload, request_context=request_context)
        except TimeoutError as e:
            # Bug R (2026-12-05): urllib wraps connect/send failures in URLError; a BARE
            # TimeoutError is raised while waiting for the response, i.e. the payload already
            # reached the server (e.g. a sink hanging on its own outbound call). Still skipped —
            # there is no response to compare — but payload_sent lets its OOB token be polled.
            skipped = self._skip_result(
                payload, f"Request failed: {e} (no response within {self.timeout}s — the payload "
                         f"was sent, so an OOB callback can still confirm it)")
            skipped["payload_sent"] = True
            skipped["sent_value"] = raw_payload
            return skipped
        except (urllib.error.URLError, OSError, ValueError) as e:
            return self._skip_result(payload, f"Request failed: {e}")

        control = None
        try:
            control = self._control_probe(url, method, location, name, payload, request_context)
        except (urllib.error.URLError, OSError, ValueError):
            control = None

        indicators, strong_signal = self._compare(baseline, mutated, comparison_value, control)
        baseline.pop("body_compare", None)
        # mutated keeps body_compare (2026-12-20): severity escalation must read the same
        # COMPARE_BODY_LIMIT window _compare judged, not the 800-char copy serve writes to the
        # report. serve.py never copies it into the report (attempts list status/length/body_sample).

        return {
            "url": url,
            "method": method,
            "location": location,
            "name": name,
            "payload_type": cast("str | None", payload.get("type")),
            "baseline": baseline,
            "mutated": mutated,
            "control": {"status": control["status"], "length": control["length"]} if control else None,
            "indicators": indicators,
            "signal": "strong" if strong_signal else "weak",
            "sent_value": raw_payload,
        }

    def replay_all(self, payloads: list[Mutation]) -> list[ReplayResult]:
        return [self.replay(p) for p in payloads if "error" not in p]

    REWRAPPABLE_OPS = {"url", "base64", "base64_gzip", "hex"}

    CONTROL_JUNK = "control_probe_not_a_serialized_object_0123456789abcdef"

    def _make_control_value(self, payload: Mutation) -> str:
        transform_chain = cast("list[dict] | None", payload.get("transform_chain"))
        slot_value = cast("str | None", payload.get("slot_value"))
        try:
            if transform_chain is not None and slot_value is not None:
                return rebuild(slot_value, transform_chain, self.CONTROL_JUNK)
            encoding_chain = cast("list[str] | None", payload.get("encoding_chain")) or []
            if encoding_chain and all(op in self.REWRAPPABLE_OPS for op in encoding_chain):
                return self._reapply_encoding_chain(self.CONTROL_JUNK, encoding_chain)
        except Exception:
            pass
        return self.CONTROL_JUNK

    def _control_probe(self, url, method, location, name, payload, request_context):
        if not hasattr(self, "_control_cache"):
            self._control_cache = {}
        key = (url, location, name)
        if key in self._control_cache:
            return self._control_cache[key]
        value = self._make_control_value(payload)
        sample = self._send(url, method, location, name, value=value, request_context=request_context)
        self._control_cache[key] = sample
        return sample

    def _select_payload_value(self, payload: Mutation) -> str | None:
        raw_value = self._decode_raw_value(payload)
        if raw_value is None:
            return None

        transform_chain = cast("list[dict] | None", payload.get("transform_chain"))
        if transform_chain is not None:
            slot_value = cast("str | None", payload.get("slot_value"))
            if slot_value is None:
                raise TransformError("mutation carries a transform_chain but no slot_value")
            return rebuild(slot_value, transform_chain, raw_value)

        encoding_chain = cast("list[str] | None", payload.get("encoding_chain")) or []
        if encoding_chain and all(op in self.REWRAPPABLE_OPS for op in encoding_chain):
            return self._reapply_encoding_chain(raw_value, encoding_chain)
        return raw_value

    def _decode_raw_value(self, payload: Mutation) -> str | None:
        encoding = cast("str | None", payload.get("encoding"))
        b64_payload = cast("str | None", payload.get("payload"))
        payload_raw = cast("str | None", payload.get("payload_raw"))

        if encoding == "base64" and b64_payload:
            try:
                return base64.b64decode(b64_payload).decode("latin-1")
            except Exception:
                return payload_raw or b64_payload
        return payload_raw or b64_payload

    def _reapply_encoding_chain(self, value: str, chain: list[str]) -> str:
        current = value
        for op in reversed(chain):
            if op == "base64":
                current = base64.b64encode(current.encode("latin-1")).decode("ascii")
            elif op == "base64_gzip":
                compressed = gzip.compress(current.encode("latin-1"))
                current = base64.b64encode(compressed).decode("ascii")
            elif op == "hex":
                current = current.encode("latin-1").hex()
            elif op == "url":
                current = urllib.parse.quote(current, safe="", encoding="latin-1")
        return current

    # Never forwarded from the HAR: content-length/host are recomputed, accept-encoding would make the
    # server gzip the reply (urllib does not inflate), and the conditional If-None-Match /
    # If-Modified-Since turn every baseline AND mutated reply into an empty 304 (bug E, 2026-11-21).
    DROPPED_REQUEST_HEADERS = ("content-length", "host", "accept-encoding",
                               "if-none-match", "if-modified-since")

    # Content-Types whose body is raw bytes. The HAR stores such a body one char per byte
    # (\xac\xed -> "¬í"), so it must go back out as latin-1; UTF-8 would turn 0xAC into C2 AC
    # and corrupt the stream (bug A, 2026-11-21 — Java baseline "invalid stream header: C2ACC3AD").
    BINARY_CONTENT_TYPES = ("octet-stream", "x-java-serialized-object", "x-java-object",
                            "msgpack", "x-protobuf", "x-python-pickle", "x-ruby-marshal")

    # Leading bytes of a serialized stream no text body ever starts with — fallback for a binary
    # body whose Content-Type is missing or mislabelled (e.g. raw pickle sent as text/plain).
    BINARY_BODY_MAGIC = tuple(
        signatures.JAVA_MAGIC_BYTES + signatures.PICKLE_MAGIC_BYTES
        + signatures.RUBY_MAGIC_BYTES + signatures.DOTNET_MAGIC_BYTES
    )
    _CHARSET_RE = re.compile(r'charset\s*=\s*"?([A-Za-z0-9._:-]+)', re.IGNORECASE)

    @classmethod
    def _encode_context_body(cls, body: str, headers: dict) -> bytes:
        """Turn the original HAR body (a str) back into the bytes the browser sent, for the
        baseline/context request. The HAR mixes real text (Vietnamese 'ẻ' U+1EBB in a JSON body)
        with one-char-per-byte binary dumps ("¬í" = AC ED), so the choice comes from the request
        itself, in this order:
          1. an explicit `charset=` -> that codec (iso-8859-1 -> latin-1, utf-8 -> UTF-8, ...)
          2. a binary Content-Type (no charset)  -> latin-1, byte-exact
          3. body starts with a known serialized-stream magic -> latin-1 (mislabelled binary)
          4. otherwise -> UTF-8 (JSON / form / modern web default; GAP A 2026-11-06)
        Any step whose codec cannot represent the string falls through to UTF-8."""
        content_type = next((v for k, v in headers.items() if k.lower() == "content-type"), "") or ""

        m = cls._CHARSET_RE.search(content_type)
        if m:
            try:
                return body.encode(m.group(1))
            except (LookupError, UnicodeEncodeError):
                return body.encode("utf-8")  # unknown codec / chars outside the declared charset

        try:
            as_bytes = body.encode("latin-1")
        except UnicodeEncodeError:
            return body.encode("utf-8")  # has chars > 0xFF, so it was never a one-char-per-byte dump

        if any(t in content_type.lower() for t in cls.BINARY_CONTENT_TYPES):
            return as_bytes
        if as_bytes.startswith(cls.BINARY_BODY_MAGIC):
            return as_bytes
        return body.encode("utf-8")

    def _send(
        self, url: str, method: str, location: str, name: str, value: str | None,
        request_context: "RequestContext | None" = None,
    ) -> HttpProbeSample:
        request_context = request_context or {}
        headers = {
            k: v for k, v in (request_context.get("headers") or {}).items()
            if k.lower() not in self.DROPPED_REQUEST_HEADERS and not k.startswith(":")
        }
        headers.setdefault("User-Agent", "EthicalQuoc/replay")
        cookies = dict(request_context.get("cookies") or {})
        ctx_body = request_context.get("body")
        body = self._encode_context_body(ctx_body, headers) if isinstance(ctx_body, str) else None
        target_url = url

        if location == "cookie":
            if value is not None:
                cookies[name] = value
        elif location == "header":
            if value is not None:
                headers[name] = value
        elif location in ("query", "url_param"):
            if value is not None:
                parsed = urllib.parse.urlsplit(url)
                encoded_value = urllib.parse.quote(value, safe="", encoding="latin-1")
                new_query = self._replace_pair(parsed.query, name, encoded_value)
                target_url = urllib.parse.urlunsplit(
                    (parsed.scheme, parsed.netloc, parsed.path, new_query, parsed.fragment)
                )
        elif location in ("body", "form_body"):
            if value is not None:
                content_type = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
                if "multipart/" in content_type.lower():
                    raise ValueError("multipart form bodies cannot be rebuilt faithfully yet")
                encoded_value = urllib.parse.quote(value, safe="", encoding="latin-1")
                original_body = body.decode("utf-8") if body else ""
                body = self._replace_pair(original_body, name, encoded_value).encode("utf-8")
                if not content_type:
                    headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif location == "raw_body":
            if value is not None:
                body = value.encode("latin-1")

        is_testing_cookie_header = location == "header" and name.lower() == "cookie"
        if cookies and not is_testing_cookie_header:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())

        req = urllib.request.Request(target_url, data=body, headers=headers, method=method)

        start = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                elapsed = time.monotonic() - start
                raw = resp.read()
                return {
                    "status": resp.status,
                    "elapsed_sec": round(elapsed, 3),
                    "length": len(raw),
                    "body_sample": raw[:2000].decode("utf-8", errors="replace"),
                    "body_compare": raw[:self.COMPARE_BODY_LIMIT].decode("utf-8", errors="replace"),
                }
        except urllib.error.HTTPError as e:
            elapsed = time.monotonic() - start
            raw = e.read()
            return {
                "status": e.code,
                "elapsed_sec": round(elapsed, 3),
                "length": len(raw),
                "body_sample": raw[:2000].decode("utf-8", errors="replace"),
                "body_compare": raw[:self.COMPARE_BODY_LIMIT].decode("utf-8", errors="replace"),
            }

    @staticmethod
    def _replace_pair(raw: str, name: str, encoded_value: str) -> str:
        parts = raw.split("&") if raw else []
        for i, part in enumerate(parts):
            key = part.split("=", 1)[0]
            if urllib.parse.unquote_plus(key) == name:
                parts[i] = f"{key}={encoded_value}"
                return "&".join(parts)
        parts.append(f"{urllib.parse.quote(name, safe='')}={encoded_value}")
        return "&".join(parts)

    # Internal, deliberately NOT in config.json: how many characters of a body are compared.
    COMPARE_BODY_LIMIT = 20000

    VOLATILE_PATTERNS = [
        re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?"),
        re.compile(r"\b\d{13}\b"),
    ]

    # Per-render anti-CSRF tokens and CSP nonces (2026-12-10, RailsGoat: the benign Marshal helper got
    # the same login page back with only a new `authenticity_token`, and content-diff called it strong —
    # the risk note ~2727 foresaw). Only the VALUE is masked, only for well-known token names, so any
    # other change on the page (an admin link, a hidden `role` field) still counts.
    _CSRF_NAMES = (r"(?:authenticity_token|csrf|_csrf|csrf[-_]?token|csrftoken|csrfmiddlewaretoken"
                   r"|__RequestVerificationToken|_token|xsrf|_xsrf|xsrf[-_]?token)")
    VOLATILE_TOKEN_PATTERNS = [
        # name="…" … value|content="TOKEN"  (Rails, PortSwigger, Django, Laravel, <meta name="csrf-token">)
        (re.compile(r"""(?i)(\bname\s*=\s*["']%s["'][^>]*?\b(?:value|content)\s*=\s*["'])[^"']*""" % _CSRF_NAMES),
         r"\1<volatile>"),
        # value="TOKEN" … name="…"  (attribute order reversed, e.g. ASP.NET __RequestVerificationToken)
        (re.compile(r"""(?i)(\b(?:value|content)\s*=\s*["'])[^"']*(["'][^>]*?\bname\s*=\s*["']%s["'])""" % _CSRF_NAMES),
         r"\1<volatile>\2"),
        # "csrfToken":"TOKEN" in a JSON body
        (re.compile(r"""(?i)("%s"\s*:\s*")[^"]*""" % _CSRF_NAMES), r"\1<volatile>"),
        # <script nonce="…">, <style nonce="…">
        (re.compile(r"""(?i)(\bnonce\s*=\s*["'])[^"']*"""), r"\1<volatile>"),
    ]

    def _strip_volatile(self, text: str) -> str:
        for pattern in self.VOLATILE_PATTERNS:
            text = pattern.sub("<volatile>", text)
        for pattern, repl in self.VOLATILE_TOKEN_PATTERNS:
            text = pattern.sub(repl, text)
        return text

    @staticmethod
    def _reflection_normalize(s: str) -> str:
        s = re.sub(r"\\u[0-9a-fA-F]{4}", "", s)
        s = s.replace('\\"', '"').replace("\\\\", "\\")
        return re.sub(r"[^A-Za-z0-9]", "", s)

    def _is_mere_reflection(self, mutated_body: str, injected_value: str | None) -> bool:
        if not injected_value:
            return False
        unescaped = mutated_body.replace('\\"', '"')
        if injected_value in mutated_body or injected_value in unescaped:
            return True
        inj = re.sub(r"\s+", "", injected_value)
        if len(inj) >= 12 and inj in re.sub(r"\s+", "", unescaped):
            return True
        norm_inj = self._reflection_normalize(injected_value)
        if len(norm_inj) >= 12 and norm_inj in self._reflection_normalize(mutated_body):
            return True
        return False

    OBJECT_REPR_PATTERNS = [
        re.compile(r"#<([A-Z]\w*(?:::[A-Z]\w*)*)"),
        re.compile(r"<([\w.]+) object at 0x[0-9a-f]+>"),
    ]

    @classmethod
    def _new_object_classes(cls, base_text: str, mutated_text: str) -> set[str]:
        def classes(t: str) -> set[str]:
            return {m.group(1) for p in cls.OBJECT_REPR_PATTERNS for m in p.finditer(t)}
        return classes(mutated_text) - classes(base_text)

    def _compare(
        self, baseline: HttpProbeSample, mutated: HttpProbeSample, injected_value: str | None = None,
        control: HttpProbeSample | None = None,
    ) -> tuple[list[str], bool]:
        indicators = []
        strong_signal = False

        # Keyword/marker scan reads body_compare (same response, COMPARE_BODY_LIMIT window) like the
        # content-diff branch below (2026-12-07). With body_sample[:2000] the PortSwigger "Apache
        # Commons" lab's "java.lang.ClassNotFoundException" at char ~2403 was never seen, so the
        # control probe wrongly downgraded it to weak. Falls back to body_sample when absent.
        mutated_lower = (mutated.get("body_compare") or mutated["body_sample"]).lower()
        baseline_lower = (baseline.get("body_compare") or baseline["body_sample"]).lower()
        error_hits = [kw for kw in self.ERROR_KEYWORDS if kw in mutated_lower]
        # Only error keywords that appear in the mutated response but NOT already in the
        # baseline count as mutation-induced. A keyword present in BOTH is a constant
        # endpoint error (e.g. a Java endpoint that always 500s with "objectinputstream"
        # regardless of input) — the mutation changed nothing, so it must not raise strong.
        new_error_hits = [kw for kw in error_hits if kw not in baseline_lower]

        clean_rejection = (400 <= mutated["status"] < 500) and not error_hits

        delay_delta = mutated["elapsed_sec"] - baseline["elapsed_sec"]
        if delay_delta >= self.TIME_DELAY_THRESHOLD_SEC:
            indicators.append(
                f"Time-based: mutated response {delay_delta:.2f}s slower than baseline"
            )
            strong_signal = True

        if mutated["status"] != baseline["status"]:
            suffix = " (clean client rejection — weak)" if clean_rejection else ""
            indicators.append(
                f"Status code changed: baseline={baseline['status']} mutated={mutated['status']}{suffix}"
            )
            if not clean_rejection:
                strong_signal = True

        base_cmp = baseline.get("body_compare") or baseline["body_sample"]
        mut_cmp = mutated.get("body_compare") or mutated["body_sample"]
        # Computed once and labelled on EVERY indicator it applies to (2026-12-02): the length
        # branch already said "merely reflects … weak", but the small-length "Observation" and
        # the content-diff indicators did not, so an echo-only cookie (ref_tag) read like a real
        # behavioural change in the report even though the signal was (correctly) weak.
        reflected = self._is_mere_reflection(mut_cmp, injected_value)
        reflect_suffix = " (response merely reflects the injected payload — weak)"

        length_delta = abs(mutated["length"] - baseline["length"])
        length_changed_significantly = baseline["length"] > 0 and length_delta / baseline["length"] > self.LENGTH_CHANGE_RATIO
        if length_changed_significantly:
            if clean_rejection:
                suffix = " (clean client rejection — weak)"
            elif reflected:
                suffix = reflect_suffix
            else:
                suffix = ""
            indicators.append(
                f"Response length changed significantly: baseline={baseline['length']} mutated={mutated['length']}{suffix}"
            )
            if not clean_rejection and not reflected:
                strong_signal = True
        elif length_delta > 0 and mutated["status"] == baseline["status"] and not error_hits:
            indicators.append(
                f"Observation: response length changed by {mutated['length'] - baseline['length']:+d} bytes "
                f"(baseline={baseline['length']} mutated={mutated['length']}, same status {mutated['status']})"
                + (reflect_suffix if reflected else " — possible behavioral change, verify manually")
            )

        if error_hits:
            if new_error_hits:
                indicators.append(f"Error/exception disclosure in response: {new_error_hits}")
                strong_signal = True
            else:
                indicators.append(
                    f"Error/exception keywords {error_hits} present in BOTH baseline and mutated "
                    f"responses — a constant endpoint error, not triggered by this mutation "
                    f"(no mutation-induced signal — weak)"
                )

        if (
            mutated["status"] == baseline["status"]
            and not length_changed_significantly
            and not error_hits
            and mut_cmp != base_cmp
            and self._strip_volatile(mut_cmp) != self._strip_volatile(base_cmp)
        ):
            similarity = difflib.SequenceMatcher(None, base_cmp, mut_cmp).ratio()
            if similarity >= self.CONTENT_DIFF_SIMILARITY_THRESHOLD:
                indicators.append(
                    f"Response content differs in a small, localized way despite same status (similarity={similarity:.2f}) "
                    f"(baseline={base_cmp[:200]!r} mutated={mut_cmp[:200]!r})"
                    + (reflect_suffix if reflected else "")
                )
                if not reflected:
                    strong_signal = True

        new_object_classes = self._new_object_classes(base_cmp, mut_cmp)
        if new_object_classes and not reflected:
            indicators.append(
                f"Response reveals a reconstructed object of type {sorted(new_object_classes)} "
                f"not present in baseline — the server instantiated an attacker-named type "
                f"(the input was deserialized)"
            )
            strong_signal = True

        if control is not None and strong_signal:
            has_deser_marker = any(m in mutated_lower for m in self.DESER_SPECIFIC_MARKERS)
            ctrl_cmp = control.get("body_compare") or control.get("body_sample") or ""
            same_status = control["status"] == mutated["status"]
            body_sim = (
                difflib.SequenceMatcher(None, ctrl_cmp, mut_cmp).ratio()
                if ctrl_cmp and mut_cmp else 0.0
            )
            if not has_deser_marker and same_status and body_sim >= self.CONTENT_DIFF_SIMILARITY_THRESHOLD:
                strong_signal = False
                indicators.append(
                    f"Control probe (non-serialized junk) returned the same status {control['status']} and a "
                    f"near-identical body (similarity={body_sim:.2f}) with no deserializer-specific marker — the "
                    f"server reacts the same to any invalid value, so this change is NOT deserialization-specific "
                    f"(downgraded, verify manually)"
                )

        return indicators, strong_signal

    def _skip_result(self, payload: Mutation, reason: str) -> ReplaySkipped:
        return {
            "url": cast("str | None", payload.get("url")),
            "location": cast("str | None", payload.get("location")),
            "name": cast("str | None", payload.get("name")),
            "payload_type": cast("str | None", payload.get("type")),
            "skipped": True,
            "reason": reason,
            "signal": "skipped",
        }
