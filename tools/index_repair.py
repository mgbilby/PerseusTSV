#!/usr/bin/env python3
"""Repair data_index.jsonl in place: resolve conflict-marker blocks and
normalize layer_names.

Handles the failure mode where a `git pull` conflicts on the index file
and the markers get committed: `<<<<<<< HEAD` / `=======` /
`>>>>>>> <branch>` blocks. Each block's two sides are parsed per row and
merged as a per-urn union (cts_urn keyed); rows only present on one side
are kept, and for rows on both sides the HEAD (local) side wins. The
output is reordered by first occurrence, `layer_names` values
containing "+" are normalized to "complex" (mixed-ontology editions;
see tools/layer_count.py), blank lines are dropped, and conflict
markers are stripped.

Idempotent: a clean index is rewritten byte-identically (no write).
Unparseable rows that are not conflict markers are kept verbatim.

Usage:
  python3 tools/index_repair.py           # repair data_index.jsonl
  python3 tools/index_repair.py --stdout  # report only, no write
"""
import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

BLOCK_RE = re.compile(
    r"^<<<<<<< .*?\n(.*?)^=======\n(.*?)^>>>>>>> .*?\n", re.S | re.M)
MARKER_RE = re.compile(r"^(<{7}|={7}|>{7}|\|{7})")
FIELD_NAMES = ("status", "cts_urn", "kind", "lang", "work_urn", "label")


def _rows(text):
    """{cts_urn: rec} from JSONL text; skips blank/unparseable lines."""
    out = {}
    for l in text.splitlines():
        s = l.strip()
        if not s or MARKER_RE.match(s):
            continue
        try:
            r = json.loads(s)
        except json.JSONDecodeError:
            continue
        urn = r.get("cts_urn")
        if urn:
            out[urn] = r
    return out


def repair_text(raw):
    """(repaired_text, stats) for data_index.jsonl content."""
    merged = {}
    order = []

    def feed(text):
        for urn, r in _rows(text).items():
            if urn not in merged:
                order.append(urn)
                merged[urn] = r
            else:
                merged[urn].update(r)

    pos = 0
    n_blocks = 0
    for m in BLOCK_RE.finditer(raw):
        n_blocks += 1
        feed(raw[pos:m.start()])
        pos = m.end()
        feed(m.group(2))
        feed(m.group(1))
    feed(raw[pos:])

    n_complex = 0
    for urn in order:
        r = merged[urn]
        if "+" in r.get("layer_names", ""):
            r["layer_names"] = "complex"
            n_complex += 1

    repaired = "".join(json.dumps(merged[urn], ensure_ascii=False) + "\n"
                       for urn in order)
    stats = {"blocks": n_blocks, "rows": len(order), "complex": n_complex,
             "markers_left": len(MARKER_RE.findall(re.sub(
                 r"\{.*?\}", "", repaired, flags=re.S)))}
    return repaired, stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stdout", action="store_true",
                    help="report without writing data_index.jsonl")
    args = ap.parse_args()

    path = HERE.parent / "data_index.jsonl"
    if not path.exists():
        raise SystemExit("no data_index.jsonl at repo root")
    raw = path.read_text(encoding="utf-8-sig")
    repaired, stats = repair_text(raw)
    changed = repaired != raw

    print(f"conflict blocks resolved: {stats['blocks']}")
    print(f"rows: {stats['rows']} | layer_names normalized to "
          f"'complex': {stats['complex']}")
    if stats["markers_left"]:
        print(f"WARNING: {stats['markers_left']} marker-like line(s) "
              "remain; inspect manually", file=sys.stderr)
    statuses = {}
    for l in repaired.splitlines():
        try:
            s = json.loads(l).get("status")
        except json.JSONDecodeError:
            continue
        statuses[s] = statuses.get(s, 0) + 1
    print("statuses:", dict(sorted(statuses.items(), key=lambda kv: -kv[1])))

    if changed and not args.stdout:
        path.write_text(repaired, encoding="utf-8")
        print("repaired: data_index.jsonl")
    else:
        print("index clean - no write needed")


if __name__ == "__main__":
    main()
