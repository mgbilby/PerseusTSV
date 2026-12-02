#!/usr/bin/env python3
"""Auto-triage QC findings from data_index.jsonl into REMEDIATION.tsv.

Derives the current finding set per edition from the QC fields the
other tools wrote (skip status, xml/tsv layer mismatch, refsdecl
unaligned, complex layering, word-count mismatch, grain mismatch) and
merges it into REMEDIATION.tsv:

  - editions with findings but no row          -> appended
  - auto-managed rows with changed findings    -> symptom/cause/remediation updated
  - auto-managed rows whose finding cleared    -> remediation marked resolved
  - manually written rows are never touched

Auto-managed rows are identified by evidence = "remediation.py".

Usage:
  python3 tools/remediation.py            # sync REMEDIATION.tsv
  python3 tools/remediation.py --stdout   # report only, no write
"""
import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
AUTO_TAG = "remediation.py"


def findings():
    """{cts_urn: (tsv_path, [(symptom, root_cause, remediation), ...])}."""
    out = {}
    path = ROOT / "data_index.jsonl"
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        urn = r.get("cts_urn")
        if not urn or ":" not in urn:
            continue
        ns, stem = urn.split(":")[2], urn.split(":")[3]
        group, work = stem.split(".")[:2]
        tsv = f"data/{ns}/{group}/{work}/{stem}.tsv"
        found = []

        if r.get("status") == "skip":
            found.append((
                "no citable ref units (skipped by update.py)",
                "source encodes no citable ref units under the converter's "
                "citation rules",
                "upstream: encode citable ref units per the refsDecl scheme"))

        xl, tl = r.get("xml_layers"), r.get("tsv_layers")
        if isinstance(xl, int) and isinstance(tl, int) and xl != tl:
            found.append((
                f"layer mismatch: xml={xl} tsv={tl}",
                f"source structural depth differs from cited refs "
                f"(layer_names={r.get('layer_names')})",
                "triage: converter citation change or upstream re-tagging"))

        if r.get("refsdecl") == "unaligned":
            found.append((
                "refsDecl unaligned with encoded hierarchy",
                f"declared citation scheme differs from the encoded div "
                f"hierarchy (layer_names={r.get('layer_names')})",
                "upstream: normalize refsDecl or div encoding"))

        if r.get("layer_names") == "complex":
            found.append((
                "mixed hierarchy ontology",
                "multiple unit types at the same depth; chains and ref "
                "ranges in index/complex_layering.jsonl",
                "upstream: normalize div hierarchy to the refsDecl scheme"))

        xc, tc = r.get("xml_cnt"), r.get("tsv_cnt")
        if isinstance(xc, int) and isinstance(tc, int) and xc != tc:
            found.append((
                f"word count mismatch: xml={xc} tsv={tc}",
                "text present in the source XML is missing from the TSV "
                "(or the TSV is stale)",
                "rerun tools/update.py to regenerate; if persistent, triage "
                "converter vs upstream"))

        gx, gt = r.get("grains_xml"), r.get("grains_tsv")
        if isinstance(gx, int) and isinstance(gt, int) and gx != gt:
            found.append((
                f"grain mismatch: xml={gx} tsv={gt}",
                "most-granular unit counts differ between source and TSV",
                "rerun tools/update.py to regenerate; if persistent, triage "
                "converter vs upstream"))

        if found:
            out[urn] = (tsv, found)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stdout", action="store_true",
                    help="report without writing REMEDIATION.tsv")
    args = ap.parse_args()

    rem_path = ROOT / "REMEDIATION.tsv"
    lines = (rem_path.read_text(encoding="utf-8").splitlines()
             if rem_path.exists() else [])
    header = lines[0] if lines else \
        "file\tcts_urn\tsymptom\troot_cause\tremediation\tevidence"
    rows = [l.split("\t") for l in lines[1:] if l.strip()]
    by_urn = {r[1]: r for r in rows if len(r) >= 6}

    found = findings()
    added = updated = resolved = 0
    for urn, (tsv, fs) in found.items():
        symptom = "; ".join(s for s, _, _ in fs)
        cause = "; ".join(c for _, c, _ in fs)
        rem = "; ".join(rm for _, _, rm in fs)
        row = by_urn.get(urn)
        if row is not None and row[5].startswith(AUTO_TAG):
            if row[2] != symptom:
                row[2], row[3], row[4] = symptom, cause, rem
                updated += 1
        elif row is None:
            rows.append([tsv, urn, symptom, cause, rem, AUTO_TAG])
            by_urn[urn] = rows[-1]
            added += 1
    for row in rows:
        if (len(row) >= 6 and row[5].startswith(AUTO_TAG)
                and row[1] not in found and "resolved" not in row[4]):
            row[4] = "resolved: no longer flagged by QC"
            resolved += 1

    open_n = sum(1 for r in rows
                 if len(r) >= 6 and r[5].startswith(AUTO_TAG)
                 and "resolved" not in r[4])
    print(f"findings: {len(found)} edition(s) | added {added}, updated "
          f"{updated}, resolved {resolved} | open auto rows: {open_n}")

    if not args.stdout:
        out = [header] + ["\t".join(r) for r in rows]
        rem_path.write_text("\n".join(out) + "\n", encoding="utf-8")
        print("synced: REMEDIATION.tsv")


if __name__ == "__main__":
    main()
