"""A first installation says what is missing instead of getting stuck."""
import os
import shutil
import subprocess
import threading
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.runclient import NO_ACCOUNT, RunResult
from app.store import TZ, Store
from app.web import create_app, hash_password
from app.worker import SIGN_IN, process_one
from runner import worker
from runner.accounts import MISSING, Accounts
from tests.fakes import FakeRun

ROOT = Path(__file__).parent.parent


def program(folder: Path, name: str, script: str) -> None:
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(f"#!/bin/sh\n{script}\n")
    (folder / name).chmod(0o755)


@pytest.fixture
def install(tmp_path):
    """Fake docker and curl, which write down how they were asked."""
    (tmp_path / "settings.env").write_text(
        f'SERVER_SSH=""\nSERVER_DIR="{tmp_path}/center"\nSERVER_DOCKER="docker"\nBIND_IP=127.0.0.1\nTZ=UTC\n'
        'APP_UID=12345\nAPP_GID=12345\nDB_NAME=""\nWORKBENCH_URL="http://127.0.0.1:8780"\n')
    (tmp_path / "repo-map.md").write_text("map")
    (tmp_path / "center" / "secrets").mkdir(parents=True)
    (tmp_path / "center" / "secrets" / "app.env").write_text("X=1\n")
    program(tmp_path / "bin", "docker", f'echo "$@" >> {tmp_path}/docker.log\n[ "$1" != logs ] || echo "unable to open database file"')

    def run(script, curl='echo "<input name=password>"', path=None):
        program(tmp_path / "bin", "curl", curl)
        env = os.environ | {"CFG": str(tmp_path), "PATH": path or f"{tmp_path}/bin:{os.environ['PATH']}", "OPEN_WAIT": "1",
                            "SECRETS_DIR": str(tmp_path / "secrets")}
        return subprocess.run(["bash", str(ROOT / "deploy" / script)], env=env, capture_output=True, text=True, timeout=60)

    return run


def test_on_this_computer_the_center_runs_as_the_current_user(install, tmp_path):
    done = install("center.sh")
    assert done.returncode == 0, done.stderr
    assert f"--user {os.getuid()}:{os.getgid()} " in (tmp_path / "docker.log").read_text()


def test_a_page_that_does_not_open_is_a_failure_with_the_reason(install):
    done = install("center.sh", curl='echo "curl: (7) Failed to connect" >&2; exit 7')
    assert done.returncode == 1
    assert "網頁打不開" in done.stderr and "Failed to connect" in done.stderr and "unable to open database file" in done.stderr


def test_without_claude_the_installation_says_so_before_anything_else(install, tmp_path):
    for name in ("bash", "sh", "dirname"):
        program(tmp_path / "bin", name, f'exec {shutil.which(name)} "$@"')
    done = install("local.sh", path=str(tmp_path / "bin"))
    assert done.returncode == 1 and "沒有裝 Claude Code" in done.stderr
    assert not (tmp_path / "docker.log").exists()


def test_the_settings_say_that_claude_code_is_missing(tmp_path):
    mine = Accounts(tmp_path / "accounts", tmp_path / "proxy", claude=str(tmp_path / "none"))
    assert mine.state()["error"] == MISSING
    mine.do({"do": "add"})
    assert mine.state()["error"] == MISSING and not list((tmp_path / "accounts").iterdir())


def test_without_an_account_no_agent_is_started(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "execute", lambda *a: pytest.fail("started"))
    mine = Accounts(tmp_path / "accounts", tmp_path / "proxy")
    assert worker.answer({}, threading.Event(), mine) == {"ok": False, "error": NO_ACCOUNT}
    monkeypatch.setattr(worker, "execute", lambda *a: {"ok": True})
    mine._first = True
    assert worker.answer({}, threading.Event(), mine) == {"ok": True}


def test_the_conversation_says_to_sign_in_and_links_there(tmp_path):
    store = Store(str(tmp_path / "w.db"))
    store.add_message("user", "我有哪些專案？")
    none = RunResult(False, error=NO_ACCOUNT)
    assert process_one(store, FakeRun(none, none), datetime.now(TZ))
    [card] = store.open_cards()
    assert card.status == "waiting" and store.turns(card.id)[-1].text == SIGN_IN and not store.pending(card.id)
    assert "請先登入 Claude 帳號" in SIGN_IN and not process_one(store, FakeRun(), datetime.now(TZ))
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32, tmp_path))
    client.post("/login", data={"password": "pw"})
    assert '<a href="/settings#claude">登入 Claude 帳號</a>' in client.get(f"/cards/{card.id}").text
