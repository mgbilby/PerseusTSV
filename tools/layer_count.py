#!/usr/bin/env python3
"""Hierarchy QC: div-unit levels in the source XML vs layers in TSV refs.

For every TSV under data/<ns>/<group>/<work>/, reads the canonical source
XML from the .upstream/ clones (see tools/update.py) and measures the
contributing-unit chain depth with the same contribution rules as
converter.py (P5 type="textpart" + whitelisted subtype; P4 numbered
div1-7/ab with the unit name in type). Also measures the maximum
dot-component count of the TSV ref column.

Writes three fields into data_index.jsonl per edition:
  xml_layers   max contributing-unit depth in the XML
  tsv_layers   max ref components in the TSV
  layer_names  unit names per level, levels joined by "|", alternatives
               within a level joined by "+" (e.g. "book|line"); editions
               that mix unit types at the same depth get the literal
               value "complex" instead

Editions whose layer_names would contain "+" (mixed hierarchy
ontologies) are additionally elaborated into index/complex_layering.jsonl:
one line per (edition, div-unit chain) with the ref range that chain
covers, e.g. {"cts_urn": ..., "hierarchy": "book>chapter>section",
"ref_start": "1.1", "ref_end": "1.40.7", "units": 123}.

Note: prose suffixes attach without a dot (ref "753b", "1.10b"), so ref
components still correspond to real hierarchy levels.

Usage:
  python3 tools/layer_count.py             # update data_index.jsonl
  python3 tools/layer_count.py --stdout    # print report without writing
"""
import argparse
import json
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
from validate import save_source_prs

UNIT_RE = re.compile(r"div[1-7]|div|ab|lg")


def local(tag):
    return tag.split("}")[-1]


ROMAN = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def roman(s):
    total = 0
    for i, ch in enumerate(s):
        v = ROMAN[ch]
        if i + 1 < len(s) and ROMAN[s[i + 1]] > v:
            total -= v
        else:
            total += v
    return total


def ref_key(ref):
    def comp(c):
        if c.isdigit():
            return (0, int(c), "")
        if c.lower() in ROMAN:
            return (0, roman(c.lower()), "")
        return (1, 0, c)
    return tuple(comp(c) for c in ref.split("."))


CAPTURE_RE = re.compile(r"\$\d+")


def declared_scheme(root):
    """Citation scheme declared in <refsDecl> (teiHeader), shallow->deep.

    P5: <cRefPattern n="verse"> assigns its name to the ref level
    given by its capture count ($1..$N in the replacementPattern xpath;
    intermediate captures left unnamed by single multi-capture
    patterns). P4: <state unit="book"/> in document order. Empty
    string if the file declares no scheme.
    """
    rd = next((el for el in root.iter() if local(el.tag) == "refsDecl"),
              None)
    if rd is None:
        return ""
    by_depth = {}
    states = []
    for el in rd.iter():
        if local(el.tag) == "cRefPattern":
            depth = len(CAPTURE_RE.findall(
                el.get("replacementPattern") or ""))
            name = (el.get("n") or "").lower()
            if depth and name:
                by_depth[depth] = name
        elif local(el.tag) == "state":
            unit = (el.get("unit") or "").lower()
            if unit:
                states.append(unit)
    if states:
        return "|".join(states)
    return "|".join(by_depth[d] for d in sorted(by_depth))


