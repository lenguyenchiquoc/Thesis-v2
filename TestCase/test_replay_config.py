"""
Unit test: replay thresholds read from config.json "replay" (tool_config.get_replay_settings)
and applied by ReplayRequest (2026-11-28). The user edits thresholds (e.g. time-based 4s -> 6s)
in config.json instead of the code; missing/invalid keys must fall back to the built-in
defaults so a config without the section behaves exactly as before.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import tool_config
from Replay.replay_request import ReplayRequest

DEFAULTS = {
    "time_delay_threshold_sec": 4.0,
    "content_similarity_threshold": 0.8,
    "length_change_ratio": 0.5,
    "request_timeout_sec": 10.0,
}


def sample(status=200, elapsed_sec=0.01, length=100, body_sample=""):
    return {"status": status, "elapsed_sec": elapsed_sec, "length": length, "body_sample": body_sample}


class _ConfigFile(unittest.TestCase):
    """Points ETHICALQUOC_CONFIG at a temp config.json for the duration of one test."""

    def setUp(self):
        self._old = os.environ.get("ETHICALQUOC_CONFIG")
        fd, self.path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        os.environ["ETHICALQUOC_CONFIG"] = self.path

    def tearDown(self):
        if self._old is None:
            os.environ.pop("ETHICALQUOC_CONFIG", None)
        else:
            os.environ["ETHICALQUOC_CONFIG"] = self._old
        os.remove(self.path)

    def write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def settings(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            s = tool_config.get_replay_settings()
        return s, out.getvalue()


class TestReplaySettings(_ConfigFile):
    def test_no_replay_section_gives_defaults(self):
        self.write({"oob_wait_seconds": 6})
        s, log = self.settings()
        self.assertEqual(s, DEFAULTS)
        self.assertEqual(log, "")

    def test_shipped_config_json_equals_defaults(self):
        """The repo's config.json must not change detection: its replay section == defaults."""
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        with open(os.path.join(root, "config.json"), encoding="utf-8") as f:
            shipped = json.load(f).get("replay", {})
        self.assertEqual({k: float(v) for k, v in shipped.items()}, DEFAULTS)

    def test_custom_values_are_used(self):
        self.write({"replay": {"time_delay_threshold_sec": 6, "request_timeout_sec": 15}})
        s, log = self.settings()
        self.assertEqual(s["time_delay_threshold_sec"], 6.0)
        self.assertEqual(s["request_timeout_sec"], 15.0)
        self.assertEqual(s["content_similarity_threshold"], 0.8)
        self.assertEqual(log, "")

    def test_invalid_values_fall_back_to_default_with_warning(self):
        self.write({"replay": {
            "time_delay_threshold_sec": "6",           # string
            "content_similarity_threshold": 1.5,      # out of (0, 1]
            "length_change_ratio": -1,                # not > 0
            "request_timeout_sec": True,              # bool is not a number here
        }})
        s, log = self.settings()
        self.assertEqual(s, DEFAULTS)
        for key in DEFAULTS:
            self.assertIn(f"replay.{key}", log)

    def test_unknown_key_ignored_with_warning(self):
        self.write({"replay": {"time_dealy_threshold_sec": 6}})   # typo
        s, log = self.settings()
        self.assertEqual(s, DEFAULTS)
        self.assertIn("unknown key", log)

    def test_non_object_section_gives_defaults(self):
        self.write({"replay": 6})
        s, log = self.settings()
        self.assertEqual(s, DEFAULTS)
        self.assertIn("must be an object", log)

    def test_threshold_not_below_timeout_warns(self):
        self.write({"replay": {"time_delay_threshold_sec": 12, "request_timeout_sec": 10}})
        s, log = self.settings()
        self.assertEqual(s["time_delay_threshold_sec"], 12.0)
        self.assertIn("can never fire", log)


