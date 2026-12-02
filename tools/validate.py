#!/usr/bin/env python3
"""Random-sample validator for the TEI->TSV converter.

Samples N editions at random from the .upstream/ clones (created and
maintained by tools/update.py), converts each with the Python converter,
and runs structural checks:

  * TSV shape: every line has exactly ref, speaker, text columns
  * text is non-empty and free of leaked markup and unresolved entities
    (editorial <bracket> marks, (), [], {} embedded in the text are
    legitimate content and pass through untouched)
  * refs are well-formed numeric components (with optional letter suffix)
  * refs are strictly increasing in CTS order
  * duplicate refs are counted and reported
  * ref depth consistency (deviations from the modal depth are reported,
    e.g. the .a/.b suffixes of multi-paragraph prose units)
  * speaker column is clean (no markup/entities)

Usage:
  python3 tools/validate.py                 # 10 greek + 10 latin editions
  python3 tools/validate.py --n-per-lang 5 --seed 7
  python3 tools/validate.py --corpus        # structural QC of every committed
                                            # TSV + data_index.jsonl cross-checks
  python3 tools/validate.py --prune-source-prs [--dry-run]
                                            # re-verify sourcePRcandidates.txt
                                            # entries, drop stale ones
"""
import argparse
import random
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from converter import convert_tei, prepared_body, serialize
from handlers import load_handlers
from index_utils import read_jsonl
from upstream import REPOS, ensure_repo, rev_parse, git_show

PATH_RE = re.compile(r"^data/([A-Za-z]+\d+[a-z]?)/([A-Za-z]+\d+[a-z]?)/[^/]+\.xml$")
REF_PART = re.compile(r"^(\d+(_\d+)*)([a-z]*)$")
LEAK_RE = re.compile(r"&#\d+;|&[A-Za-z][A-Za-z0-9]+;|<[a-zA-Z/!][^>]*>")
TEI_TAG_RE = re.compile(r"^<\s*/?\s*([a-z]+)\b", re.I)

# TEI element names; a bracketed token starting with one of these is markup
# residue, anything else (<RestoredWord> etc.) is editorial text.
TEI_TAGS = {
    "teiheader", "filedesc", "text", "body", "div", "div1", "div2", "div3",
    "p", "l", "lg", "sp", "speaker", "note", "milestone", "pb", "cb", "lb",
    "gap", "unclear", "supplied", "sic", "choice", "abbr", "expan", "add",
    "del", "reg", "orig", "quote", "said", "q", "cit", "ref", "bibl",
    "foreign", "emph", "hi", "gloss", "term", "seg", "ab", "w", "m", "num",
    "measure", "amount", "date", "name", "persname", "placename", "orgname",
    "geogname", "rolename", "head", "title", "titlepart", "author", "editor",
    "castlist", "castitem", "role", "roledesc", "actor", "anchor", "space",
}


def is_leak(token):
    """True for genuine markup/entity residue; editorial angle brackets
    in the text (e.g. <RestoredWord>, Latin praenomina <M.> <Cn.>) pass
    through by design."""
    if not token.startswith("<"):
        return True  # unresolved entity residue
    if re.fullmatch(r"<[A-Za-z]{1,3}\.[0-9]*>", token):
        return False  # editorial abbreviation, not a tag
    m = TEI_TAG_RE.match(token)
    return bool(m and m.group(1).lower() in TEI_TAGS)


def all_edition_paths(repo, ref):
    out = subprocess.run(["git", "ls-tree", "-r", "--name-only", ref, "--", "data"],
                         cwd=repo, check=True, capture_output=True,
                         text=True).stdout
    return [ln for ln in out.splitlines()
            if PATH_RE.match(ln) and not ln.endswith("__cts__.xml")]


def _converter_suffix(ref):
    comps = ref.split(".")
    return (len(comps) > 1 and re.fullmatch(r"[a-z]+", comps[-1])
            and all(REF_PART.match(c) for c in comps[:-1]))


def ref_key(ref):
    parts = []
    for comp in ref.split("."):
        m = REF_PART.match(comp)
        if not m:
            return None
        parts.append((int(m.group(1)), len(m.group(3)), m.group(3)))
    return parts


def cts_lt(a, b):
    for x, y in zip(a, b):
        if x != y:
            return x < y
    return len(a) < len(b)


