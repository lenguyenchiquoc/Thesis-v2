"""Ground-truth label extraction for eval Q1 — FULLY INDEPENDENT of the tool.
- Parses the HAR JSON itself (no import from Scanner/Analyze/eval; does not look at tool output).
- Enumerates every input slot: cookie (from the Cookie header), query param, request header,
  urlencoded form field, raw body (whole body; JSON bodies also walked by key).
- Marks a slot 'serialized' when a format marker from the serialization specs appears in the
  value after decoding url / base64 / hex / JSON-string layers (up to 4 deep).
- Also lists OPAQUE blobs (long base64/hex that decode to non-text and match no marker) so a human
  can review them — the regex alone is not trusted to be complete.
Slot names use the same vocabulary as labels (cookie/query/header/form_body/raw_body) only so the
two can be matched later. Values are never printed for headers like Cookie (only slot names)."""
import base64, binascii, collections, json, os, re, sys, urllib.parse

PAT = [
    ("PHP", r'(^|[;{"\s])(O:\d+:\\?"|C:\d+:\\?"|a:\d+:\{)'),
    ("Java", r'^(\xac\xed\x00\x05|rO0AB|aced0005)'),
    ("Ruby", r'^(\x04\x08|BAh|0408[0-9a-f]{4})'),
    ("Ruby", r'("\^o"\s*:|!ruby/(object|hash|struct|marshal))'),
    ("Python", r'^(\x80[\x02-\x05]|gASV|gAJ|\(dp0|ccopy_reg)|"py/(object|reduce|type)"|!!python/'),
    (".NET", r'"\$type"\s*:|^AAEAAAD/////|^\x00\x01\x00\x00\x00\xff\xff\xff\xff'),
    ("Java", r'"@(class|type)"\s*:|\[\s*"(com|org|java|javax|net)\.[A-Za-z0-9_.$]+"\s*,\s*\{'),
    ("Node", r'_\$\$ND_FUNC\$\$_'),
    ("YAML", r'!!js/|!<tag:yaml\.org,2002:js/|!!(map|binary|set|omap)\b'),
    ("Node-PP", r'"__proto__"\s*:|"constructor"\s*:\s*\{\s*"prototype"'),
]
PAT = [(t, re.compile(p, re.I if t == "Java" else 0)) for t, p in PAT]


def layers(v, depth=0, out=None):
    out = [] if out is None else out
    if not isinstance(v, str) or depth > 4 or len(out) > 60:
        return out
    out.append(v)
    t = v.strip()
    u = urllib.parse.unquote_plus(t)
    if u != t:
        layers(u, depth + 1, out)
    if re.fullmatch(r"[A-Za-z0-9+/=_-]{12,}", t):
        try:
            alt = b"-_" if ("-" in t or "_" in t) else None
            layers(base64.b64decode(t + "=" * (-len(t) % 4), altchars=alt).decode("latin-1"), depth + 1, out)
        except (binascii.Error, ValueError):
            pass
    if re.fullmatch(r"(?:[0-9a-fA-F]{2}){8,}", t):
        layers(bytes.fromhex(t).decode("latin-1"), depth + 1, out)
    if t[:1] in "{[":
        try:
            stack = [json.loads(t)]
            while stack:
                x = stack.pop()
                if isinstance(x, dict):
                    stack.extend(x.values())
                elif isinstance(x, list):
                    stack.extend(x)
                elif isinstance(x, str):
                    layers(x, depth + 1, out)
        except ValueError:
            pass
    return out


def opaque(v):
    """long base64/hex token whose decoding is mostly non-printable (could hide an unknown format)."""
    for s in layers(v):
        t = s.strip()
        if len(t) >= 24 and re.fullmatch(r"[A-Za-z0-9+/=_-]+", t):
            try:
                b = base64.b64decode(t + "=" * (-len(t) % 4), altchars=b"-_" if ("-" in t or "_" in t) else None)
            except (binascii.Error, ValueError):
                continue
            if b and sum(32 <= c < 127 for c in b) / len(b) < 0.7:
                return True
    return False


def slots(entry):
    req = entry["request"]
    url = req["url"]
    path = urllib.parse.urlsplit(url).path
    hdrs = req.get("headers", [])
    for h in hdrs:
        n = h["name"]
        if n.startswith(":"):
            continue
        if n.lower() == "cookie":
            for part in h["value"].split("; "):
                if "=" in part:
                    k, v = part.split("=", 1)
                    yield path, "cookie", k.strip(), v
        else:
            yield path, "header", n, h["value"]
    for q in req.get("queryString", []):
        yield path, "query", q["name"], q["value"]
    pd = req.get("postData") or {}
    text = pd.get("text")
    mime = (pd.get("mimeType") or "").lower()
    if text:
        if "x-www-form-urlencoded" in mime:
            for k, v in urllib.parse.parse_qsl(text, keep_blank_values=True):
                yield path, "form_body", k, v
        elif "multipart/" not in mime:
            yield path, "raw_body", "payload", text


def scan(har_path):
    data = json.load(open(har_path, encoding="utf-8"))
    res = collections.defaultdict(lambda: {"paths": set(), "types": set(), "opaque": set()})
    for e in data["log"]["entries"]:
        if not e["request"]["url"].lower().startswith(("http://", "https://")):
            continue  # websocket etc. are not HTTP inputs
        for path, loc, name, val in slots(e):
            if not isinstance(val, str) or not val:
                continue
            got = {t for s in layers(val) for t, p in PAT if p.search(s)}
            key = (loc, name if loc != "header" else name.lower())
            if got:
                res[key]["paths"].add(path); res[key]["types"] |= got
            elif opaque(val):
                res[key]["opaque"].add(path)
    return res


if __name__ == "__main__":
    base = sys.argv[1]
    for rel in sys.argv[2:]:
        r = scan(os.path.join(base, rel))
        print(f"\n== {rel}")
        if not r:
            print("   (không có dữ liệu serialized / blob mờ)")
        for (loc, name), v in sorted(r.items()):
            if v["types"]:
                ps = sorted(v["paths"])
                show = ps if loc != "cookie" else f"{len(ps)} path"
                print(f"   SERIALIZED {loc}:{name} {sorted(v['types'])} @ {show}")
            if v["opaque"]:
                print(f"   OPAQUE?    {loc}:{name} @ {len(v['opaque'])} path (kiểm tay)")
