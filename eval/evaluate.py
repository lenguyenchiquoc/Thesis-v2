"""Detection evaluation — Chapter IV, 4.2 (RQ1, RQ2).

Runs the detection stages (Scan -> filter -> clean -> normalize -> fingerprint;
NO replay, NO phpggc/ysoserial, so it is fast and deterministic) over the HARs listed
in eval/labels_draft.json and compares the tool's flags with the labels.

Unit = one POSITION, key (method, path, location, name). Every position a HAR carries
(a stage-1 vector with a non-empty value) is either positive (labelled) or negative.
  - label with "url":    exactly that (method, path, location, name);
  - label without "url": every position in the HAR with that (location, name)
                         (a cookie travels on every request);
  - "excluded":          same matching, but the position is left out of every count
                         (user decision 2026-12-09: Shiro rememberMe);
  - "in_eval": false:    the whole HAR is skipped (one newest HAR per lab).
A label whose position does not occur in the HAR is reported, not counted.

The tool "flags" a position when a stage-3 vector exists for it (any type). For flagged
positives the fingerprint `type` is compared with the label `type`.

  TP = flagged & positive        FP = flagged & negative
  FN = positive, not flagged     TN = negative, not flagged
  Precision = TP/(TP+FP)  Recall = TP/(TP+FN)  F1 = 2PR/(P+R)  FPR = FP/(FP+TN)

Confidence calibration: every tool-flagged position is grouped by the fingerprint
`confidence` (High/Medium/Low) of the vector whose type is kept; per level we count how many
are right (positive AND label type), positive with a wrong type, or FP. Right/wrong comes
only from the labels; the tool supplies only the confidence being judged.

A naive regex baseline ("any long base64/url-ish token is suspicious") is scored on the
same positions. Results are printed per HAR, per source_kind, and for the test set
(PortSwigger, third-party, lab-no-deser, real-site) vs the development set (webvul).

Usage:  python -I eval/evaluate.py [--har-dir results] [--labels eval/labels_draft.json]
                                   [--json-out file] [--details]
"""
import argparse
import json
import os
import re
import sys
from urllib.parse import urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from Scanner.har_loader import HarLoader
from Analyze.postfiltered import VectorFiltering
from Analyze.cleanfilter import cleanfilter
from Analyze.normalize import DataNormalizer
from Analyze.finderprint import Fingerprint

# Concrete fingerprint types (Analyze/finderprint.py:58-66); preferred over "Unknown"
# when several vectors share one position.
DESER_TYPES = {"PHP", "Java", "Python Pickle", "YAML", "DotNet", "NodeJS", "Ruby", "Wrapper"}
BASELINE_RE = re.compile(r"^[A-Za-z0-9+/=_%.\-]{16,}$")
DEV_KINDS = {"webvul"}          # used to build/fix the tool -> development set


def pos_key(method, url_or_path, location, name, is_path=False):
    path = url_or_path if is_path else urlsplit(url_or_path or "").path
    name = name or ""
    if location == "header":    # HTTP header names are case-insensitive
        name = name.lower()
    return (method or "", path, location, name)


def analyze_har(har_path):
    """Return (flags, universe, baseline, nvec):
       flags    = {position: fingerprint type}   — what the tool surfaces (stage 3+5)
       universe = {position}                     — every position the HAR carries (stage 1)
       baseline = {position}                     — the naive regex detector's flags"""
    har = json.load(open(har_path, "r", encoding="utf-8"))
    vectors = HarLoader(har_path).parse_data(har)

    universe, baseline = set(), set()
    for v in vectors:
        val = v.get("value", "")
        if isinstance(val, str) and val.strip():
            k = pos_key(v.get("method"), v.get("url"), v.get("location"), v.get("name"))
            universe.add(k)
            if BASELINE_RE.match(val):
                baseline.add(k)

    filtered = VectorFiltering({"vectors": vectors}).filter()
    cleaned = cleanfilter(filtered)._clean_all()
    flags, conf = {}, {}
    for v in cleaned:
        k = pos_key(v.get("method"), v.get("url"), v.get("location"), v.get("name"))
        try:
            fp = Fingerprint(DataNormalizer(v.get("cleaned_value", "")).normalize()).fingerprint_serial()
            t, cf = fp.get("type", "Unknown"), fp.get("confidence") or "n/a"
        except Exception:
            t, cf = "Unknown", "n/a"
        if k not in flags or (flags[k] not in DESER_TYPES and t in DESER_TYPES):
            flags[k] = t
            conf[k] = cf        # confidence of the vector whose type is kept for this position
    universe |= set(flags)
    return flags, universe, baseline, len(vectors), conf


