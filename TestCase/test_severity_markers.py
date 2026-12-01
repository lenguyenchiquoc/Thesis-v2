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


if __name__ == "__main__":
    unittest.main(verbosity=2)
