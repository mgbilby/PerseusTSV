#!/usr/bin/env python3
"""Sync the TSV corpus with the canonical PerseusDL TEI repos (local-only).

  * maintains blobless partial clones of the canonical repos under
    .upstream/ (no checkout, no working tree)
  * regenerates TSVs only for works whose upstream XML changed since
    the last sync; with no sync baseline (.upstream/<ns>.rev missing),
    existing TSVs are trusted and only missing ones are generated
  * rewrites a TSV only when its content actually changed, and prunes
    TSVs whose source XML no longer exists upstream
  * rebuilds data_index.jsonl (one {status, cts_urn, kind, lang, work_urn, label, author} object per edition)

Usage:
  python3 tools/update.py            # apply pending updates
  python3 tools/update.py --check    # report pending updates only (exit 1 if any)
"""
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from converter import convert_tei, serialize
from index_utils import read_jsonl
from upstream import (PATH_RE, REPOS, ROOT, UPSTREAM, changed_xml_paths,
                      cts_meta, ensure_repo, git_show, groupname, lang_from_urn,
                      list_works, list_xml, read_rev, rev_parse, write_rev)

INDEX_KEYS = ("status", "cts_urn", "kind", "lang", "work_urn", "label", "author")


def load_index():
    """[{...}] from data_index.jsonl (repo root)."""
    return read_jsonl(ROOT / "data_index.jsonl")


def load_status(data_root):
    """{cts_urn: status} from data_index.jsonl (repo root).

    Rows without a status key derive it from TSV existence (ingested
    when the TSV exists, else to-process). Unknown values become
    to-process."""
    statuses = {}
    for rec in load_index():
        urn = rec.get("cts_urn")
        if not urn:
            continue
        val = rec.get("status")
        if val is None:
            ns, stem = urn.split(":")[2], urn.split(":")[3]
            group, work = stem.split(".")[:2]
            tsv = data_root / ns / group / work / f"{stem}.tsv"
            val = "ingested" if tsv.exists() else "to-process"
        statuses[urn] = (val if val in ("ingested", "to-process", "skip")
                         else "to-process")
    return statuses


CONVERTER_STAMP = UPSTREAM / "converter.stamp"


def read_converter_stamp():
    return CONVERTER_STAMP.read_text().strip() if CONVERTER_STAMP.exists() else None


def write_converter_stamp(stamp):
    CONVERTER_STAMP.parent.mkdir(parents=True, exist_ok=True)
    CONVERTER_STAMP.write_text(stamp + "\n")


def converter_stamp():
    h = hashlib.sha256()
    for name in ("converter.py", "handlers.py", "handlers.json"):
        h.update((ROOT / "tools" / name).read_bytes())
    return h.hexdigest()


def write_if_changed(path, content):
    if path.exists() and path.read_text(encoding="utf-8") == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return True


def main():
    check = "--check" in sys.argv[1:]
    data_root = ROOT / "data"
    index_path = ROOT / "data_index.jsonl"

    ns_of = {}
    statuses = load_status(data_root)
    old_recs = {r.get("cts_urn"): r for r in load_index()}
    rewritten = set()
    stamp = converter_stamp()
    force = read_converter_stamp() != stamp

    index_rows = []
    n_written = n_pruned = 0
    pending = False

    for name, url in REPOS:
        repo, ref = ensure_repo(name, url)
        new_sha = rev_parse(repo, ref)
        old_sha = read_rev(name)

        for w in list_works(repo, ref):
            ns_of[w] = name
        wanted = set(ns_of)

        changed_works = set()
        for path in changed_xml_paths(repo, old_sha, new_sha):
            m = PATH_RE.match(path)
            if m:
                urn = f"{m.group(1)}.{m.group(2)}"
                if urn in wanted and ns_of[urn] == name:
                    changed_works.add(urn)
        if old_sha is None:
            print(f"{name}: no sync baseline - trusting existing TSVs, "
                  f"generating missing ones")
            changed_works = set()

        works_here = sorted(w for w in wanted if ns_of[w] == name)
        author_of = {}
        for work_urn in works_here:
            group, work = work_urn.split(".")
            src_dir = f"data/{group}/{work}"
            xmls = list_xml(repo, ref, src_dir)
            meta = cts_meta(repo, ref, f"{src_dir}/__cts__.xml")
            if group not in author_of:
                author_of[group] = groupname(repo, ref, group)
            author = author_of[group]
            out_dir = data_root / name / group / work
            keep = set()
            for path in xmls:
                stem = path.rsplit("/", 1)[-1][:-4]
                urn = f"urn:cts:{name}:{stem}"
                tsv_name = stem + ".tsv"
                keep.add(tsv_name)
                rec = meta.get(urn) or {
                    "kind": "translation" if lang_from_urn(stem) == "eng" else "edition",
                    "lang": lang_from_urn(stem),
                    "label": stem,
                    "work_title": "",
                }
                status = statuses.get(urn, "to-process")
                if status != "skip":
                    regen = (force or work_urn in changed_works
                             or status == "to-process"
                             or not (out_dir / tsv_name).exists())
                    if regen:
                        xml = git_show(repo, ref, path)
                        content = serialize(convert_tei(xml))
                        if content.strip().count("\n"):
                            if check:
                                if not (out_dir / tsv_name).exists() or \
                                        (out_dir / tsv_name).read_text(encoding="utf-8") != content:
                                    print(f"  pending: {name}/{group}/{work}/{tsv_name}")
                                    pending = True
                            elif write_if_changed(out_dir / tsv_name, content):
                                n_written += 1
                                rewritten.add(urn)
                                print(f"  updated: {name}/{group}/{work}/{tsv_name}")
                            status = "ingested"
                        else:
                            print(f"  skipped: {name}/{group}/{work}/{tsv_name} "
                                  f"(no citable ref units)")
                rec_out = {"status": status, "cts_urn": urn,
                           "kind": rec["kind"], "lang": rec["lang"],
                           "work_urn": f"urn:cts:{name}:{work_urn}",
                           "label": rec["label"], "author": author,
                           "work_title": rec.get("work_title", "")}
                if urn not in rewritten and (out_dir / tsv_name).exists():
                    old = old_recs.get(urn) or {}
                    if not rec_out["author"] and old.get("author"):
                        rec_out["author"] = old["author"]
                    for k in ("work_title", "xml_cnt", "tsv_cnt", "xml_layers",
                              "tsv_layers", "layer_names",
                              "grains_xml", "grains_tsv",
                              "unnumbered_lines", "uncited_prose",
                              "refsdecl"):
                        if k in old:
                            rec_out[k] = old[k]
                index_rows.append(json.dumps(rec_out, ensure_ascii=False) + "\n")
            if not check and out_dir.exists():
                for f in out_dir.glob("*.tsv"):
                    if f.name not in keep:
                        f.unlink()
                        n_pruned += 1
                        print(f"  pruned:  {f.relative_to(ROOT)}")

        if not check and old_sha != new_sha:
            write_rev(name, new_sha)

    index_content = "".join(index_rows)
    if check:
        if index_path.exists() and index_path.read_text(encoding="utf-8") == index_content:
            pass
        else:
            print("  pending: data_index.jsonl")
            pending = True
        print("up to date" if not pending else "updates pending")
        sys.exit(1 if pending else 0)

    if not check:
        write_converter_stamp(stamp)
    if write_if_changed(index_path, index_content):
        print("updated: data_index.jsonl")
    print(f"done: {n_written} tsv written, {n_pruned} pruned")


if __name__ == "__main__":
    main()