def classify(body, rows):
    """cheap work-type label: drama / verse / prose / other."""
    if any(speaker for _r, speaker, _t in rows):
        return "drama"
    l_cnt = len(re.findall(r"<l\b", body))
    p_cnt = len(re.findall(r"<p\b", body))
    if l_cnt >= p_cnt and l_cnt:
        return "verse"
    if p_cnt:
        return "prose"
    return "other"


def stratified_select(repo, ref, paths, rng, args, exclude):
    """pick n editions, one per author (textgroup), with per-type minimums."""
    mins = {"drama": args.min_drama, "verse": args.min_verse,
            "prose": args.min_prose}
    total_min = sum(mins.values())
    if total_min > args.n_per_lang:
        scale = args.n_per_lang / total_min
        mins = {t: int(m * scale) for t, m in mins.items()}
    by_group = {}
    for p in paths:
        if p in exclude:
            continue
        by_group.setdefault(p.split("/")[1], []).append(p)
    groups = sorted(by_group)
    rng.shuffle(groups)
    candidates = []
    for g in groups:
        candidates.append((g, rng.choice(by_group[g])))
        if len(candidates) >= args.max_candidates:
            break
    rng.shuffle(candidates)

    buf_target = {t: m + 4 for t, m in mins.items()}
    buf_counts = Counter()
    buffer = []
    for group, path in candidates:
        xml = git_show(repo, ref, path)
        rows = convert_tei(xml)
        wtype = classify(prepared_body(xml), rows)
        buffer.append((group, path, wtype))
        buf_counts[wtype] += 1
        if all(buf_counts[t] >= buf_target[t] for t in mins):
            break
    if len(buffer) < len(candidates):
        print(f"  (classified {len(buffer)} candidate editions from "
              f"{len(set(g for g, _p, _t in buffer))} authors)")

    chosen, used = [], set()
    for t in ("drama", "verse", "prose"):
        got = 0
        for group, path, wtype in buffer:
            if got >= mins[t]:
                break
            if wtype == t and group not in used:
                chosen.append(path)
                used.add(group)
                got += 1
    for group, path, wtype in buffer:
        if len(chosen) >= args.n_per_lang:
            break
        if path not in chosen and group not in used:
            chosen.append(path)
            used.add(group)
    for group, path, wtype in buffer:
        if len(chosen) >= args.n_per_lang:
            break
        if path not in chosen:
            chosen.append(path)

    dist = Counter(t for g, p, t in buffer if p in chosen)
    print(f"  selected {len(chosen)} editions from {len(used)} authors; "
          f"types: " + ", ".join(f"{t}={c}" for t, c in sorted(dist.items())))
    unmet = {t: mins[t] - dist.get(t, 0) for t in mins if dist.get(t, 0) < mins[t]}
    if unmet:
        print(f"  ! type minimums not met: {unmet}")
    return chosen


def check_edition(name, path, rows):
    """returns (problems, quirks): problems fail the run (converter
    soundness), quirks are upstream data oddities faithfully mirrored."""
    problems, quirks = [], []
    if not rows:
        quirks.append("no citable lines (legacy/fragment encoding)")
        return problems, quirks

    depths = Counter()
    malformed = 0
    for ref, speaker, text in rows:
        comps = ref.split(".")
        converter_suffix = (len(comps) > 1 and re.fullmatch(r"[a-z]+", comps[-1])
                            and all(REF_PART.match(c) for c in comps[:-1]))
        k = ref_key(ref)
        if k is None and not converter_suffix:
            malformed += 1
        elif k is not None:
            depths[len(k)] += 1
        if "\t" in text or "\n" in text or "\t" in speaker or "\n" in speaker:
            problems.append(f"embedded whitespace in row {ref!r}")
        if not text:
            problems.append(f"empty text at {ref!r}")
        m = LEAK_RE.search(text)
        if m and is_leak(m.group(0)):
            problems.append(f"leaked markup/entity {m.group(0)!r} at {ref!r}")
        m = LEAK_RE.search(speaker)
        if m and is_leak(m.group(0)):
            problems.append(f"leaked markup/entity in speaker {speaker!r} at {ref!r}")
    if malformed:
        bad = [r for r, _s, _t in rows
               if ref_key(r) is None and not _converter_suffix(r)]
        quirks.append(f"{malformed} non-numeric ref component(s), "
                      f"e.g. {bad[:5]}")

    prev = None
    unordered = 0
    seen = Counter()
    for ref, _speaker, _text in rows:
        k = ref_key(ref)
        if k is None:
            continue
        seen[ref] += 1
        if prev is not None and not cts_lt(prev, k):
            unordered += 1
        prev = k
    if unordered:
        quirks.append(f"{unordered} out-of-order ref(s) (upstream n values)")
    dups = {r: c for r, c in seen.items() if c > 1}
    if dups:
        quirks.append(f"{len(dups)} duplicated ref(s) (upstream n values), "
                      f"e.g. {sorted(dups)[:5]}")

    if depths:
        mode_depth, mode_count = depths.most_common(1)[0]
        odd = sorted(r for r, _s, _t in rows
                     if ref_key(r) is not None and len(ref_key(r)) != mode_depth)
        if odd:
            quirks.append(f"depth mode {mode_depth} "
                          f"({mode_count}/{len(rows)} rows); "
                          f"{len(odd)} at other depths, e.g. {odd[:5]}")
    if not problems and not quirks:
        quirks.append("clean")
    return problems, quirks