def expand(entries, universe):
    """Label entries -> ({position: entry}, [entries whose position is not in the HAR])."""
    out, missing = {}, []
    for x in entries or []:
        loc = x.get("location")
        if "url" in x:
            k = pos_key(x.get("method"), x["url"], loc, x.get("name"), is_path=True)
            if k in universe:
                out[k] = x
            else:
                missing.append(x)
        else:
            name = pos_key("", "", loc, x.get("name"), is_path=True)[3]
            hit = [k for k in universe if k[2] == loc and k[3] == name]
            for k in hit:
                out[k] = x
            if not hit:
                missing.append(x)
    return out, missing


def ratio(a, b):
    return a / b if b else None


def metrics(c):
    p, r, fpr = ratio(c["tp"], c["tp"] + c["fp"]), ratio(c["tp"], c["tp"] + c["fn"]), ratio(c["fp"], c["fp"] + c["tn"])
    f1 = 2 * p * r / (p + r) if (p is not None and r is not None and p + r) else None
    return p, r, f1, fpr


def fmt(x):
    return "n/a" if x is None else f"{x:.3f}"


CONF_LEVELS = ("High", "Medium", "Low", "n/a")


def new_counts():
    return {"tool": dict(tp=0, fp=0, fn=0, tn=0), "base": dict(tp=0, fp=0, fn=0, tn=0),
            "positions": 0, "positives": 0, "excluded": 0, "type_ok": 0, "type_tp": 0, "hars": 0,
            # calibration of the fingerprint `confidence` over the tool's flagged positions;
            # right/wrong comes ONLY from the labels (tp_ok = positive with the label type)
            "conf": {lv: dict(flagged=0, tp_ok=0, tp_wrong_type=0, fp=0) for lv in CONF_LEVELS}}


def add(dst, src):
    for side in ("tool", "base"):
        for m in dst[side]:
            dst[side][m] += src[side][m]
    for m in ("positions", "positives", "excluded", "type_ok", "type_tp", "hars"):
        dst[m] += src[m]
    for lv in CONF_LEVELS:
        for m in dst["conf"][lv]:
            dst["conf"][lv][m] += src["conf"][lv][m]


def score_har(lab, har_path):
    flags, universe, baseline, nvec, conf = analyze_har(har_path)
    pos, miss_pos = expand(lab.get("findings"), universe)
    exc, miss_exc = expand(lab.get("excluded"), universe)
    U = universe - set(exc)
    P = set(pos) - set(exc)
    c = new_counts()
    c["hars"], c["positions"], c["positives"], c["excluded"] = 1, len(U), len(P), len(set(exc) & universe)
    detail = {"fp": [], "fn": [], "type_wrong": [], "label_not_in_har": miss_pos + miss_exc}
    for side, flagged in (("tool", set(flags) - set(exc)), ("base", baseline - set(exc))):
        flagged &= U
        c[side]["tp"] = len(flagged & P)
        c[side]["fp"] = len(flagged - P)
        c[side]["fn"] = len(P - flagged)
        c[side]["tn"] = len(U - P - flagged)
        if side == "tool":
            detail["fp"] = sorted((k, flags[k]) for k in flagged - P)
            detail["fn"] = sorted(P - flagged)
            for k in sorted(flagged & P):
                c["type_tp"] += 1
                if flags[k] == pos[k].get("type"):
                    c["type_ok"] += 1
                else:
                    detail["type_wrong"].append((k, pos[k].get("type"), flags[k]))
            for k in flagged:
                lv = conf.get(k, "n/a")
                lv = lv if lv in c["conf"] else "n/a"
                row = c["conf"][lv]
                row["flagged"] += 1
                if k not in P:
                    row["fp"] += 1
                elif flags[k] == pos[k].get("type"):
                    row["tp_ok"] += 1
                else:
                    row["tp_wrong_type"] += 1
    return c, detail, nvec


