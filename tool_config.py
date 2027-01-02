import difflib
import json
import math
import os
from urllib.parse import urlsplit

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.json")

_DEFAULT_TOOLS = {
    "ysoserial": "tools/java/ysoserial-all.jar",
    "phpggc": "tools/phpggc/phpggc",
    "ysonet": "tools/dotnet/ysonet.exe",
    "gopherus": "tools/gopherus/gopherus.py",
    # GitHubSecurityLab/ruby-unsafe-deserialization, vendored unmodified (tools/ruby/SOURCE.md)
    "ruby_gadgets": "tools/ruby",
}

_config_cache = None

# Every top-level key config.json may contain. Any other key is reported (once per config
# file) so a typo like "oob_wait_second" does not silently fall back to the default.
# Keys starting with "_" are free-form notes (JSON has no comments) and never reported.
_KNOWN_TOP_LEVEL_KEYS = ("tools", "oob_domain", "oob_collector_url", "oob_wait_seconds",
                         "oob_ldap_port", "replay")
_warned_config_paths = set()
# (path, message) of read/parse errors already printed: _load_raw_config runs many times per
# scan, so a broken file was reported 8 times in one run (2027-01-02). A different error
# (e.g. the file was edited and broke elsewhere) is still reported.
_warned_config_errors = set()


def _show(value) -> str:
    """A config value as the user typed it in config.json (JSON spelling: null, true,
    "10"), not Python's repr (None, True, '10'); numbers without a trailing .0."""
    if isinstance(value, float):
        # json.load accepts the non-standard NaN / Infinity / -Infinity; print them the way the
        # user typed them, not as Python's nan / inf (2027-01-02).
        if value != value:
            return "NaN"
        if value in (float("inf"), float("-inf")):
            return "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return f"{value:g}"
        except OverflowError:                 # int too large for a float (e.g. 400 digits)
            return str(value)
    return json.dumps(value, ensure_ascii=False)


def _unknown_key_msg(where: str, key: str, known) -> str:
    """'[!] config.json <where><key>: unknown key — ignored (did you mean X?)'"""
    close = difflib.get_close_matches(key, list(known), n=1)
    hint = f"did you mean {close[0]}?" if close else f"known: {', '.join(known)}"
    return f"[!] config.json {where}{key}: unknown key — ignored ({hint})"


def _config_path() -> str:
    return os.environ.get("ETHICALQUOC_CONFIG", DEFAULT_CONFIG_PATH)


def config_source() -> str:
    """The config file this process reads, for the "[+] Replay settings" log line."""
    path = _config_path()
    return path if os.path.exists(path) else f"{path} (not found — built-in defaults)"


def _warn_config_error_once(config_path: str, message: str) -> None:
    if (config_path, message) not in _warned_config_errors:
        _warned_config_errors.add((config_path, message))
        print(message)


def _load_raw_config() -> dict:
    config_path = _config_path()
    if not os.path.exists(config_path):
        return {}
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        _warn_config_error_once(config_path, f"[!] Failed to read config at {config_path}: {e} — "
                                f"using built-in defaults for ALL settings (tools, OOB, replay)")
        return {}
    if not isinstance(raw, dict):
        _warn_config_error_once(config_path, f"[!] Config at {config_path} must be a JSON object — "
                                f"using built-in defaults for ALL settings (tools, OOB, replay)")
        return {}
    # Called many times per scan, so report unknown keys only once per config file.
    if config_path not in _warned_config_paths:
        _warned_config_paths.add(config_path)
        for key in raw:
            if key not in _KNOWN_TOP_LEVEL_KEYS and not key.startswith("_"):
                print(_unknown_key_msg("", key, _KNOWN_TOP_LEVEL_KEYS))
    return raw