def xml_layers(xml_bytes, subtypes):
    """(max depth, layer_names, chains) over <body>.

    Measures the SOURCE's actual structural granularity, independent of
    what convert_tei emits, so xml_layers > tsv_layers exposes real
    granularity loss in the TSV instead of hiding it:
      - div1-7/ab citable as in converter (n + whitelist) -> unit name,
        refs recorded in chains
      - div1-7/ab naming a subdivision kind (subtype/type in the
        whitelist) but not citable (missing or non-numeral n) -> the
        unit name still counts as an uncitable structural level
      - <lg> with an n value cites as a ref level (name from
        subtype/type, else "lg"); unnumbered <lg> is metrical layout —
        no edition declares it in refsDecl — and is transparent
      - text-bearing <l> with an n value -> "line" alternative at its
        level (line numbers every fifth line are commonplace in
        Greco-Roman drama and epic); unnumbered <l> under a cited chain
        is chunk-harvested by the converter (letter-suffix rows, like
        unnumbered <p>) and counts toward the chunk layer; top-level
        unnumbered <l> stays an uncitable "line" structural level
      - text-bearing <p> -> "paragraph" alternative at its level;
        numbered chunks are cited by n, and two or more unnumbered
        chunks under a cited chain by the converter's letter suffixes
        (e.g. 1.2, 1.2b, 1.2c) — one element type, one layer name; a
        lone unnumbered <p> is the unit's whole text, not a
        subdivision

    chains still records only citable (contributing) chains.

    Also returns the citation scheme declared in the header's
    <refsDecl> (see declared_scheme) so the walked hierarchy can be
    cross-checked against what the edition itself declares.
    """
    handlers = load_handlers()
    root = ET.fromstring(prepared_body(xml_bytes))
    scheme = declared_scheme(root)
    body = next((el for el in root.iter() if local(el.tag) == "body"), None)
    if body is None:
        return 0, "", {}, scheme
    names = {}
    chains = {}
    chunk_counts = {}
    maxd = 0

    def walk(el, lvl, stack, chain):
        nonlocal maxd
        for ch in el:
            if not isinstance(ch.tag, str):
                continue
            tag = local(ch.tag)
            if tag == "l":
                if "".join(ch.itertext()).strip():
                    if ch.get("n") or not stack:
                        if "line" not in names.setdefault(lvl, []):
                            names[lvl].append("line")
                        maxd = max(maxd, lvl + 1)
                    else:
                        key = tuple(stack)
                        chunk_counts[key] = chunk_counts.get(key, 0) + 1
                continue
            if tag == "p":
                if "".join(ch.itertext()).strip():
                    if ch.get("n"):
                        if "paragraph" not in names.setdefault(lvl, []):
                            names[lvl].append("paragraph")
                        maxd = max(maxd, lvl + 1)
                    elif stack:
                        key = tuple(stack)
                        chunk_counts[key] = chunk_counts.get(key, 0) + 1
                continue
            if UNIT_RE.fullmatch(tag):
                t = ch.get("type") or ""
                # CTS wrapper divs (<div type="edition">/"translation">) are
                # always the root container: never a layer, whatever their
                # subtype says — layers only map hierarchical children
                if t.lower() in ("edition", "translation"):
                    walk(ch, lvl, stack, chain)
                    continue
                sub = (ch.get("subtype") or "").lower()
                n = ch.get("n") or ""
                citable = (bool(n)
                           and ((t == "textpart" and sub in subtypes)
                                or (re.fullmatch(r"div[1-7]|ab", tag)
                                    and t in subtypes)
                                or tag == "lg"))
                kind = sub or t.lower() or ("lg" if tag == "lg" else "")
                structural = kind in subtypes
                if citable:
                    name = sub or t.lower() or ("lg" if tag == "lg" else "")
                    if name not in names.setdefault(lvl, []):
                        names[lvl].append(name)
                    maxd = max(maxd, lvl + 1)
                    nchain = chain + (name,)
                    chains.setdefault(nchain, []).append(
                        ".".join(stack + [n]))
                    walk(ch, lvl + 1, stack + [n], nchain)
                elif structural:
                    if kind not in names.setdefault(lvl, []):
                        names[lvl].append(kind)
                    maxd = max(maxd, lvl + 1)
                    walk(ch, lvl + 1, stack, chain)
                else:
                    walk(ch, lvl, stack, chain)
            else:
                walk(ch, lvl, stack, chain)

    walk(body, 0, [], ())
    chunk_bases = set()
    for base, cnt in chunk_counts.items():
        if cnt >= 2:
            lvl = len(base)
            if "paragraph" not in names.setdefault(lvl, []):
                names[lvl].append("paragraph")
            maxd = max(maxd, lvl + 1)
            chunk_bases.add(".".join(base))
    layer_names = "|".join("+".join(names[k]) for k in sorted(names))
    return maxd, layer_names, chains, scheme, chunk_bases