def print_block(title, c):
    p, r, f1, fpr = metrics(c["tool"])
    bp, br, bf1, bfpr = metrics(c["base"])
    t = c["tool"]
    b = c["base"]
    print(f"\n-- {title}: {c['hars']} HAR, {c['positions']} positions, {c['positives']} positive"
          + (f", {c['excluded']} excluded" if c["excluded"] else ""))
    print(f"   TOOL      TP={t['tp']} FP={t['fp']} FN={t['fn']} TN={t['tn']}  ->  "
          f"P={fmt(p)}  R={fmt(r)}  F1={fmt(f1)}  FPR={fmt(fpr)}")
    print(f"   BASELINE  TP={b['tp']} FP={b['fp']} FN={b['fn']} TN={b['tn']}  ->  "
          f"P={fmt(bp)}  R={fmt(br)}  F1={fmt(bf1)}  FPR={fmt(bfpr)}")
    print(f"   type correct on tool TPs: {c['type_ok']}/{c['type_tp']}")
    print("   confidence calibration (tool-flagged positions; right = positive with label type):")
    for lv in CONF_LEVELS:
        r = c["conf"][lv]
        if not r["flagged"]:
            continue
        print(f"     {lv:6} flagged={r['flagged']:>5}  right={r['tp_ok']:>5}  wrong_type={r['tp_wrong_type']:>3}"
              f"  FP={r['fp']:>5}  right/flagged={fmt(ratio(r['tp_ok'], r['flagged']))}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--har-dir", default=os.path.join(ROOT, "results"))
    ap.add_argument("--labels", default=os.path.join(ROOT, "eval", "labels_draft.json"))
    ap.add_argument("--json-out", default="")
    ap.add_argument("--details", action="store_true", help="list every FP / FN / wrong type")
    args = ap.parse_args()

    labels = {k: v for k, v in json.load(open(args.labels, encoding="utf-8")).items()
              if not k.startswith("_")}

    by_kind, by_set = {}, {"test": new_counts(), "dev": new_counts()}
    rows, skipped, problems, details = [], [], [], {}
    for name, lab in labels.items():
        if lab.get("in_eval") is False:
            skipped.append(name)
            continue
        if "findings" not in lab:
            problems.append(f"{name}: no 'findings' (old labels.json format is not supported)")
            continue
        har = os.path.join(args.har_dir, name)
        if not os.path.isfile(har):
            problems.append(f"{name}: HAR not found")
            continue
        kind = lab.get("source_kind", "?")
        c, det, nvec = score_har(lab, har)
        details[name] = det
        add(by_kind.setdefault(kind, new_counts()), c)
        add(by_set["dev" if kind in DEV_KINDS else "test"], c)
        t = c["tool"]
        rows.append((name, kind, nvec, c["positions"], c["positives"], t["tp"], t["fp"], t["fn"], t["tn"]))
        for x in det["label_not_in_har"]:
            problems.append(f"{name}: label not in HAR {x}")

    print("=== Per HAR (tool) ===")
    print(f"{'HAR':40} {'kind':13} {'vectors':>7} {'pos.':>6} {'+':>4} {'TP':>4} {'FP':>4} {'FN':>4} {'TN':>6}")
    for r in rows:
        print(f"{r[0][:40]:40} {r[1][:13]:13} {r[2]:>7} {r[3]:>6} {r[4]:>4} {r[5]:>4} {r[6]:>4} {r[7]:>4} {r[8]:>6}")

    print("\n=== By source_kind ===")
    for kind in sorted(by_kind):
        print_block(kind, by_kind[kind])
    print("\n=== Test set vs development set ===")
    print_block("TEST (portswigger, third-party, lab-no-deser, real-site)", by_set["test"])
    print_block("DEV (webvul)", by_set["dev"])

    if skipped:
        print(f"\nSkipped (in_eval=false): {', '.join(skipped)}")
    if problems:
        print("\nProblems:")
        for p in problems:
            print(f"  - {p}")

    if args.details:
        print("\n=== Details (tool) ===")
        for name, det in details.items():
            if not (det["fp"] or det["fn"] or det["type_wrong"]):
                continue
            print(f"\n{name}")
            for k, t in det["fp"]:
                print(f"  FP   {k}  type={t}")
            for k in det["fn"]:
                print(f"  FN   {k}")
            for k, want, got in det["type_wrong"]:
                print(f"  TYPE {k}  label={want} tool={got}")

    if args.json_out:
        def pack(c):
            p, r, f1, fpr = metrics(c["tool"])
            bp, br, bf1, bfpr = metrics(c["base"])
            return {**c, "tool_metrics": dict(p=p, r=r, f1=f1, fpr=fpr),
                    "base_metrics": dict(p=bp, r=br, f1=bf1, fpr=bfpr)}
        out = {"by_kind": {k: pack(v) for k, v in by_kind.items()},
               "by_set": {k: pack(v) for k, v in by_set.items()},
               "per_har": [dict(zip(["har", "kind", "vectors", "positions", "positives", "tp", "fp", "fn", "tn"], r)) for r in rows],
               "details": {n: {"fp": [[list(k), t] for k, t in d["fp"]], "fn": [list(k) for k in d["fn"]],
                               "type_wrong": [[list(k), w, g] for k, w, g in d["type_wrong"]],
                               "label_not_in_har": d["label_not_in_har"]} for n, d in details.items()},
               "skipped": skipped, "problems": problems}
        json.dump(out, open(args.json_out, "w", encoding="utf-8"), indent=2, ensure_ascii=False)
        print(f"\n[+] wrote {args.json_out}")


if __name__ == "__main__":
    main()