def read_tsv_rows(path):
    """(rows, problems) from a committed TSV; rows are (ref, speaker, text)."""
    rows, problems = [], []
    with open(path, encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            line = line.rstrip("\n")
            parts = line.split("\t")
            if i == 1:
                if parts[:3] != ["ref", "speaker", "text"]:
                    problems.append(f"bad header: {line[:40]!r}")
                continue
            if len(parts) != 3:
                problems.append(f"line {i}: {len(parts)} columns (want 3)")
                continue
            rows.append((parts[0], parts[1], parts[2]))
    return rows, problems


def corpus_main(args):
    """--corpus: structural QC of every committed TSV, plus cross-checks
    that data_index.jsonl agrees with what is on disk. Offline and fast
    (no .upstream access); the publish gate for the committed corpus."""
    data_root = HERE.parent / "data"
    index_path = HERE.parent / "data_index.jsonl"
    if not data_root.exists():
        raise SystemExit("no data/ directory - run tools/update.py first")
    recs = read_jsonl(index_path) if index_path.exists() else []
    by_urn = {r.get("cts_urn"): r for r in recs if r.get("cts_urn")}
    exclude = set()
    if args.exclude:
        exclude = {ln.strip() for ln in Path(args.exclude).read_text().splitlines()
                   if ln.strip() and not ln.startswith("#")}

    failures = index_failures = total_rows = 0
    seen_tsv = set()
    source_prs = {}

    for tsv in sorted(data_root.rglob("*.tsv")):
        rel = tsv.relative_to(data_root)
        urn = f"urn:cts:{rel.parts[0]}:{tsv.stem}"
        seen_tsv.add(urn)
        if str(rel) in exclude:
            continue
        rows, problems = read_tsv_rows(tsv)
        more, quirks = check_edition(rel.parts[0], str(rel), rows)
        problems += more
        total_rows += len(rows)
        if problems:
            failures += 1
        print(f"  [{'FAIL' if problems else 'pass'}] {'/'.join(rel.parts)} "
              f"({len(rows)} rows)")
        for p in problems:
            print(f"         ! {p}")
        for q in quirks:
            if q != "clean":
                print(f"         ~ {q}")
        if args.save_source_prs:
            issues = source_pr_issues(quirks)
            if issues:
                source_prs.setdefault(urn, (str(rel), []))[1].extend(issues)

        rec = by_urn.get(urn)
        if rec is None:
            print("         ! TSV on disk but absent from data_index.jsonl")
            index_failures += 1
        else:
            st = rec.get("status")
            if st == "skip":
                print("         ! TSV on disk but status=skip")
                index_failures += 1
            elif st != "ingested":
                print(f"         ! TSV on disk but status={st!r}")
                index_failures += 1
            cnt = rec.get("grains_tsv")   # row-count field (tsv_cnt is words)
            if cnt is not None and cnt != len(rows):
                print(f"         ! index grains_tsv={cnt} but TSV has "
                      f"{len(rows)} data rows")
                index_failures += 1

    for urn in sorted(set(by_urn) - seen_tsv):
        if by_urn[urn].get("status") == "ingested":
            print(f"  [FAIL] {urn}: status=ingested but no TSV on disk")
            index_failures += 1

    if args.save_source_prs and source_prs:
        save_source_prs(Path(HERE).parent / "sourcePRcandidates.txt", source_prs)
        print(f"sourcePRcandidates.txt updated ({len(source_prs)} edition(s) this run)")

    statuses = Counter(r.get("status", "<none>") for r in by_urn.values())
    print(f"\ncorpus: {len(seen_tsv)} TSV(s), {total_rows} rows, "
          f"{failures} structurally failing edition(s), "
          f"{index_failures} index mismatch(es)")
    print("index statuses: " + ", ".join(f"{k}={v}" for k, v
          in sorted(statuses.items(), key=lambda kv: str(kv[0]))))
    sys.exit(1 if failures or index_failures else 0)


def fresh_main(args):
    """--fresh: comprehensive converter-soundness + drift gate. Converts
    EVERY upstream edition and (a) runs the structural checks on the
    fresh output, (b) byte-compares it against the committed TSV under
    data/, and (c) cross-checks coverage in both directions (upstream
    edition without a committed TSV, committed TSV without upstream
    XML). Replaces sampled runs in the QC pass; heaviest step (parses
    every upstream XML)."""
    data_root = HERE.parent / "data"
    if not data_root.exists():
        raise SystemExit("no data/ directory - run tools/update.py first")
    exclude = set()
    if args.exclude:
        exclude = {ln.strip() for ln in Path(args.exclude).read_text().splitlines()
                   if ln.strip() and not ln.startswith("#")}

    committed = {}
    for p in sorted(data_root.rglob("*.tsv")):
        committed[f"urn:cts:{p.relative_to(data_root).parts[0]}:{p.stem}"] = \
            p.read_text(encoding="utf-8")

    failures = drift = missing = extra = total_rows = 0
    seen = set()
    for name, url in REPOS:
        repo, ref = ensure_repo(name, url)
        head = rev_parse(repo, ref)
        print(f"\n== {name} @ {head[:10]} ==")
        paths = all_edition_paths(repo, ref)
        for path in paths:
            stem = path.rsplit("/", 1)[-1][:-4]
            urn = f"urn:cts:{name}:{stem}"
            seen.add(urn)
            rel = f"{name}/{path[len('data/'):][:-4]}.tsv"
            xml = git_show(repo, ref, path)
            rows = convert_tei(xml)
            total_rows += len(rows)
            problems, quirks = check_edition(name, path, rows)
            fresh = serialize(rows)
            if urn in committed:
                if committed[urn] != fresh:
                    problems.append("committed TSV differs from fresh conversion")
                    if str(rel) not in exclude:
                        drift += 1
                elif not committed[urn].strip().count("\n"):
                    problems.append("committed TSV is empty (header only)")
                    if str(rel) not in exclude:
                        extra += 1
            elif fresh.strip().count("\n"):
                problems.append("upstream edition has no committed TSV")
                if str(rel) not in exclude:
                    missing += 1
            status = "FAIL" if problems else "pass"
            if problems and str(rel) not in exclude:
                failures += 1
            print(f"  [{status}] {rel} ({len(rows)} rows)")
            if urn in committed and committed[urn] != fresh:
                for a, b in zip(committed[urn].splitlines(), fresh.splitlines()):
                    if a != b:
                        print(f"         ! drift: committed {a[:60]!r}")
                        print(f"         ! fresh   {b[:60]!r}")
                        break
            for p in problems:
                print(f"         ! {p}")
            for q in quirks:
                if q != "clean":
                    print(f"         ~ {q}")

    for urn in sorted(set(committed) - seen):
        print(f"  [FAIL] {urn}: committed TSV has no upstream source XML")
        extra += 1
        failures += 1

    print(f"\nfresh: {len(seen)} upstream edition(s), {total_rows} rows, "
          f"{drift} drifted, {missing} without committed TSV, "
          f"{extra} stale/empty, {failures} failing (after --exclude)")
    sys.exit(1 if failures or drift or missing else 0)


UPSTREAM_FIX_HEADER = (
    "# sourcePRcandidates.txt\n"
    "# Editions whose canonical Perseus TEI-XML shows deficiencies that should\n"
    "# be corrected in the upstream PerseusDL canonical-greekLit / canonical-latinLit\n"
    "# repos. Maintained by tools/validate.py --save-source-prs (entries are\n"
    "# merged across runs, keyed by edition URN; remove an entry once fixed)\n"
    "# and re-verified/pruned by tools/validate.py --prune-source-prs.\n"
)


def load_source_prs(path):
    """parse existing sourcePRcandidates.txt -> {urn: entry_lines}"""
    entries = {}
    cur_urn = None
    if not Path(path).exists():
        return entries
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.startswith("urn:cts:"):
            cur_urn = line.split()[0]
            entries[cur_urn] = [line]
        elif cur_urn and line.strip() and not line.startswith("#"):
            entries[cur_urn].append(line)
    return entries


def save_source_prs(path, records):
    """merge {urn: (path, [issues])} into sourcePRcandidates.txt."""
    entries = load_source_prs(path)
    for urn, (path_, issues) in records.items():
        lines = [f"{urn} ({path_})"]
        lines += [f"  issue: {i}" for i in issues]
        entries[urn] = lines
    body = UPSTREAM_FIX_HEADER + "\n".join(
        "\n".join(entries[u]) for u in sorted(entries)) + "\n"
    Path(path).write_text(body, encoding="utf-8")


def locate_edition(repo, ref, stem):
    """upstream path for an edition stem; recovers entries whose recorded
    path went stale. None when the stem is absent or ambiguous."""
    try:
        out = subprocess.run(
            ["git", "ls-tree", "-r", "--name-only", ref, "--", "data"],
            cwd=repo, check=True, capture_output=True, text=True).stdout
    except subprocess.CalledProcessError:
        return None
    hits = [ln for ln in out.splitlines() if ln.endswith(f"/{stem}.xml")]
    return hits[0] if len(hits) == 1 else None


def _hierarchy_oddities(names, chains):
    """True for the two 'inconsistent hierarchy tagging' patterns: mixed
    unit names at the same depth (complex layer_names) and one unit kind
    wrapping at different depths (level-skips)."""
    if "+" in names:
        return True
    depths = {}
    for chain in chains:
        for i, kind in enumerate(chain):
            depths.setdefault(kind, set()).add(i)
    return any(len(d) > 1 for d in depths.values())


def _refsdecl_check(xml_bytes, subtypes):
    """(unaligned, hierarchy_odd, has_scheme) with the same alignment rule
    that layer_count.py applies between declared refsDecl and walked
    names."""
    from layer_count import xml_layers
    try:
        _xd, names, chains, scheme, chunk_bases = xml_layers(xml_bytes,
                                                             subtypes)
    except Exception:  # noqa: BLE001
        return False, False, False
    if not scheme:
        return False, _hierarchy_oddities(names, chains), False
    cmp_names = names
    if chunk_bases:
        levels = []
        for lv in names.split("|"):
            kept = [u for u in lv.split("+") if u != "paragraph"]
            if kept:
                levels.append("+".join(kept))
        cmp_names = "|".join(levels)
    unaligned = not (scheme == cmp_names or cmp_names.endswith("|" + scheme))
    return unaligned, _hierarchy_oddities(names, chains), True


def prune_main(args):
    """--prune-source-prs: re-verify every candidate in
    sourcePRcandidates.txt against the current upstream XML and drop the
    entries whose recorded issue no longer reproduces. Unverifiable
    entries (source XML unavailable) are always kept."""
    path = HERE.parent / "sourcePRcandidates.txt"
    entries = load_source_prs(path)
    if not entries:
        print("sourcePRcandidates.txt: no entries to verify")
        return
    subtypes = load_handlers()["citation_subtypes"]
    repo_urls = dict(REPOS)
    repos = {}
    pruned, unchecked, notes = [], [], {}
    for urn in sorted(entries):
        lines = entries[urn]
        ns = urn.split(":")[2] if urn.count(":") >= 2 else ""
        stem = urn.rsplit(":", 1)[-1]
        rel = ""
        m = re.search(r"\(([^)]+)\)", lines[0])
        if m:
            rel = re.sub(rf"^data/{ns}/", "data/", m.group(1))
        pair = repos.get(ns)
        if pair is None and ns in repo_urls:
            pair = repos[ns] = ensure_repo(ns, repo_urls[ns])
        xml = None
        if pair and rel:
            repo, ref = pair
            try:
                xml = git_show(repo, ref, rel)
            except Exception:  # noqa: BLE001
                xml = None
            if xml is None:
                found = locate_edition(repo, ref, stem)
                if found:
                    try:
                        xml = git_show(repo, ref, found)
                        rel = found
                    except Exception:  # noqa: BLE001
                        xml = None
        if xml is None:
            print(f"  [??] {urn}: source XML unavailable upstream - kept")
            unchecked.append(urn)
            continue
        rows = convert_tei(xml)
        problems, quirks = check_edition(ns, rel, rows)
        issues = [ln.strip()[7:] for ln in lines[1:]
                  if ln.strip().startswith("issue: ")]
        low = " ".join(issues).lower()
        refsdecl_flavor = ("refsdecl" in low or "citation scheme" in low
                           or "malformed" in low)
        hierarchy_flavor = ("inconsistent hierarchy" in low
                            or "level-skip" in low
                            or "mixed unit" in low)
        unaligned, odd, has_scheme = _refsdecl_check(xml, subtypes)
        repro = []
        if refsdecl_flavor and unaligned:
            repro.append("refsDecl still unaligned")
        if "legacy" in low or "no citable" in low or "empty tsv" in low \
                or "jebb_page" in low:
            if not rows:
                repro.append("still yields no rows")
        if "non-numeric" in low or "leaked into n" in low:
            if any("non-numeric" in q for q in quirks):
                repro.append("still non-numeric refs")
        if "duplicate" in low:
            if any("duplicated ref" in q for q in quirks):
                repro.append("still duplicate refs")
        if "markup" in low or "entit" in low or "leak" in low:
            if any("leaked markup" in p for p in problems):
                repro.append("still leaked markup/entities")
        if hierarchy_flavor and odd:
            repro.append("hierarchy still inconsistent")
        mapped = (refsdecl_flavor or hierarchy_flavor
                  or any(k in low for k in (
                      "legacy", "no citable", "empty tsv", "jebb_page",
                      "non-numeric", "leaked into n", "duplicate",
                      "markup", "entit", "leak")))
        if not repro and not mapped:
            if problems or any(q != "clean" for q in quirks):
                repro.append("conversion still not clean")
        if repro or problems:
            print(f"  [keep] {urn}: " + "; ".join(repro + problems))
        else:
            pruned.append(urn)
            notes[urn] = (f"{len(rows)} rows, no problems; refsDecl "
                          + ("aligned" if has_scheme else "undeclared"))

    still = len(entries) - len(pruned) - len(unchecked)
    print(f"\nprune-source-prs: {len(entries)} candidate(s) re-verified, "
          f"{len(pruned)} stale, {still} still valid, "
          f"{len(unchecked)} unverifiable")
    if pruned:
        print(f"stale entries ({'would remove' if args.dry_run else 'removed'}) "
              f"- recorded issue no longer reproduces:")
        for urn in pruned:
            print(f"  - {urn}: {notes[urn]}")
    if unchecked:
        print("unverifiable entries (source XML unavailable) - kept:")
        for urn in unchecked:
            print(f"  ! {urn}")
    if args.dry_run:
        print("dry run: sourcePRcandidates.txt not modified")
        return
    if pruned:
        body = UPSTREAM_FIX_HEADER + "\n".join(
            "\n".join(entries[u]) for u in sorted(entries)
            if u not in pruned) + "\n"
        path.write_text(body, encoding="utf-8")
        print(f"sourcePRcandidates.txt rewritten: "
              f"{len(entries) - len(pruned)} entries kept")
    else:
        print("sourcePRcandidates.txt unchanged (nothing stale)")


def source_pr_issues(quirks):
    """map validator quirks to upstream-correctable issue descriptions."""
    issues = []
    for q in quirks:
        if "no citable lines" in q:
            issues.append("legacy encoding without CTS-compliant citation "
                          "structure (pre-CTS div1-style or fragment-only "
                          "content); yields an empty TSV")
        elif "non-numeric ref component" in q and "e.g." in q:
            issues.append("non-numeric n values on cited elements " +
                          q[q.index("e.g."):])
        elif "duplicated ref" in q and "e.g." in q:
            issues.append("duplicate n values at the same citation level " +
                          q[q.index("e.g."):])
        elif "leaked markup" in q:
            issues.append("unresolved entities or stray markup in text " + q)
    return issues


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--corpus", action="store_true",
                    help="check every committed TSV under data/ (structural "
                         "checks + data_index.jsonl cross-checks) instead of "
                         "sampling fresh conversions from .upstream/")
    ap.add_argument("--fresh", action="store_true",
                    help="comprehensive: convert EVERY upstream edition, run "
                         "structural checks, and byte-compare against the "
                         "committed TSV (converter soundness + drift gate; "
                         "replaces sampled runs; heaviest step)")
    ap.add_argument("--n-per-lang", type=int, default=10)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--stratified", action="store_true",
                    help="one edition per author (textgroup), balanced across "
                         "drama/verse/prose via --min-drama/--min-verse/--min-prose")
    ap.add_argument("--min-drama", type=int, default=8)
    ap.add_argument("--min-verse", type=int, default=12)
    ap.add_argument("--min-prose", type=int, default=12)
    ap.add_argument("--exclude", help="file with edition paths (one per line) to skip")
    ap.add_argument("--max-candidates", type=int, default=300)
    ap.add_argument("--save-sample", help="write the sampled paths to this file")
    ap.add_argument("--save-source-prs", action="store_true",
                    help="record editions with upstream-correctable deficiencies "
                         "in sourcePRcandidates.txt (merged across runs)")
    ap.add_argument("--prune-source-prs", action="store_true",
                    help="re-verify every sourcePRcandidates.txt entry against "
                         "current upstream XML and drop entries whose recorded "
                         "issue no longer reproduces")
    ap.add_argument("--dry-run", action="store_true",
                    help="with --prune-source-prs: report verdicts without "
                         "rewriting the file")
    args = ap.parse_args()
    if args.prune_source_prs:
        prune_main(args)
        return
    if args.corpus:
        corpus_main(args)
        return
    if args.fresh:
        fresh_main(args)
        return
    exclude = set()
    if args.exclude:
        exclude = {ln.strip() for ln in Path(args.exclude).read_text().splitlines()
                   if ln.strip() and not ln.startswith("#")}

    total_rows = 0
    failures = 0
    all_samples = []
    source_prs = {}
    for name, url in [("greekLit", "https://github.com/PerseusDL/canonical-greekLit.git"),
                      ("latinLit", "https://github.com/PerseusDL/canonical-latinLit.git")]:
        repo, ref = ensure_repo(name, url)
        head = rev_parse(repo, ref)
        print(f"\n== {name} @ {head[:10]} ==")
        paths = all_edition_paths(repo, ref)
        rng = random.Random(args.seed)
        if args.stratified:
            sample = stratified_select(repo, ref, paths, rng, args, exclude)
        else:
            pool = [p for p in paths if p not in exclude]
            sample = sorted(rng.sample(pool, min(args.n_per_lang, len(pool))))
        all_samples.extend(sample)
        print(f"sampling {len(sample)} of {len(paths)} editions "
              f"(seed {args.seed})")

        batch = []
        for path in sample:
            xml = git_show(repo, ref, path)
            batch.append((path, xml.decode("utf-8", errors="replace")))

        for path, xml in batch:
            rows = convert_tei(xml.encode("utf-8"))
            total_rows += len(rows)
            problems, quirks = check_edition(name, path, rows)
            status = "FAIL" if problems else "pass"
            if problems:
                failures += 1
            print(f"  [{status}] {path} ({len(rows)} rows)")
            for p in problems:
                print(f"         ! {p}")
            for q in quirks:
                print(f"         ~ {q}")
            urn = None
            m = re.search(r"^data/[^/]+/[^/]+/([^/]+)\.xml$", path)
            if m:
                urn = f"urn:cts:{name}:{m.group(1)}"
            issues = source_pr_issues(quirks)
            if urn and issues:
                source_prs.setdefault(urn, (path, []))[1].extend(issues)
    if args.save_source_prs:
        save_source_prs(Path(HERE).parent / "sourcePRcandidates.txt", source_prs)
        print(f"sourcePRcandidates.txt updated ({len(source_prs)} edition(s) this run)")
    if args.save_sample:
        Path(args.save_sample).write_text("".join(s + "\n" for s in all_samples))
        print(f"sample paths written to {args.save_sample}")
    print(f"\nchecked 2 x {args.n_per_lang} editions, {total_rows} rows total, "
          f"{failures} failing edition(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