def _tool_overrides(raw: dict) -> dict:
    """Valid per-tool path overrides from config.json "tools". A non-string path (number,
    null, ...) is reported and the built-in path kept; "" stays valid = tool disabled."""
    overrides = raw.get("tools")
    if overrides is None:
        return {}
    if not isinstance(overrides, dict):
        print('[!] config.json "tools" must be an object — using built-in tool paths')
        return {}
    valid = {}
    for name, path in overrides.items():
        if name not in _DEFAULT_TOOLS:
            print(_unknown_key_msg("tools.", name, _DEFAULT_TOOLS))
        elif not isinstance(path, str):
            print(f"[!] config.json tools.{name}={_show(path)}: must be a path string — "
                  f"using default {_DEFAULT_TOOLS[name]}")
        else:
            valid[name] = path
    return valid


def get_tool_path(name: str) -> str:
    global _config_cache
    if _config_cache is None:
        _config_cache = {**_DEFAULT_TOOLS, **_tool_overrides(_load_raw_config())}

    path = _config_cache.get(name, "")
    if not path:
        return ""
    if os.path.isabs(path):
        return path
    return os.path.join(PROJECT_ROOT, path)


_oob_override = None


def set_oob_override(domain) -> None:
    """Per-scan runtime override for the OOB domain (e.g. typed in the extension UI),
    taking precedence over the env var and config.json so users don't have to edit a
    file each run. Pass a falsy value to clear it. Note: process-global — assumes one
    scan at a time, which is how the extension/serve bridge is used."""
    global _oob_override
    _oob_override = domain.strip() if isinstance(domain, str) and domain.strip() else None


_INTERNAL_COLLECTOR_URL = "http://127.0.0.1:9000"


def get_oob_domain() -> str:
    """The OOB callback base the scanner embeds in payloads.

    Precedence: UI override (set_oob_override) > env > config.json 'oob_domain' >
    the INTERNAL self-hosted collector (derived from the collector URL). So if the user
    sets an OOB domain it is used; if they set nothing, callbacks go to our own
    collector on localhost instead of any external service."""
    if _oob_override:
        return _oob_override

    env_value = os.environ.get("ETHICALQUOC_OOB_DOMAIN")
    if env_value:
        return env_value

    raw = _load_raw_config()
    value = raw.get("oob_domain")
    if isinstance(value, str) and value.strip():
        return value.strip()

    return _internal_oob_base()


def _internal_oob_base() -> str:
    """host:port of the configured collector (used as the default OOB base)."""
    collector = get_oob_collector_url()
    if not collector:
        return ""
    netloc = urlsplit(collector).netloc
    return netloc


def get_oob_collector_url() -> str:
    """Where the scanner polls for OOB hits (the self-hosted collector's HTTP API).
    Separate from the embedded OOB *domain*: the domain is what the target calls back
    to (may be a public host / ngrok / VPS), while this is where WE read the hit log —
    often http://127.0.0.1:9000 even when the domain is public, if the collector runs
    locally. Defaults to the internal collector; set to empty in config.json to disable
    OOB auto-confirmation entirely."""
    env_value = os.environ.get("ETHICALQUOC_OOB_COLLECTOR")
    if env_value:
        return env_value
    raw = _load_raw_config()
    value = raw.get("oob_collector_url")
    if value is None:
        return _INTERNAL_COLLECTOR_URL
    if not isinstance(value, str):
        print(f"[!] config.json oob_collector_url={_show(value)}: must be a URL string "
              f"(e.g. \"{_INTERNAL_COLLECTOR_URL}\") — using default {_INTERNAL_COLLECTOR_URL}")
        return _INTERNAL_COLLECTOR_URL
    return value.strip()                     # "" stays valid = OOB auto-confirm disabled


def format_oob_token(base: str, token: str) -> str:
    """Per-vector OOB callback address embedded in a payload, given the base and a
    unique token. Picks the form the collector can actually read the token from:
      - real domain (has a dot, no port, e.g. abc.oast.fun) -> SUBDOMAIN form
        '<token>.<base>' (collector reads the leftmost DNS label);
      - IP or host:port (internal localhost collector, e.g. 127.0.0.1:9000) -> PATH form
        '<base>/<token>' (an IP takes no subdomain; collector falls back to the first
        path segment for HTTP-only callbacks)."""
    base = base.strip().rstrip('/')
    if not base:
        return token
    if _looks_like_ip_or_hostport(base):
        return f"{base}/{token}"
    return f"{token}.{base}"


