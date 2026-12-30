"""Where messages from other systems come from: one folder each, with source.json (what it is and what to fill in),
adapter.py (runs on the user's computer only) and sample.json (made-up messages). Standard library only."""
import json
from pathlib import Path

HERE = Path(__file__).parent


class Problem(Exception):
    """Why a source cannot be read, in words for the user. Never with a password in it."""


def listed() -> list[dict]:
    found = []
    for path in sorted(HERE.glob("*/source.json")):
        found.append(json.loads(path.read_text(encoding="utf-8")) | {"id": path.parent.name})
    return found


def named(id: str) -> dict:
    """KeyError if there is no such source."""
    return {s["id"]: s for s in listed()}[id]
