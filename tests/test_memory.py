import sqlite3
import subprocess

import pytest

from app.memory import approve, backup
from app.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


def commits(repo):
    out = subprocess.run(["git", "log", "--oneline"], cwd=repo, capture_output=True, text=True)
    return len(out.stdout.splitlines())


def test_nothing_is_written_until_settled(store, tmp_path):
    repo = tmp_path / "memory"
    repo.mkdir()
    store.add_proposal(None, "訂單看 orders")
    assert not (repo / "notes.md").exists()


def test_approval_appends_and_commits_once(store, tmp_path):
    repo = tmp_path / "memory"
    repo.mkdir()
    pid = store.add_proposal(None, "第一行\n第二行")
    approve(store, pid, repo)
    approve(store, pid, repo)  # pressing twice changes nothing
    assert (repo / "notes.md").read_text() == "- 第一行 第二行\n"
    assert commits(repo) == 1 and store.proposals() == []


def test_backup_keeps_the_newest(store, tmp_path):
    store.create_card("t", "user")
    out = tmp_path / "backup"
    out.mkdir()
    for day in range(1, 16):
        (out / f"workbench-200001{day:02d}.db").write_text("old")
    made = backup(store.path, out, keep=14)
    names = sorted(p.name for p in out.iterdir())
    assert len(names) == 14 and names[-1] == made.name and "workbench-20000102.db" not in names
    assert sqlite3.connect(made).execute("SELECT title FROM cards").fetchone() == ("t",)
