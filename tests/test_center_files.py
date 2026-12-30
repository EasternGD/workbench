import base64
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.broker import Broker
from app.files import FileError, Files
from app.store import Store
from app.web import create_app, hash_password

AUTH = {"Authorization": f"Bearer {'t' * 32}"}


def ask(files, path, got):
    def run():
        try:
            got[path] = files.get("r", path)
        except FileError as exc:
            got[path] = exc.reason
    thread = threading.Thread(target=run)
    thread.start()
    return thread


@pytest.fixture
def files():
    return Files(wait=2, poll=0.5)


@pytest.fixture
def client(files, tmp_path):
    (tmp_path / "memory").mkdir()
    broker = Broker(tmp_path / "memory", poll=0.5)
    app = create_app(Store(str(tmp_path / "w.db")), hash_password("pw"), "s" * 32, memory=tmp_path / "memory",
                     broker=broker, worker_token="t" * 32, files=files)
    client = TestClient(app, follow_redirects=False)
    client.broker = broker
    return client


def send(client, job, data):
    body = {"data": base64.b64encode(data).decode()}
    return client.post(f"/worker/file/result/{job['id']}", headers=AUTH, json=body)


def test_two_files_at_once_while_the_agent_works(client, files, tmp_path, capfd):
    agent = threading.Thread(target=client.broker.run, args=("x",))
    agent.start()
    work = client.post("/worker/next", headers=AUTH).json()
    client.post("/worker/file/next", headers=AUTH)
    got = {}
    threads = [ask(files, p, got) for p in ("a", "b")]
    jobs = [client.post("/worker/file/next", headers=AUTH).json() for _ in range(2)]
    assert {j["repo"] for j in jobs} == {"r"}
    for job in reversed(jobs):
        send(client, job, b"SENTINEL " + job["path"].encode())
    for thread in threads:
        thread.join(5)
    assert got == {"a": b"SENTINEL a", "b": b"SENTINEL b"}
    client.post(f"/worker/result/{work['id']}", headers=AUTH, json={"ok": True, "text": "t"})
    agent.join(5)
    assert not any(b"SENTINEL" in p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    out = capfd.readouterr()
    assert "SENTINEL" not in out.out + out.err


def test_offline_is_known_at_once(files):
    start = time.monotonic()
    with pytest.raises(FileError) as error:
        files.get("r", "a")
    assert error.value.reason == "offline" and time.monotonic() - start < 0.5


def test_reasons_pass_through_and_unknown_ones_do_not(client, files):
    for sent, reason in (({"error": "hidden"}, "hidden"), ({"error": "<b>"}, "failed"), ({"data": "%"}, "failed"),
                         ({}, "failed"), ({"data": 3}, "failed")):
        client.post("/worker/file/next", headers=AUTH)
        got = {}
        thread = ask(files, "a", got)
        job = client.post("/worker/file/next", headers=AUTH).json()
        client.post(f"/worker/file/result/{job['id']}", headers=AUTH, json=sent)
        thread.join(5)
        assert got == {"a": reason}


def test_a_late_answer_is_dropped(client):
    files = Files(wait=0.2, poll=0.2)
    files.take()
    got = {}
    thread = ask(files, "a", got)
    job = files.take()
    thread.join(5)
    assert got == {"a": "busy"}
    files.finish(job["id"], {"data": "eA=="})
    assert not files._results and files.take() is None


def test_needs_the_worker_token(client):
    for path in ("next", "result/1"):
        assert client.post(f"/worker/file/{path}", json={}).status_code == 401
    assert client.post("/worker/file/next", headers=AUTH).status_code == 204
