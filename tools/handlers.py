#!/usr/bin/env python3
"""Config layer: handlers.json edge-case rules shared by all tools.

User rules live in handlers.json (this folder) and merge over the
built-in defaults below; nothing else needs per-case code.
"""
import json
from pathlib import Path

HANDLERS_PATH = Path(__file__).resolve().parent / "handlers.json"

DEFAULT_HANDLERS = {
    "strip_elements": ["note"],
    "citation_subtypes": ["book", "poem", "card", "chapter", "section", "part"],
    "hidden_styles": ["hidden"],
    "entity_overrides": {},
    "strip_escaped_tags": [],
}

_HANDLERS = None


def load_handlers():
    """handlers.json merged over built-in defaults; cached."""
    global _HANDLERS
    if _HANDLERS is None:
        h = json.loads(json.dumps(DEFAULT_HANDLERS))
        if HANDLERS_PATH.exists():
            try:
                user = json.loads(HANDLERS_PATH.read_text(encoding="utf-8"))
                for k, v in user.items():
                    if isinstance(v, dict) and isinstance(h.get(k), dict):
                        h[k].update(v)
                    else:
                        h[k] = v
            except (json.JSONDecodeError, OSError):
                pass
        _HANDLERS = h
    return _HANDLERS