class TestOobWaitSeconds(_ConfigFile):
    """oob_wait_seconds validated with the same rules as "replay" (2026-11-28): before, a
    negative value silently skipped the wait and a non-number silently became 6."""

    def wait(self, data):
        self.write(data)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            w = tool_config.get_oob_wait_seconds()
        return w, out.getvalue()

    def test_missing_key_gives_default(self):
        self.assertEqual(self.wait({}), (6.0, ""))

    def test_valid_values_used(self):
        self.assertEqual(self.wait({"oob_wait_seconds": 10}), (10.0, ""))
        self.assertEqual(self.wait({"oob_wait_seconds": 2.5}), (2.5, ""))

    def test_zero_allowed_means_no_wait(self):
        self.assertEqual(self.wait({"oob_wait_seconds": 0}), (0.0, ""))

    def test_negative_falls_back_with_warning(self):
        w, log = self.wait({"oob_wait_seconds": -3})
        self.assertEqual(w, 6.0)
        self.assertIn("must be >= 0", log)

    def test_non_number_falls_back_with_warning(self):
        for bad in ("abc", "6", True, [6]):
            w, log = self.wait({"oob_wait_seconds": bad})
            self.assertEqual(w, 6.0, bad)
            self.assertIn("must be a number", log, bad)

    def test_shipped_config_json_value(self):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        with open(os.path.join(root, "config.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f).get("oob_wait_seconds"), 6)


def _call(fn):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        value = fn()
    return value, out.getvalue()


class TestUnknownTopLevelKeys(_ConfigFile):
    """Point 1: a typo in a top-level key is reported once per config file."""

    def setUp(self):
        super().setUp()
        tool_config._warned_config_paths.discard(self.path)

    def test_typo_reported_with_suggestion(self):
        self.write({"oob_wait_second": 10})
        w, log = _call(tool_config.get_oob_wait_seconds)
        self.assertEqual(w, 6.0)
        self.assertIn("oob_wait_second: unknown key", log)
        self.assertIn("did you mean oob_wait_seconds?", log)

    def test_reported_only_once(self):
        self.write({"oob_wait_second": 10})
        _, first = _call(tool_config.get_oob_wait_seconds)
        _, second = _call(tool_config.get_oob_domain)
        self.assertIn("unknown key", first)
        self.assertNotIn("unknown key", second)

    def test_known_and_underscore_keys_not_reported(self):
        self.write({"_comment": "note", "oob_wait_seconds": 6, "oob_domain": "oob.test",
                    "replay": {"_note": "x"}})
        _, log = _call(tool_config.get_oob_wait_seconds)
        _, log2 = _call(tool_config.get_replay_settings)
        self.assertEqual(log + log2, "")

    def test_shipped_config_has_no_unknown_keys(self):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        with open(os.path.join(root, "config.json"), encoding="utf-8") as f:
            keys = set(json.load(f))
        self.assertTrue(keys <= set(tool_config._KNOWN_TOP_LEVEL_KEYS), keys)

    def test_non_object_config_gives_defaults(self):
        self.write([1, 2])
        w, log = _call(tool_config.get_oob_wait_seconds)
        self.assertEqual(w, 6.0)
        self.assertIn("must be a JSON object", log)


class TestOobLdapPort(_ConfigFile):
    """Point 2: oob_ldap_port must be a port 1-65535 (bool rejected; digit string kept)."""

    def setUp(self):
        super().setUp()
        self._env = os.environ.pop("ETHICALQUOC_OOB_LDAP_PORT", None)

    def tearDown(self):
        os.environ.pop("ETHICALQUOC_OOB_LDAP_PORT", None)
        if self._env is not None:
            os.environ["ETHICALQUOC_OOB_LDAP_PORT"] = self._env
        super().tearDown()

    def port(self, data):
        self.write(data)
        return _call(tool_config._oob_ldap_port)

    def test_default_and_valid(self):
        self.assertEqual(self.port({}), (1389, ""))
        self.assertEqual(self.port({"oob_ldap_port": 1390}), (1390, ""))
        self.assertEqual(self.port({"oob_ldap_port": "1391"}), (1391, ""))

    def test_invalid_values_fall_back_with_warning(self):
        for bad in (True, 0, 99999, -1, "abc", 1389.5, [1389]):
            p, log = self.port({"oob_ldap_port": bad})
            self.assertEqual(p, 1389, bad)
            self.assertIn("must be a port 1-65535", log, bad)

    def test_env_valid_wins_invalid_ignored(self):
        os.environ["ETHICALQUOC_OOB_LDAP_PORT"] = "2000"
        self.assertEqual(self.port({"oob_ldap_port": 1390}), (2000, ""))
        os.environ["ETHICALQUOC_OOB_LDAP_PORT"] = "70000"
        p, log = self.port({"oob_ldap_port": 1390})
        self.assertEqual(p, 1390)
        self.assertIn("ETHICALQUOC_OOB_LDAP_PORT", log)


class TestToolPaths(_ConfigFile):
    """Point 3: a non-string tool path no longer crashes os.path.isabs; null -> default."""

    def setUp(self):
        super().setUp()
        self._cache = tool_config._config_cache
        tool_config._config_cache = None

    def tearDown(self):
        tool_config._config_cache = self._cache
        super().tearDown()

    def tool(self, data, name="ysoserial"):
        self.write(data)
        tool_config._config_cache = None
        return _call(lambda: tool_config.get_tool_path(name))

    def default(self, name="ysoserial"):
        return os.path.join(tool_config.PROJECT_ROOT, tool_config._DEFAULT_TOOLS[name])

    def test_number_and_null_use_default_with_warning(self):
        for bad in (5, None, ["a"], True):
            p, log = self.tool({"tools": {"ysoserial": bad}})
            self.assertEqual(p, self.default(), bad)
            self.assertIn("must be a path string", log, bad)

    def test_valid_override_and_empty_string_disables(self):
        self.assertEqual(self.tool({"tools": {"ysoserial": "x/y.jar"}})[0],
                         os.path.join(tool_config.PROJECT_ROOT, "x/y.jar"))
        self.assertEqual(self.tool({"tools": {"ysoserial": ""}}), ("", ""))

    def test_unknown_tool_reported(self):
        p, log = self.tool({"tools": {"ysoserial_net": "a.exe"}})
        self.assertEqual(p, self.default())
        self.assertIn("tools.ysoserial_net: unknown key", log)

    def test_tools_not_object(self):
        p, log = self.tool({"tools": "abc"})
        self.assertEqual(p, self.default())
        self.assertIn('"tools" must be an object', log)


class TestOobCollectorUrl(_ConfigFile):
    """Point 4: a non-string collector URL is reported; "" still disables auto-confirm."""

    def setUp(self):
        super().setUp()
        self._env = os.environ.pop("ETHICALQUOC_OOB_COLLECTOR", None)

    def tearDown(self):
        if self._env is not None:
            os.environ["ETHICALQUOC_OOB_COLLECTOR"] = self._env
        super().tearDown()

    def url(self, data):
        self.write(data)
        return _call(tool_config.get_oob_collector_url)

    def test_default_valid_and_empty(self):
        self.assertEqual(self.url({}), ("http://127.0.0.1:9000", ""))
        self.assertEqual(self.url({"oob_collector_url": " http://10.0.0.5:9000 "}),
                         ("http://10.0.0.5:9000", ""))
        self.assertEqual(self.url({"oob_collector_url": ""}), ("", ""))

    def test_non_string_falls_back_with_warning(self):
        for bad in (9000, True, ["x"]):
            u, log = self.url({"oob_collector_url": bad})
            self.assertEqual(u, "http://127.0.0.1:9000", bad)
            self.assertIn("must be a URL string", log, bad)


class TestWarningsUseJsonSpelling(_ConfigFile):
    """Warnings show the value as typed in config.json (null / true / "10"), not Python's
    repr (None / True / '10'), and numbers without a trailing .0 (2026-11-28)."""

    def setUp(self):
        super().setUp()
        self._cache = tool_config._config_cache

    def tearDown(self):
        tool_config._config_cache = self._cache
        super().tearDown()

    def test_json_spelling(self):
        self.write({
            "tools": {"phpggc": None},
            "oob_ldap_port": True,
            "oob_wait_seconds": -3,
            "replay": {"request_timeout_sec": "10", "length_change_ratio": -1,
                       "time_delay_threshold_sec": 12},
        })
        tool_config._config_cache = None
        _, log = _call(lambda: (tool_config.get_tool_path("phpggc"), tool_config._oob_ldap_port(),
                                tool_config.get_oob_wait_seconds(), tool_config.get_replay_settings()))
        for expected in ("tools.phpggc=null:", "oob_ldap_port=true:", "oob_wait_seconds=-3:",
                         'replay.request_timeout_sec="10":', "replay.length_change_ratio=-1:",
                         "using default 10\n", "using default 0.5\n", "using default 6\n",
                         "time_delay_threshold_sec (12) >= request_timeout_sec (10)"):
            self.assertIn(expected, log)
        for python_spelling in ("None", "True", "'10'", "12.0", "10.0"):
            self.assertNotIn(python_spelling, log)


class TestLogOnlyAdditions(_ConfigFile):
    """2027-01-02, log only: NaN/Infinity printed as typed, a broken config reported once,
    and the "[+] Replay settings" line. Returned values are unchanged."""

    def write_text(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_show_nan_infinity_as_typed(self):
        self.assertEqual(tool_config._show(float("nan")), "NaN")
        self.assertEqual(tool_config._show(float("inf")), "Infinity")
        self.assertEqual(tool_config._show(float("-inf")), "-Infinity")
        self.assertEqual(tool_config._show(4.0), "4")
        self.assertEqual(tool_config._show(True), "true")

    def test_nan_warning_uses_json_spelling(self):
        self.write_text('{"replay": {"content_similarity_threshold": NaN}}')
        s, log = self.settings()
        self.assertEqual(s, DEFAULTS)
        self.assertIn("content_similarity_threshold=NaN:", log)
        self.assertNotIn("=nan", log)

    def test_broken_json_reported_once_with_consequence(self):
        self.write_text('{"oob_wait_seconds": 6,}')
        w, first = _call(tool_config.get_oob_wait_seconds)
        s, second = self.settings()
        _, third = _call(tool_config.get_oob_domain)
        self.assertEqual(w, 6.0)
        self.assertEqual(s, DEFAULTS)
        self.assertIn("Failed to read config", first)
        self.assertIn("ALL settings (tools, OOB, replay)", first)
        self.assertEqual(second + third, "")

    def test_different_error_same_file_reported_again(self):
        self.write_text('{"a": 1,}')
        _, first = _call(tool_config.get_oob_wait_seconds)
        self.write_text('[1, 2]')
        _, second = _call(tool_config.get_oob_wait_seconds)
        self.assertIn("Failed to read config", first)
        self.assertIn("must be a JSON object", second)

    def test_format_replay_settings(self):
        line = tool_config.format_replay_settings(
            {"time_delay_threshold_sec": 4.0, "length_change_ratio": float("inf")})
        self.assertEqual(line, "time_delay_threshold_sec=4 | length_change_ratio=Infinity")

    def test_config_source(self):
        self.assertEqual(tool_config.config_source(), self.path)
        os.environ["ETHICALQUOC_CONFIG"] = self.path + ".missing"
        self.assertIn("not found — built-in defaults", tool_config.config_source())


class TestNonFiniteAndHugeValues(_ConfigFile):
    """2027-01-02: Infinity / -Infinity / NaN (json.load accepts them) and waits too large for
    the OS crashed the scan with OverflowError; now reported and replaced by the default."""

    def write_text(self, text):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write(text)

    def test_replay_non_finite_rejected(self):
        for key in DEFAULTS:
            for bad in ("Infinity", "-Infinity", "NaN", "1" + "0" * 400):
                self.write_text('{"replay": {"%s": %s}}' % (key, bad))
                s, log = self.settings()
                self.assertEqual(s, DEFAULTS, (key, bad))
                self.assertIn(f"replay.{key}=", log, (key, bad))
                self.assertIn("must be a finite number", log, (key, bad))

    def test_timeout_above_os_limit_rejected(self):
        for bad in (2147484, 1e308):
            self.write({"replay": {"request_timeout_sec": bad}})
            s, log = self.settings()
            self.assertEqual(s["request_timeout_sec"], 10.0, bad)
            self.assertIn("must be <= 2147483", log, bad)

    def test_timeout_at_os_limit_kept(self):
        self.write({"replay": {"request_timeout_sec": 2147483}})
        s, log = self.settings()
        self.assertEqual(s["request_timeout_sec"], 2147483.0)
        self.assertEqual(log, "")

    def test_large_finite_thresholds_still_allowed(self):
        # only the two waits have an OS limit; a huge ratio / delay is odd but harmless
        self.write({"replay": {"length_change_ratio": 1e308, "time_delay_threshold_sec": 5,
                               "request_timeout_sec": 20}})
        s, log = self.settings()
        self.assertEqual(s["length_change_ratio"], 1e308)
        self.assertEqual(log, "")

    def test_oob_wait_non_finite_and_huge_rejected(self):
        for bad in ("Infinity", "NaN", "1e308", "2147484"):
            self.write_text('{"oob_wait_seconds": %s}' % bad)
            w, log = _call(tool_config.get_oob_wait_seconds)
            self.assertEqual(w, 6.0, bad)
            self.assertIn("oob_wait_seconds=", log, bad)
        self.write({"oob_wait_seconds": 2147483})
        w, log = _call(tool_config.get_oob_wait_seconds)
        self.assertEqual((w, log), (2147483.0, ""))

    def test_socket_accepts_the_limit(self):
        import socket
        with socket.socket() as sock:
            sock.settimeout(tool_config._MAX_WAIT_SEC)   # must not raise on any OS


class TestReplayRequestUsesConfig(_ConfigFile):
    def make(self, replay, **kw):
        self.write({"replay": replay})
        with contextlib.redirect_stdout(io.StringIO()):
            return ReplayRequest(**kw)

    def test_time_threshold_from_config(self):
        r = self.make({"time_delay_threshold_sec": 6, "request_timeout_sec": 15})
        _, strong = r._compare(sample(elapsed_sec=0.01), sample(elapsed_sec=5.0))
        self.assertFalse(strong, "5s slower must NOT fire when the threshold is 6s")
        indicators, strong = r._compare(sample(elapsed_sec=0.01), sample(elapsed_sec=6.5))
        self.assertTrue(strong)
        self.assertTrue(any("Time-based" in i for i in indicators))

    def test_length_ratio_from_config(self):
        base, mut = sample(length=100), sample(length=140)         # +40%
        _, strong_default = self.make({})._compare(base, mut)
        self.assertFalse(strong_default, "40% is below the default 50% ratio")
        indicators, strong = self.make({"length_change_ratio": 0.3})._compare(base, mut)
        self.assertTrue(strong)
        self.assertTrue(any("length changed significantly" in i for i in indicators))

    def test_similarity_threshold_from_config(self):
        r = self.make({"content_similarity_threshold": 0.95})
        self.assertEqual(r.CONTENT_DIFF_SIMILARITY_THRESHOLD, 0.95)

    def test_timeout_from_config_and_explicit_arg_wins(self):
        self.assertEqual(self.make({"request_timeout_sec": 20}).timeout, 20.0)
        self.assertEqual(self.make({"request_timeout_sec": 20}, timeout=3).timeout, 3)

    def test_instances_do_not_share_settings(self):
        a = self.make({"time_delay_threshold_sec": 9, "request_timeout_sec": 15})
        b = self.make({})
        self.assertEqual(a.TIME_DELAY_THRESHOLD_SEC, 9.0)
        self.assertEqual(b.TIME_DELAY_THRESHOLD_SEC, 4.0)

    def test_defaults_live_only_in_tool_config(self):
        """No second copy of the replay defaults on the class (they would drift)."""
        for attr in ("TIME_DELAY_THRESHOLD_SEC", "CONTENT_DIFF_SIMILARITY_THRESHOLD", "LENGTH_CHANGE_RATIO"):
            self.assertNotIn(attr, vars(ReplayRequest), attr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
