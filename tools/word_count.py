#!/usr/bin/env python3
"""Word-token QC: compare TEI-XML source editions with their TSV derivatives.

For every TSV under data/<ns>/<group>/<work>/, re-reads the canonical
source XML from the .upstream/ clones (see tools/update.py), counts word
tokens on both sides, and writes a three-column CSV:

    cts_urn,xml_cnt,tsv_cnt

Counting rules (identical on both sides):

  * comments and <note> elements are excluded, markup is stripped,
    entities resolved, whitespace collapsed
  * XML side: tokens of all <l>/<p> element content in <body>
  * TSV side: tokens of the "text" column

Rows whose counts differ flag content the conversion dropped or added
(e.g. prose paragraphs without citable <p n> values, or upstream edits
not yet re-synced).

Usage:
  python3 tools/word_count.py             # write index/word_counts.csv
  python3 tools/word_count.py --stdout    # print CSV instead of writing
"""
import argparse
import csv
import io
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from converter import convert_tei
from index_utils import merge_fields
from upstream import REPOS, UPSTREAM, ensure_repo, git_show, origin_head


def xml_word_count(repo, ref, path):
    rows = convert_tei(git_show(repo, ref, path))
    return sum(len(t.split()) for _ref, _spk, t in rows)


def tsv_word_count(path):
    n = 0
    with open(path, encoding="utf-8") as f:
        next(f)
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 3:
                n += len(parts[2].split())
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stdout", action="store_true",
                    help="print CSV to stdout instead of index/word_counts.csv")
    args = ap.parse_args()

    data_root = HERE.parent / "data"
    if not data_root.exists():
        raise SystemExit("no data/ directory - run tools/update.py first")

    refs = {}
    for name, url in REPOS:
        _repo, ref = ensure_repo(name, url)
        refs[name] = ref

    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["cts_urn", "xml_cnt", "tsv_cnt"])
    counts = {}
    n_rows = n_mismatch = n_missing_xml = 0
    for tsv in sorted(data_root.rglob("*.tsv")):
        rel = tsv.relative_to(data_root)
        ns, group, work, stem = rel.parts[0], rel.parts[1], rel.parts[2], \
            tsv.stem
        xml_path = f"data/{group}/{work}/{stem}.xml"
        try:
            xml_cnt = xml_word_count(UPSTREAM / ns, refs[ns], xml_path)
        except Exception as e:  # noqa: BLE001
            print(f"  ! {ns}/{group}/{work}/{stem}: no source XML ({e})",
                  file=sys.stderr)
            xml_cnt = ""
            n_missing_xml += 1
        tsv_cnt = tsv_word_count(tsv)
        urn = f"urn:cts:{ns}:{stem}"
        w.writerow([urn, xml_cnt, tsv_cnt])
        counts[urn] = (xml_cnt, tsv_cnt)
        n_rows += 1
        mismatch = isinstance(xml_cnt, int) and xml_cnt != tsv_cnt
        if mismatch:
            n_mismatch += 1
        print(f"  {'~' if mismatch else '='} {ns}/{group}/{work}/{stem}: "
              f"xml={xml_cnt} tsv={tsv_cnt}")

    if args.stdout:
        sys.stdout.write(out.getvalue())
    else:
        dest = HERE.parent / "index" / "word_counts.csv"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(out.getvalue(), encoding="utf-8")
        print(f"wrote {dest}")
        merge_counts(counts)
    print(f"{n_rows} edition(s), {n_mismatch} count mismatch(es), "
          f"{n_missing_xml} without source XML")


def merge_counts(counts):
    """Write xml_cnt/tsv_cnt into data_index.jsonl (repo root)."""
    if merge_fields(counts, ("xml_cnt", "tsv_cnt")):
        print("updated: data_index.jsonl (xml_cnt, tsv_cnt)")


if __name__ == "__main__":
    main()