def tsv_layers(path, chunk_bases=frozenset()):
    """Max ref depth; a ref counts one extra layer over its components
    when it is base + letter suffix whose letter-stripped base is one of
    the walk's chunk bases (>=2 unnumbered <p> under that cited chain).
    Lettered n values on lines/paragraphs (Iliad 805a, frag_89b) never
    match a chunk base and so never count as an extra layer."""
    refs = []
    with open(path, encoding="utf-8") as f:
        next(f)
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 1 and parts[0]:
                refs.append(parts[0])
    m = 0
    for ref in refs:
        comps = ref.split(".")
        extra = 0
        last = comps[-1]
        for strip in (1, 2):
            if len(last) > strip and last[-strip:].isalpha() and last[:-strip]:
                base = ".".join(comps[:-1] + [last[:-strip]])
                if base in chunk_bases:
                    extra = 1
                    break
        m = max(m, len(comps) + extra)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stdout", action="store_true",
                    help="print report without updating data_index.jsonl")
    ap.add_argument("--save-source-prs", action="store_true",
                    help="append refsDecl-unaligned editions to "
                         "sourcePRcandidates.txt")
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
    complex_rows = []
    refsdecl_mismatch = []
    unaligned = []
    n_rows = n_mismatch = n_missing_xml = 0
    for tsv in sorted(data_root.rglob("*.tsv")):
        rel = tsv.relative_to(data_root)
        ns, group, work, stem = rel.parts[0], rel.parts[1], rel.parts[2], \
            tsv.stem
        urn = f"urn:cts:{ns}:{stem}"
        xml_path = f"data/{group}/{work}/{stem}.xml"
        try:
            xd, names_, chains, scheme, chunk_bases = xml_layers(
                git_show(UPSTREAM / ns, refs[ns], xml_path), subtypes)
        except Exception as e:  # noqa: BLE001
            print(f"  ! {ns}/{group}/{work}/{stem}: no source XML ({e})",
                  file=sys.stderr)
            xd, names_, chains, scheme, chunk_bases = "", "", {}, "", set()
            n_missing_xml += 1
        td = tsv_layers(tsv, chunk_bases)
        if "+" in names_:
            for chain, rlist in chains.items():
                rs = sorted(set(rlist), key=ref_key)
                complex_rows.append({"cts_urn": urn,
                                     "hierarchy": ">".join(chain),
                                     "ref_start": rs[0], "ref_end": rs[-1],
                                     "units": len(rlist)})
            names_out = "complex"
        else:
            names_out = names_
        if scheme:
            cmp_names = names_
            if chunk_bases:
                levels = []
                for lv in names_.split("|"):
                    kept = [u for u in lv.split("+") if u != "paragraph"]
                    if kept:
                        levels.append("+".join(kept))
                cmp_names = "|".join(levels)
            aligned = (scheme == cmp_names
                       or cmp_names.endswith("|" + scheme))
            refsdecl_val = "aligned" if aligned else "unaligned"
        else:
            refsdecl_val = ""
        fields[urn] = (xd, td, names_out, refsdecl_val)
        if refsdecl_val == "unaligned":
            refsdecl_mismatch.append(
                f"{ns}/{group}/{work}/{stem}: declared={scheme} "
                f"walked={names_}")
        n_rows += 1
        mismatch = isinstance(xd, int) and xd != td
        if mismatch:
            n_mismatch += 1
            unaligned.append(f"{ns}/{group}/{work}/{stem}: "
                             f"xml={xd} tsv={td} {names_}")
        ndecl = len(scheme.split("|")) if scheme else 0
        print(f"  {'~' if mismatch else '='} {ns}/{group}/{work}/{stem}: "
              f"refsdecl={ndecl} xml={xd} tsv={td} "
              f"status={refsdecl_val or '-'} {names_out}"
              + (" -> complex" if "+" in names_ else ""))

    if not args.stdout:
        if complex_rows:
            complex_rows.sort(key=lambda r: (r["cts_urn"],
                                             ref_key(r["ref_start"])))
            out = HERE.parent / "index" / "complex_layering.jsonl"
            with open(out, "w", encoding="utf-8") as f:
                for row in complex_rows:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"updated: index/complex_layering.jsonl "
                  f"({len(complex_rows)} hierarchy lines, "
                  f"{len({r['cts_urn'] for r in complex_rows})} editions)")
        if merge_fields(fields, ("xml_layers", "tsv_layers", "layer_names",
                                 "refsdecl")):
            print("updated: data_index.jsonl (xml_layers, tsv_layers, "
                  "layer_names, refsdecl)")
    print(f"{n_rows} edition(s), {n_mismatch} layer mismatch(es), "
          f"{n_missing_xml} without source XML")
    if refsdecl_mismatch:
        print(f"refsDecl unaligned ({len(refsdecl_mismatch)}):")
        for entry in refsdecl_mismatch:
            print(f"  {entry}")
        if args.save_source_prs:
            records = {}
            for entry in refsdecl_mismatch:
                loc, detail = entry.split(": ", 1)
                ns, group, work, stem = loc.split("/")
                records[f"urn:cts:{ns}:{stem}"] = (
                    f"data/{group}/{work}/{stem}.xml",
                    [f"refsDecl declares a different citation scheme than "
                     f"the encoded div hierarchy ({detail}); normalize one "
                     f"or the other"])
            save_source_prs(HERE.parent / "sourcePRcandidates.txt", records)
            print(f"saved: sourcePRcandidates.txt "
                  f"(+{len(records)} refsdecl entries)")
    if unaligned:
        print(f"not in mutual alignment ({len(unaligned)}):")
        for entry in unaligned:
            print(f"  {entry}")


if __name__ == "__main__":
    main()
