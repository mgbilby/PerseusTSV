"""Shared git plumbing for the PerseusTSV tools.

The canonical PerseusDL TEI repos (canonical-greekLit / canonical-latinLit)
are read from full local clones under ~/github/ext/canonical-* when they
exist (no network access), else from blobless partial clones under
.upstream/; every tool reads source XML through git_show instead of a
working-tree checkout.
"""
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UPSTREAM = ROOT / ".upstream"
EXT = Path.home() / "github" / "ext"

REPOS = [
    ("greekLit", "https://github.com/PerseusDL/canonical-greekLit.git"),
    ("latinLit", "https://github.com/PerseusDL/canonical-latinLit.git"),
]

TI_NS = "http://chs.harvard.edu/xmlns/cts3/ti"
CTS_URN = "{%s}urn" % TI_NS
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
PATH_RE = re.compile(r"^data/([A-Za-z]+\d+[a-z]?)/([A-Za-z]+\d+[a-z]?)/")
LANG_RE = re.compile(r"-(grc|lat|eng|heb|ara|fre|ger|ita)\d*$")


def run(args, cwd=None):
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed ({proc.returncode}): "
                           f"{proc.stderr.strip()}")
    return proc.stdout


def origin_head(repo):
    p = subprocess.run(["git", "symbolic-ref", "-q", "refs/remotes/origin/HEAD"],
                       cwd=repo, capture_output=True, text=True)
    if p.returncode == 0:
        return p.stdout.strip()
    for branch in ("origin/master", "origin/main",
                   "refs/heads/master", "refs/heads/main"):
        p = subprocess.run(["git", "rev-parse", "--verify", "-q", branch],
                           cwd=repo, capture_output=True, text=True)
        if p.returncode == 0:
            return branch
    raise SystemExit(f"cannot determine default branch in {repo}")


def ensure_repo(name, url):
    ext = EXT / f"canonical-{name}"
    if (ext / ".git").exists():
        home = str(Path.home())
        shown = str(ext).replace(home, "~", 1) if str(ext).startswith(home) \
            else str(ext)
        print(f"using local clone {shown} (no fetch)...")
        return ext, origin_head(ext)
    dest = UPSTREAM / name
    if not (dest / ".git").exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        print(f"cloning {url} (blobless, no checkout)...")
        run(["git", "clone", "--filter=blob:none", "--no-checkout",
             "--single-branch", url, str(dest)])
    else:
        print(f"fetching {name}...")
        try:
            run(["git", "fetch", "--prune", "origin"], cwd=dest)
        except RuntimeError as e:
            print(f"  ! {name}: fetch failed, using clone as-is "
                  f"({e})", file=sys.stderr)
    return dest, origin_head(dest)


def rev_parse(repo, ref):
    return run(["git", "rev-parse", ref], cwd=repo).strip()


def read_rev(name):
    f = UPSTREAM / f"{name}.rev"
    return f.read_text().strip() if f.exists() else None


def write_rev(name, sha):
    (UPSTREAM / f"{name}.rev").write_text(sha + "\n")


def changed_xml_paths(repo, old, new):
    if old:
        out = run(["git", "diff", "--name-only", f"{old}..{new}", "--", "data"],
                  cwd=repo)
    else:
        out = run(["git", "ls-tree", "-r", "--name-only", new, "--", "data"],
                  cwd=repo)
    return [ln for ln in out.splitlines() if ln.endswith(".xml")]


def list_xml(repo, ref, src_dir):
    out = run(["git", "ls-tree", "-r", "--name-only", ref, "--", src_dir],
              cwd=repo)
    return [ln for ln in out.splitlines()
            if ln.endswith(".xml") and not ln.endswith("__cts__.xml")]


def list_works(repo, ref):
    """Every work directory in the upstream repo, as {work_urn: ns-marker}."""
    out = run(["git", "ls-tree", "-r", "--name-only", ref, "--", "data"],
              cwd=repo)
    works = set()
    for ln in out.splitlines():
        m = PATH_RE.match(ln)
        if m and not ln.endswith("__cts__.xml"):
            works.add(f"{m.group(1)}.{m.group(2)}")
    return works


def git_show(repo, ref, path):
    p = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=repo,
                       capture_output=True, check=True)
    return p.stdout


def lang_from_urn(urn):
    m = LANG_RE.search(urn)
    return m.group(1) if m else "und"


def groupname(repo, ref, group):
    """Author name from a textgroup's __cts__.xml (eng preferred)."""
    try:
        raw = git_show(repo, ref, f"data/{group}/__cts__.xml")
    except subprocess.CalledProcessError:
        return ""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return ""
    best = ""
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] != "groupname":
            continue
        name = (el.text or "").strip()
        if not name:
            continue
        if el.get(XML_LANG) == "eng":
            return name
        best = best or name
    return best


def cts_meta(repo, ref, cts_path):
    """{version_urn: {kind, lang, label, work_title}} from a work's __cts__.xml."""
    try:
        raw = git_show(repo, ref, cts_path)
    except subprocess.CalledProcessError:
        return {}
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {}
    work_title = ""
    for el in list(root):
        if el.tag.rsplit("}", 1)[-1] == "title":
            if el.get(XML_LANG) == "eng":
                work_title = (el.text or "").strip()
                break
            work_title = work_title or (el.text or "").strip()
    meta = {}
    for el in root.iter():
        local = el.tag.rsplit("}", 1)[-1]
        if local not in ("edition", "translation"):
            continue
        urn = el.get(CTS_URN) or el.get("urn") or ""
        if not urn:
            continue
        label = ""
        for child in el:
            if child.tag.rsplit("}", 1)[-1] == "label":
                label = (child.text or "").strip()
        meta[urn] = {
            "kind": local,
            "lang": el.get(XML_LANG) or lang_from_urn(urn),
            "label": label or urn.split(":")[-1],
            "work_title": work_title,
        }
    return meta
