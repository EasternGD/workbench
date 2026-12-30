import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.broker import Broker
from app.main import remind, start, work
from app.runclient import RunResult
from app.store import TZ, Store
from app.web import create_app, hash_password
from datetime import datetime

TOKEN = "t" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def memory(tmp_path):
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "repo-map.md").write_text("訂單看 orders")
    return tmp_path / "memory"


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


def client_for(store, broker, memory):
    return TestClient(create_app(store, hash_password("pw"), "s" * 32, memory=memory,
                                 broker=broker, worker_token=TOKEN), follow_redirects=False)


def in_background(broker, *args):
    got = []
    thread = threading.Thread(target=lambda: got.append(broker.run(*args)))
    thread.start()
    return thread, got


def test_worker_takes_a_job_and_returns_the_result(store, memory):
    broker = Broker(memory, poll=0.5)
    client = client_for(store, broker, memory)
    thread, got = in_background(broker, "今天訂單", "sess", "m")
    job = client.post("/worker/next", headers=AUTH).json()
    assert job["prompt"].endswith("今天訂單") and "訂單看 orders" in job["prompt"]
    assert (job["session_id"], job["model"]) == ("sess", "m")
    body = {"ok": True, "text": "done", "session_id": "s2", "rate_limited": False, "error": ""}
    assert client.post(f"/worker/result/{job['id']}", headers=AUTH, json=body).status_code == 200
    thread.join(5)
    assert (got[0].ok, got[0].text, got[0].session_id) == (True, "done", "s2")


def test_nothing_to_do_is_204(store, memory):
    assert client_for(store, Broker(memory, poll=0.05), memory).post("/worker/next", headers=AUTH).status_code == 204


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
def test_worker_needs_its_token(store, memory, headers):
    client = client_for(store, Broker(memory, poll=0.05), memory)
    for path in ("next", "beat", "result/1"):
        assert client.post(f"/worker/{path}", headers=headers, json={}).status_code == 401


def test_worker_token_does_not_open_the_page(store, memory):
    assert client_for(store, Broker(memory), memory).get("/", headers=AUTH).status_code == 303


def test_a_worker_that_vanishes_does_not_block_or_count_as_failure(memory):
    broker = Broker(memory, poll=0.05, gone=0.3)
    thread, got = in_background(broker, "x")
    assert broker.take()
    thread.join(5)
    assert not got[0].ok and got[0].rate_limited  # tried again later, without using up an attempt
    assert broker.take() is None  # the abandoned job is not handed out again


def test_beats_keep_a_long_job_alive_and_late_results_are_ignored(memory):
    broker = Broker(memory, poll=0.05, gone=0.4)
    thread, got = in_background(broker, "x")
    job = broker.take()
    for _ in range(4):
        time.sleep(0.2)
        broker.beat()
    broker.finish("other", {"ok": True, "text": "wrong"})
    broker.finish(job["id"], {"ok": True, "text": "right"})
    thread.join(5)
    assert got[0].text == "right"


def test_online_follows_the_last_contact(memory):
    broker = Broker(memory, poll=0.01, gone=0.2)
    assert not broker.online()
    broker.take()
    assert broker.online()
    time.sleep(0.3)
    assert not broker.online()


def test_offline_reminders_still_show_and_work_waits(store, tmp_path, memory):
    at = datetime(2026, 12, 28, 9, 0, tzinfo=TZ)
    store.add_schedule("remind", "早會", at=at, now=at)
    store.add_schedule("track", "新版", at=at, now=at)
    remind(store, at, tmp_path / "backup")
    assert not work(store, None, at)
    [card] = store.grouped_cards()[0][1]
    assert store.pending(card.id) == ["提醒：早會"]
    assert [s.text for s in store.schedules()] == ["新版"]
    page = client_for(store, Broker(memory), memory)
    page.post("/login", data={"password": "pw"})
    assert "早會" in page.get("/").text and "電腦未連線" in page.get("/").text


def test_a_job_lost_on_the_way_is_handed_out_again(memory):
    broker = Broker(memory, poll=0.05)
    thread, got = in_background(broker, "x")
    lost = broker.take()
    again = broker.take()  # the worker asks only when it has nothing to do
    assert again == lost
    broker.finish(again["id"], {"ok": True, "text": "done"})
    thread.join(5)
    assert got[0].text == "done"


def test_only_the_newest_connection_gets_the_job(memory):
    broker = Broker(memory, poll=2)
    got = {}
    old = threading.Thread(target=lambda: got.update(old=broker.take()))
    old.start()
    time.sleep(0.1)
    new = threading.Thread(target=lambda: got.update(new=broker.take()))
    new.start()
    time.sleep(0.1)
    in_background(broker, "x")
    new.join(5)
    old.join(5)
    assert got["old"] is None and got["new"]["prompt"].endswith("x")
    broker.finish(got["new"]["id"], {"ok": True})


def test_a_beat_says_whether_the_job_is_still_wanted(store, memory):
    broker = Broker(memory, poll=0.05, limit=0.5)
    client = client_for(store, broker, memory)
    beat = lambda job: client.post("/worker/beat", headers=AUTH, json={"job": job}).json()["wanted"]  # noqa: E731
    thread, _ = in_background(broker, "x")
    job = broker.take()["id"]
    assert beat(job) and not beat("other")
    thread.join(5)
    assert not beat(job)


def test_a_result_that_comes_after_giving_up_answers_the_retry(memory):
    broker = Broker(memory, poll=0.05, gone=0.2)
    thread, got = in_background(broker, "x", "s")
    job = broker.take()
    thread.join(5)
    assert got[0].rate_limited
    broker.finish(job["id"], {"ok": True, "text": "late"})
    assert broker.run("x", "s").text == "late"
    assert broker.run("x", "s").error == "電腦已離線"  # used once


def test_reminders_do_not_wait_for_the_agent(store, tmp_path):
    busy, stop = threading.Event(), threading.Event()

    class Busy:
        online = staticmethod(lambda: True)

        def run(self, *args, **kwargs):
            busy.set()
            stop.wait(10)
            return RunResult(False, rate_limited=True)
    store.add_message("user", "long work")
    start(store, Busy(), tmp_path / "backup", pause=0.02, stop=stop)
    assert busy.wait(5)
    now = datetime.now(TZ)
    card = store.create_card("早會", "user")
    store.add_schedule("remind", "早會", at=now, now=now, card_id=card)
    deadline = time.monotonic() + 5
    while "提醒：早會" not in store.pending(card) and time.monotonic() < deadline:
        time.sleep(0.02)
    pending = store.pending(card)
    stop.set()
    assert "提醒：早會" in pending
