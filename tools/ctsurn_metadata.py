#!/usr/bin/env python3
"""Mirror canonical Perseus __cts__.xml metadata beside each work's TSVs.

Usage:
  python3 tools/ctsurn_metadata.py           # sync all works
  python3 tools/ctsurn_metadata.py --check   # report pending only
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from upstream import REPOS, UPSTREAM

DATA = HERE.parent / "data"


def cts_rels(ns):
    out = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", "HEAD", "--", "data"],
        cwd=UPSTREAM / ns, capture_output=True, text=True, check=True).stdout
    return [Path(p).relative_to("data") for p in out.splitlines()
            if p.endswith("__cts__.xml")]


def main():
    check = "--check" in sys.argv[1:]
    n = 0
    for ns, _ in REPOS:
        for rel in cts_rels(ns):
            dest = DATA / ns / rel
            if not any(dest.parent.rglob("*.tsv")):
                continue
            raw = subprocess.run(
                ["git", "show", f"HEAD:data/{rel}"], cwd=UPSTREAM / ns,
                capture_output=True, check=True).stdout
            if dest.exists() and dest.read_bytes() == raw:
                continue
            if check:
                print(f"pending: {ns}/{rel}")
                n += 1
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
            n += 1
            print(f"synced: {ns}/{rel}")
    print(f"{'pending' if check else 'synced'}: {n} metadata file(s)")


if __name__ == "__main__":
    main()