def _oob_ldap_port() -> int:
    """TCP port of the collector's raw-LDAP catcher (JNDI/fastjson callbacks). Must match the
    collector's --ldap-port. Override via env ETHICALQUOC_OOB_LDAP_PORT or config 'oob_ldap_port'."""
    env_value = os.environ.get("ETHICALQUOC_OOB_LDAP_PORT")
    if env_value:
        port = _parse_port(env_value)
        if port is not None:
            return port
        print(f"[!] env ETHICALQUOC_OOB_LDAP_PORT={env_value!r}: must be a port 1-65535 — ignored")
    value = _load_raw_config().get("oob_ldap_port")
    if value is None:
        return _DEFAULT_OOB_LDAP_PORT
    port = _parse_port(value)
    if port is not None:
        return port
    print(f"[!] config.json oob_ldap_port={_show(value)}: must be a port 1-65535 — "
          f"using default {_DEFAULT_OOB_LDAP_PORT}")
    return _DEFAULT_OOB_LDAP_PORT


_DEFAULT_OOB_LDAP_PORT = 1389


def _parse_port(value):
    """int 1..65535 from an int or a digit string (env vars are always strings, and a
    quoted "1389" in config.json was accepted before); None if invalid. bool is rejected
    (True would otherwise be port 1)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, int) and 1 <= value <= 65535:
        return value
    return None


def get_oob_ldap_target() -> str:
    """JNDI/LDAP callback target for ldap:// gadgets (fastjson/Jackson). Same host + per-vector
    token as get_oob_domain(), but on the collector's LDAP port instead of its HTTP port — the
    raw-LDAP catcher listens there, so the lookup gets answered instead of hanging on the HTTP port:

        host.docker.internal:9000/<token>  ->  host.docker.internal:1389/<token>
        <token>.abc.oast.fun               ->  <token>.abc.oast.fun   (real OOB provider, ldap:389)
    """
    base = (get_oob_domain() or "").strip()
    if not base:
        return ""
    if '/' in base:
        hostport, tail = base.split('/', 1)
        tail = '/' + tail
    else:
        hostport, tail = base, ''
    if ':' in hostport:                      # internal host:port form -> swap the port
        host = hostport.rsplit(':', 1)[0]
        return f"{host}:{_oob_ldap_port()}{tail}"
    return base                              # real-domain subdomain form -> leave as-is


def _looks_like_ip_or_hostport(base: str) -> bool:
    if ':' in base:
        return True
    labels = base.split('.')
    return len(labels) == 4 and all(lbl.isdigit() for lbl in labels)


# Replay oracle thresholds (Replay/replay_request.py _compare). Defaults are the values the
# tool was evaluated with — a config.json without a "replay" section, or with any key
# missing/invalid, behaves exactly as before. Changing them changes what gets flagged.
_DEFAULT_REPLAY = {
    # mutated response at least this many seconds slower than baseline -> time-based strong
    "time_delay_threshold_sec": 4.0,
    # body similarity (0..1) for "small localized content diff" and for the control-probe downgrade
    "content_similarity_threshold": 0.8,
    # |mutated-baseline| / baseline length above this ratio -> "length changed significantly"
    "length_change_ratio": 0.5,
    # per-request HTTP timeout for baseline / mutated / control
    "request_timeout_sec": 10.0,
}


# Largest wait every OS accepts: Windows socket timeouts stop at INT_MAX ms (2147483 s —
# 2147484 raises OverflowError); Linux takes more. Above it (or Infinity) the request /
# time.sleep raised OverflowError and the whole scan crashed (2027-01-02).
_MAX_WAIT_SEC = 2147483


def _finite_float(value):
    """float(value), or None for NaN / Infinity / an int too large for a float. json.load
    accepts the non-standard NaN / Infinity, so they reach the checks as real numbers."""
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def get_replay_settings() -> dict:
    """Replay thresholds from config.json's "replay" section, validated key by key: a bad
    value is reported and replaced by its default, never silently used."""
    settings = dict(_DEFAULT_REPLAY)
    section = _load_raw_config().get("replay")
    if section is None:
        return settings
    if not isinstance(section, dict):
        print('[!] config.json "replay" must be an object — using built-in replay defaults')
        return settings

    for key, value in section.items():
        if key.startswith("_"):               # free-form note, same rule as top level
            continue
        if key not in _DEFAULT_REPLAY:
            print(_unknown_key_msg("replay.", key, _DEFAULT_REPLAY))
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            print(f'[!] config.json replay.{key}={_show(value)}: must be a number — '
                  f'using default {_show(_DEFAULT_REPLAY[key])}')
            continue
        typed, value = value, _finite_float(value)
        if value is None:
            print(f'[!] config.json replay.{key}={_show(typed)}: must be a finite number — '
                  f'using default {_show(_DEFAULT_REPLAY[key])}')
            continue
        valid = 0 < value <= 1 if key == "content_similarity_threshold" else value > 0
        if not valid:
            rule = "between 0 (exclusive) and 1" if key == "content_similarity_threshold" else "> 0"
            print(f'[!] config.json replay.{key}={_show(typed)}: must be {rule} — '
                  f'using default {_show(_DEFAULT_REPLAY[key])}')
            continue
        if key == "request_timeout_sec" and value > _MAX_WAIT_SEC:
            print(f'[!] config.json replay.{key}={_show(typed)}: must be <= {_MAX_WAIT_SEC} '
                  f'(largest timeout every OS accepts) — using default {_show(_DEFAULT_REPLAY[key])}')
            continue
        settings[key] = value

    if settings["time_delay_threshold_sec"] >= settings["request_timeout_sec"]:
        print(f'[!] config.json replay: time_delay_threshold_sec ({_show(settings["time_delay_threshold_sec"])}) '
              f'>= request_timeout_sec ({_show(settings["request_timeout_sec"])}) — a mutated request is cut '
              f'off by the timeout before it can exceed the delay threshold, so the time-based signal '
              f'can never fire. Raise request_timeout_sec above the threshold.')
    return settings


def format_replay_settings(values: dict) -> str:
    """'time_delay_threshold_sec=4 | ... | request_timeout_sec=10' in config.json spelling."""
    return " | ".join(f"{key}={_show(value)}" for key, value in values.items())


_DEFAULT_OOB_WAIT_SECONDS = 6.0


def get_oob_wait_seconds() -> float:
    """Seconds to wait after replay before polling the collector — OOB callbacks are
    asynchronous and can lag the request that triggered them."""
    value = _load_raw_config().get("oob_wait_seconds")
    if value is None:
        return _DEFAULT_OOB_WAIT_SECONDS
    # Same rules as the "replay" section: a bad value is reported and replaced by the
    # default, never silently used. 0 is allowed (= poll immediately, no wait).
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        print(f'[!] config.json oob_wait_seconds={_show(value)}: must be a number — '
              f'using default {_show(_DEFAULT_OOB_WAIT_SECONDS)}')
        return _DEFAULT_OOB_WAIT_SECONDS
    wait = _finite_float(value)
    if wait is None:
        print(f'[!] config.json oob_wait_seconds={_show(value)}: must be a finite number — '
              f'using default {_show(_DEFAULT_OOB_WAIT_SECONDS)}')
        return _DEFAULT_OOB_WAIT_SECONDS
    if wait < 0:
        print(f'[!] config.json oob_wait_seconds={_show(value)}: must be >= 0 — '
              f'using default {_show(_DEFAULT_OOB_WAIT_SECONDS)}')
        return _DEFAULT_OOB_WAIT_SECONDS
    if wait > _MAX_WAIT_SEC:
        print(f'[!] config.json oob_wait_seconds={_show(value)}: must be <= {_MAX_WAIT_SEC} '
              f'(largest wait every OS accepts) — using default {_show(_DEFAULT_OOB_WAIT_SECONDS)}')
        return _DEFAULT_OOB_WAIT_SECONDS
    return wait
