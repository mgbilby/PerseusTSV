"""Shared TEI -> TSV converter for PerseusTSV.

Single source of truth for the conversion; imported by update.py,
validate.py, and word_count.py. The ARGumentum app consumes these TSVs
verbatim and does no conversion of its own.

Edge-case rules (element stripping, citation subtypes, hidden styles,
entity overrides) live in handlers.py / handlers.json; scripts need no
per-case code.
"""
import html
import re
import xml.etree.ElementTree as ET

from handlers import load_handlers

TOKEN_RE = re.compile(r"\w+")

DOCTYPE_RE = re.compile(r"<!DOCTYPE[^>[]*(\[[^\]]*\])?>", re.S)
BARE_AMP_RE = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#)")


def strip_elements(xml, names):
    """Remove <name>...</name> innermost-first (handles nesting)."""
    for name in names:
        pat = re.compile(
            rf"<{name}\b[^>]*>(?:(?!<{name}\b|</{name}>).)*?</{name}>", re.S)
        while True:
            stripped = pat.sub("", xml)
            if stripped == xml:
                break
            xml = stripped
    return xml


def local(tag):
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def prepared_body(xml_bytes):
    """Decode and normalize a TEI file to an ElementTree-parsable string.

    Comments and strip_elements (e.g. notes) are removed, DOCTYPEs are
    dropped, and every ampersand that does not open one of the five
    predefined XML entities is escaped, so undefined DTD entities such
    as &lsquo; survive parsing and are resolved later by html.unescape.
    """
    xml = xml_bytes.decode("utf-8", errors="replace")
    xml = re.sub(r"<!--.*?-->", "", xml, flags=re.S)
    xml = strip_elements(xml, load_handlers().get("strip_elements", []))
    xml = DOCTYPE_RE.sub("", xml)
    xml = BARE_AMP_RE.sub("&amp;", xml)
    return xml


def prose_suffix(seen):
    """Suffix for the 2nd+ paragraph of a multi-paragraph prose unit:
    a..z, then aa, ab, ... (seen is the 0-based paragraph index)."""
    out = ""
    while True:
        out = chr(ord("a") + seen % 26) + out
        seen = seen // 26 - 1
        if seen < 0:
            return out


def _strip_tags(fragment):
    txt = html.unescape(fragment)
    for ent, ch in load_handlers().get("entity_overrides", {}).items():
        txt = txt.replace(ent, ch)
    for name in load_handlers().get("strip_escaped_tags", []):
        txt = re.sub(rf"</?\s*{re.escape(name)}\b[^>]*>", "", txt)
    return re.sub(r"\s+", " ", txt).strip()


def convert_tei(xml_bytes):
    """Convert Perseus TEI XML to [(ref, speaker, text), ...].

    Refs follow the CTS
    citation scheme (citation-level textpart numbers joined with '.', ending
    with the line number); layout-only divisions contribute nothing; nested
    content (e.g. <quote><p> inside <p>) belongs to the enclosing row, as
    textContent has it; speaker carries across speaker-less <sp> blocks.

    Numbered <lg> line groups cite as a ref level, and unit n values need
    not be numeric: labels like n="Intro" cite verbatim as ref components.
    Unnumbered text-bearing <l> under a cited chain is harvested as a
    letter-suffix chunk row (like unnumbered <p>), so quoted verse is
    never dropped.
    """
    try:
        root = ET.fromstring(prepared_body(xml_bytes))
    except ET.ParseError:
        return []
    body = next((el for el in root.iter() if local(el.tag) == "body"), None)
    if body is None:
        return []
    handlers = load_handlers()
    subtypes = set(handlers["citation_subtypes"])
    hidden = set(handlers.get("hidden_styles", []))

    stack = []
    seen_refs = {}
    rows = []
    state = {"speaker": ""}

    def walk(el):
        for child in el:
            if not isinstance(child.tag, str):
                continue
            tag = local(child.tag)
            if re.fullmatch(r"div[1-7]?|ab|lg", tag):
                subtype = (child.get("subtype") or "").lower()
                n = child.get("n") or ""
                t = child.get("type") or ""
                contributed = (bool(n)
                               and ((t == "textpart" and subtype in subtypes)
                                    or (re.fullmatch(r"div[1-7]|ab", tag)
                                        and t in subtypes)
                                    or tag == "lg"))
                if contributed:
                    stack.append(n)
                state["speaker"] = ""
                walk(child)
                if contributed and (child.text or "").strip():
                    text = _strip_tags(child.text)
                    if text:
                        rows.append((".".join(stack), state["speaker"], text))
                if contributed:
                    stack.pop()
            elif tag == "l":
                if hidden & set((child.get("style") or "").split()):
                    continue
                n = child.get("n") or ""
                text = _strip_tags("".join(child.itertext()))
                if n and text:
                    rows.append((".".join(stack + [n]), state["speaker"], text))
                elif not n and text and stack:
                    base = ".".join(stack)
                    seen = seen_refs.get(base, 0)
                    seen_refs[base] = seen + 1
                    rows.append((f"{base}{prose_suffix(seen)}",
                                 state["speaker"], text))
            elif tag == "p":
                text = _strip_tags("".join(child.itertext()))
                n = child.get("n") or ""
                if not text:
                    continue
                if n:
                    ref = ".".join(stack + [n])
                elif stack:
                    base = ".".join(stack)
                    seen = seen_refs.get(base, 0)
                    seen_refs[base] = seen + 1
                    ref = f"{base}{prose_suffix(seen)}" if seen else base
                else:
                    continue
                rows.append((ref, state["speaker"], text))
            elif tag == "speaker":
                state["speaker"] = _strip_tags("".join(child.itertext()))
            else:
                walk(child)

    walk(body)
    return rows


def serialize(rows):
    return "ref\tspeaker\ttext\n" + "".join(
        f"{ref}\t{speaker}\t{text}\n" for ref, speaker, text in rows)
