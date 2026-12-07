"""2026-12-07: report stats carry run date/time + duration (started_at, finished_at, duration_seconds)."""
import io, contextlib, json, os, sys, unittest
from datetime import datetime
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from Server.serve import run_pipeline  # noqa: E402

HAR = {"log": {"version": "1.2", "entries": [{"request": {"method": "GET", "url": "https://x.test/",
       "headers": [{"name": "Cookie", "value": "s=Tzo0OiJVc2VyIjoxOntzOjQ6Im5hbWUiO3M6MToiYSI7fQ=="}]}}]}}

class TestRunTiming(unittest.TestCase):
    def test_stats_have_time_fields(self):
        with contextlib.redirect_stdout(io.StringIO()):
            s = run_pipeline(HAR, do_replay=False)["stats"]
        start = datetime.fromisoformat(s["started_at"]); end = datetime.fromisoformat(s["finished_at"])
        self.assertIsNotNone(start.tzinfo)
        self.assertLessEqual(start, end)
        self.assertGreaterEqual(s["duration_seconds"], 0)
        json.dumps(s)  # serialisable for the extension / CLI report

if __name__ == "__main__":
    unittest.main()
