#!/usr/bin/env python3
"""Grain QC: most granular segmentation units, XML vs TSV.

For every TSV under data/<ns>/<group>/<work>/, reads the canonical source
XML from the .upstream/ clones (see tools/update.py) and counts the most
granular citable units - <l> elements with n and non-empty text (lines),
and <p> elements with non-empty text (prose paragraphs) - inside the same
contributing-unit chains converter.py uses. Compares against the TSV's
data-row count.

Writes two fields into data_index.jsonl per edition:
  grains_xml   structural leaf-unit count in the XML
  grains_tsv   data-row count in the TSV

A mismatch flags rows the conversion dropped or merged even when word
totals agree.

Usage:
  python3 tools/grain_count.py             # update data_index.jsonl
  python3 tools/grain_count.py --stdout    # print report without writing
"""
import argparse
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from converter import prepared_body
from handlers import load_handlers
from index_utils import merge_fields
from upstream import REPOS, UPSTREAM, ensure_repo, git_show

UNIT_RE = re.compile(r"div[1-7]|div|ab")


def local(tag):
    return tag.split("}")[-1]


def count_grains(xml_bytes, subtypes):
    """Count leaf citation units (lines, prose paragraphs) in <body>.

    Returns (grains, unnumbered_lines, uncited_prose): the units the
    converter emits, plus the two categories it silently drops - <l>
    with text but no n, and <p> with text but neither n nor a
    contributing ancestor."""
    root = ET.fromstring(prepared_body(xml_bytes))
    body = next((el for el in root.iter() if local(el.tag) == "body"), None)
    if body is None:
        return 0, 0, 0
    total = unnumbered = uncited = 0
    hidden = set(load_handlers().get("hidden_styles", []))

    def walk(el, lvl):
        nonlocal total, unnumbered, uncited
        for ch in el:
            if not isinstance(ch.tag, str):
                continue
            tag = local(ch.tag)
            if tag == "l":
                if hidden & set((ch.get("style") or "").split()):
                    continue
                if "".join(ch.itertext()).strip():
                    if ch.get("n") or "":
                        total += 1
                    else:
                        unnumbered += 1
                continue
            if tag == "p":
                if "".join(ch.itertext()).strip():
                    if lvl >= 1 or (ch.get("n") or ""):
                        total += 1
                    else:
                        uncited += 1
                continue
            if UNIT_RE.fullmatch(tag):
                t = ch.get("type") or ""
                sub = (ch.get("subtype") or "").lower()
                n = ch.get("n") or ""
                contributed = (bool(n)
                               and re.fullmatch(r"[0-9]+|[ivxlcdm]+", n.lower())
                               and ((t == "textpart" and sub in subtypes)
                                    or (re.fullmatch(r"div[1-7]|ab", tag)
                                        and t in subtypes)))
                if contributed and (ch.text or "").strip():
                    total += 1
                walk(ch, lvl + 1 if contributed else lvl)
            else:
                walk(ch, lvl)

    walk(body, 0)
    return total, unnumbered, uncited


def tsv_rows(path):
    with open(path, encoding="utf-8") as f:
        next(f)
        return sum(1 for line in f if line.strip())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stdout", action="store_true",
                    help="print report without updating data_index.jsonl")
    args = ap.parse_args()

    data_root = HERE.parent / "data"
    if not data_root.exists():
        raise SystemExit("no data/ directory - run tools/update.py first")

    subtypes = load_handlers()["citation_subtypes"]
    refs = {}
    for name, url in REPOS:
        _repo, ref = ensure_repo(name, url)
        refs[name] = ref

    fields = {}
    unaligned = []
    n_rows = n_mismatch = n_missing_xml = 0
    for tsv in sorted(data_root.rglob("*.tsv")):
        rel = tsv.relative_to(data_root)
        ns, group, work, stem = rel.parts[0], rel.parts[1], rel.parts[2], \
            tsv.stem
        xml_path = f"data/{group}/{work}/{stem}.xml"
        try:
            xg, unnum, uncit = count_grains(
                git_show(UPSTREAM / ns, refs[ns], xml_path), subtypes)
        except Exception as e:  # noqa: BLE001
            print(f"  ! {ns}/{group}/{work}/{stem}: no source XML ({e})",
                  file=sys.stderr)
            xg = unnum = uncit = ""
            n_missing_xml += 1
        tg = tsv_rows(tsv)
        fields[f"urn:cts:{ns}:{stem}"] = (xg, tg, unnum, uncit)
        n_rows += 1
        mismatch = isinstance(xg, int) and xg != tg
        if mismatch:
            n_mismatch += 1
            unaligned.append(f"{ns}/{group}/{work}/{stem}: "
                             f"grains_xml={xg} grains_tsv={tg}")
        extra = (f" unnumbered_lines={unnum} uncited_prose={uncit}"
                 if unnum not in ("", 0) or uncit not in ("", 0) else "")
        print(f"  {'~' if mismatch else '='} {ns}/{group}/{work}/{stem}: "
              f"grains_xml={xg} grains_tsv={tg}{extra}")

    if not args.stdout:
        if merge_fields(fields, ("grains_xml", "grains_tsv",
                                 "unnumbered_lines", "uncited_prose")):
            print("updated: data_index.jsonl (grains_xml, grains_tsv, "
                  "unnumbered_lines, uncited_prose)")
    print(f"{n_rows} edition(s), {n_mismatch} grain mismatch(es), "
          f"{n_missing_xml} without source XML")
    if unaligned:
        print(f"not in mutual alignment ({len(unaligned)}):")
        for entry in unaligned:
            print(f"  {entry}")


if __name__ == "__main__":
    main()
