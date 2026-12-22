"""2026-12-01: main._RCE_MARKERS contained "java.lang.runtime", a substring of
"java.lang.RuntimeException" — the most common exception in any Java error page — so a plain
500 page was raised to Critical "gadget chain reached Runtime.exec" (even on a weak signal).
The marker is now split into "java.lang.runtime'" (the InvokerTransformer message) and
"java.lang.runtime.exec" (stack frame). The REAL lab body below must still escalate."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from main import _escalate_severity  # noqa: E402

# Verbatim from the Java lab rescan (allCB/java_8081_devtools.json): CommonsCollections chain ran.
REAL_LAB_RCE_BODY = (
    '{"error":"ObjectInputStream: org.apache.commons.collections.FunctorException: '
    "InvokerTransformer: The method 'exec' on 'class java.lang.Runtime' threw an exception\"}"
)
PAYLOAD_B64 = "rO0ABXNyABFqYXZhLnV0aWwuSGFzaFNldLpEhZWWuLc0AwAAeHA="


def _attempt(body, signal="weak"):
    return [{"body": body, "payload": PAYLOAD_B64, "signal": signal, "indicators": []}]


class TestRuntimeExceptionIsNotRceEvidence(unittest.TestCase):
    def test_plain_runtime_exception_does_not_raise_to_critical(self):
        for signal in ("weak", "strong"):
            with self.subTest(signal=signal):
                sev, note = _escalate_severity(
                    "High", _attempt("HTTP 500 java.lang.RuntimeException: invalid input", signal))
                self.assertEqual(sev, "High")
                self.assertIsNone(note)

    def test_runtime_exception_stack_trace_does_not_raise(self):
        body = ("java.lang.RuntimeException: boom\n\tat com.shop.CartService.load(CartService.java:42)\n"
                "\tat java.lang.Thread.run(Thread.java:840)")
        self.assertEqual(_escalate_severity("High", _attempt(body))[0], "High")

    def test_real_lab_invoker_transformer_body_still_critical(self):
        sev, note = _escalate_severity("High", _attempt(REAL_LAB_RCE_BODY))
        self.assertEqual(sev, "Critical")
        self.assertIn("Runtime.exec", note)

    def test_runtime_exec_stack_frame_alone_is_critical(self):
        body = "java.io.IOException: Cannot run program\n\tat java.lang.Runtime.exec(Runtime.java:594)"
        self.assertEqual(_escalate_severity("High", _attempt(body))[0], "Critical")


class TestEscalationReadsCompareWindow(unittest.TestCase):
    """2026-12-20: run_pipeline fed _escalate_severity the REPORT copy of the mutated body
    (body_sample cut to 800 chars, serve.py), while _compare judged the same response on the
    20000-byte body_compare. A marker past char 800 made the attempt strong but never raised
    severity. Escalation must read the compare window; the report must still keep 800 chars."""

    def _run(self, mutated_body):
        from unittest import mock
        from Server import serve
        entry = {"vector": {"url": "http://h/", "method": "POST", "location": "raw_body", "name": "p"},
                 "fingerprint": {"type": "Java"}, "exploit_analysis": {"severity": "Medium"},
                 "normalized": [], "mutations": [{"type": "java_native", "payload": PAYLOAD_B64}]}
        replay = {"baseline": {"status": 200, "length": 10, "body_sample": "ok"},
                  "mutated": {"status": 500, "length": len(mutated_body),
                              # cut exactly as ReplayRequest._send does (replay_request.py:289-290)
                              "body_sample": mutated_body[:2000], "body_compare": mutated_body[:20000]},
                  "signal": "weak", "indicators": []}
        with mock.patch.object(serve, "HarLoader") as hl, \
             mock.patch.object(serve, "VectorFiltering"), \
             mock.patch.object(serve, "cleanfilter") as cf, \
             mock.patch.object(serve, "_analyze_one", return_value=entry), \
             mock.patch.object(serve, "get_oob_domain", return_value=None), \
             mock.patch.object(serve.ReplayRequest, "replay", return_value=replay):
            hl.return_value.parse_data.return_value = [entry["vector"]]
            cf.return_value._clean_all.return_value = [entry["vector"]]
            return serve.run_pipeline({"log": {"entries": []}}, do_replay=True)["findings"][0]

    def test_marker_past_800_chars_raises_severity(self):
        for pos in (1500, 5000):   # inside the old 2000-byte sample, and past it
            with self.subTest(pos=pos):
                f = self._run("x" * pos + "java.io.ObjectInputStream: invalid stream header")
                self.assertEqual(f["severity"], "High")
                self.assertIn("deserialization evidence", f["severity_note"])

    def test_report_still_keeps_only_800_chars(self):
        f = self._run("x" * 5000 + "java.io.ObjectInputStream")
        mutated = f["attempts"][0]["mutated"]
        self.assertEqual(len(mutated["body_sample"]), 800)
        self.assertNotIn("body_compare", mutated)

    def test_marker_past_compare_window_is_not_seen(self):
        f = self._run("x" * 20000 + "java.io.ObjectInputStream")
        self.assertEqual(f["severity"], "Medium")


if __name__ == "__main__":
    unittest.main(verbosity=2)
