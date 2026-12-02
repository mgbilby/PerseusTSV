"""Shared merge of QC fields into data_index.jsonl (repo root)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read_jsonl(path):
    """[dict] from a JSONL file.

    Tolerates a UTF-8 BOM; skips blank and unparseable lines with a
    warning instead of raising."""
    if not Path(path).exists():
        return []
    recs = []
    for i, l in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        if not l.strip():
            continue
        try:
            recs.append(json.loads(l))
        except json.JSONDecodeError as e:
            hint = ("; run: python3 tools/index_repair.py"
                    if l.lstrip().startswith(("<<<<<<<", "=======", ">>>>>>>"))
                    else "")
            print(f"  ! {Path(path).name}:{i}: skipping unparseable line "
                  f"({e.msg} at char {e.pos}): {l[:60]!r}{hint}", file=sys.stderr)
    return recs


def merge_fields(counts, keys):
    """counts: {cts_urn: tuple}; keys: field names aligned with the tuples.

    Adds/updates the keys for counted urns and removes them from rows
    with no entry (stale). Writes only when content changed. Blank
    lines are dropped; unparseable lines (e.g. a UTF-8 BOM fragment or
    editor droppings) are kept verbatim and reported."""
    path = ROOT / "data_index.jsonl"
    if not path.exists():
        return False
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    recs = []
    changed = False
    for i, l in enumerate(lines, 1):
        if not l.strip():
            continue
        try:
            r = json.loads(l)
        except json.JSONDecodeError as e:
            hint = ("; run: python3 tools/index_repair.py"
                    if l.lstrip().startswith(("<<<<<<<", "=======", ">>>>>>>"))
                    else "")
            print(f"  ! data_index.jsonl:{i}: unparseable line kept as-is "
                  f"({e.msg} at char {e.pos}): {l[:60]!r}{hint}", file=sys.stderr)
            recs.append(l + "\n")
            continue
        recs.append(r)
        urn = r.get("cts_urn")
        vals = dict(zip(keys, counts[urn])) if urn in counts else {}
        for k in keys:
            if k in vals:
                if r.get(k) != vals[k]:
                    r[k] = vals[k]
                    changed = True
            elif k in r:
                del r[k]
                changed = True
    if changed:
        path.write_text(
            "".join(l if isinstance(l, str)
                    else json.dumps(l, ensure_ascii=False) + "\n"
                    for l in recs),
            encoding="utf-8")
    return changed
