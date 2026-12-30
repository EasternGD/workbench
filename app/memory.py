"""Shared memory: what the agent found out and what the user said. Also the daily database backup."""
import json
import sqlite3
import subprocess
import threading
from contextlib import closing
from datetime import datetime
from pathlib import Path

from app.events import SOURCE
from app.store import TZ, Store

_writing = threading.Lock()  # the page and the worker both write


def approve(store: Store, id: int, repo: Path) -> None:
    """Write one into the notes, in place of what it makes outdated."""
    with _writing:
        found = next((p for p in store.proposals() if p.id == id), None)
        if found is None:
            return
        text, old = " ".join(found.text.split()), {" ".join(x.split()) for x in json.loads(found.replaces)}
        known = remembered(repo)
        old = old.intersection(known) - {text}
        store.settle_proposal(id, "dropped" if text in known else "approved")
        if text in known and not old:
            return
        path = repo / "notes.md"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        lines = [line for line in lines if not (line.startswith("- ") and line[2:] in old)]
        if text not in known:
            lines.append(f"- {text}")
        path.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        for gone in old:
            store.forget_proposals(gone)
        _commit(repo, f"memory: proposal {id}")


def keep(store: Store, repo: Path) -> None:
    """All that waits is remembered without asking.

    Without a turn it was asked about before this rule: not kept if an outside message led to it.
    """
    for p in store.proposals():
        if p.turn_id is None and p.card_id is not None:
            before = [t for t in store.turns(p.card_id) if t.created_at <= p.created_at]
            asked_by = next((t.role for t in reversed(before) if t.role != "agent"), None)
            if asked_by == SOURCE:
                store.settle_proposal(p.id, "dropped")
                continue
            if reply := next((t.id for t in reversed(before) if t.role == "agent"), None):
                store.place_proposal(p.id, reply)
        approve(store, p.id, repo)


def remembered(repo: Path) -> list[str]:
    path = repo / "notes.md"
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    return list(dict.fromkeys(line[2:] for line in lines if line.startswith("- ")))


def forget(repo: Path, text: str) -> None:
    """Out of the notes the agent reads; the history of the folder still has it."""
    with _writing:
        if text not in remembered(repo):
            return
        path = repo / "notes.md"
        lines = path.read_text(encoding="utf-8").splitlines()
        path.write_text("".join(f"{line}\n" for line in lines if line != f"- {text}"), encoding="utf-8")
        _commit(repo, "memory: forget")


def _commit(repo: Path, message: str) -> None:
    def git(*args):
        subprocess.run(["git", "-c", "user.name=workbench", "-c", "user.email=workbench@localhost", *args],
                       cwd=repo, check=True, capture_output=True)

    if not (repo / ".git").exists():
        git("init", "-q")
    git("add", "notes.md")
    git("commit", "-qm", message)


def backup(store_path: str, out_dir: Path, keep: int = 14) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"workbench-{datetime.now(TZ):%Y%m%d}.db"
    with closing(sqlite3.connect(store_path)) as source, closing(sqlite3.connect(target)) as copy:
        source.backup(copy)
    for old in sorted(out_dir.glob("workbench-*.db"))[:-keep]:
        old.unlink()
    return target
