import json

from app.runclient import RunResult


class FakeRun:
    """Stands in for the runner: replies in order and remembers what it was asked."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.lookups = []
        self.images = []

    def __call__(self, prompt, session_id=None, model=None, lookups=None, images=()):
        self.images.append(list(images))
        self.lookups.append(list(lookups or {}))
        self.calls.append((prompt, session_id, model))
        reply = self.replies.pop(0)
        if isinstance(reply, RunResult):
            return reply
        return RunResult(True, reply, "sess-1")


def new_card(title="t"):
    return json.dumps({"card_id": None, "title": title})


def into(card_id):
    return json.dumps({"card_id": card_id, "title": ""})


def actions(text, **kw):
    return f"{text}\n\n```actions\n{json.dumps(kw, ensure_ascii=False)}\n```"


RATE_LIMITED = RunResult(False, rate_limited=True, error="429")
BROKEN = RunResult(False, error="boom")
