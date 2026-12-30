"""One test per finding of the final review."""
import json
from datetime import datetime, timedelta

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.actions import parse_actions
from app import main as app_main
from app.main import remind, work
from app.runclient import RunResult
from app.schedule import tick
from app.store import TZ, Store
from app.web import create_app, hash_password
from app.worker import process_one
from sqlproxy.server import run_query
from tests.fakes import BROKEN, RATE_LIMITED, FakeRun, actions, into, new_card
from tests.test_authproxy import exercise

T0 = datetime(2026, 12, 28, 8, 0, tzinfo=TZ)


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


def now(minutes=0):
    return datetime.now(TZ) + timedelta(minutes=minutes)


def texts(store, card):
    return [t.text for t in store.turns(card)]


# C2 and I2: a failing check cannot spin, and does not stay silent
def test_exception_in_one_schedule_neither_spins_nor_blocks(store, tmp_path):
    store.add_schedule("track", "x", cron="0 9 * * *", now=T0)
    calls = []

    def explode(*a, **kw):
        calls.append(1)
        raise RuntimeError("boom")

    store.add_message("user", "hi")
    at = T0 + timedelta(hours=1)
    for _ in range(4):
        work(store, explode, at)
    assert len(calls) <= 2  # one check, and one attempt at the user's message
    assert store.schedules()[0].next_run > at.isoformat()


def test_backup_failure_does_not_stop_the_queue(store, tmp_path):
    (tmp_path / "backup").write_text("a file, not a directory")
    store.add_message("user", "hi")
    remind(store, now(), tmp_path / "backup")
    assert work(store, FakeRun(new_card(), "ok"), now())


def test_deeply_nested_actions_are_just_bad_actions():
    reply = "x\n```actions\n" + "[" * 100000 + "\n```"
    assert parse_actions(reply)[1].open == []


def test_tracking_that_keeps_failing_says_so(store):
    store.add_schedule("track", "版本", cron="0 9 * * *", now=T0)
    at = T0 + timedelta(hours=1)
    for i in range(3):
        tick(store, FakeRun(BROKEN), at + timedelta(minutes=11 * i))
    message = store.claim_message(now())
    assert "追蹤檢查連續失敗" in message.text and "版本" in message.text
    assert store.schedules()[0].next_run.startswith("2026-12-29T09:00")


def test_rate_limited_tracking_is_not_a_failure(store):
    store.add_schedule("track", "x", at=T0, now=T0)
    for i in range(5):
        tick(store, FakeRun(RATE_LIMITED), T0 + timedelta(minutes=11 * i))
    assert store.claim_message(now()) is None and len(store.schedules()) == 1


# I1: no message is left in limbo
def test_lone_surrogate_from_the_agent_is_survivable(store):
    store.add_message("user", "x")
    reply = 'ok\n```actions\n{"open": ["\\ud800"], "memory": ["\\udfff"]}\n```'
    assert process_one(store, FakeRun(new_card(), reply), now())
    assert store.open_cards()[0].status == "waiting"


@pytest.mark.parametrize("fail_at", ["classify", "plan"])
def test_unexpected_error_ends_as_a_failed_card(store, fail_at):
    store.add_message("user", "x")

    def run(prompt, session_id=None, model=None):
        if model and fail_at == "plan":
            return RunResult(True, new_card())
        raise RuntimeError("boom")

    for minutes in (0, 5, 10):
        assert process_one(store, run, now(minutes))
    assert not process_one(store, FakeRun(), now(60))
    cards = store.open_cards()
    assert [c.status for c in cards] == ["failed"] and texts(store, cards[0].id) == ["x"]


# I5: the user's actions win over the background thread
def test_closing_cancels_the_pending_retry(store):
    store.add_message("user", "x")
    process_one(store, FakeRun(new_card(), RATE_LIMITED), now())
    card = store.open_cards()[0].id
    store.set_status(card, "closed", actor="user")
    run = FakeRun()
    process_one(store, run, now(30))
    assert run.calls == [] and store.get_card(card).status == "closed"
    assert store.claim_message(now(60)) is None


@pytest.mark.parametrize("change", ["merge_into", "split"])
def test_session_is_not_restored_after_merge_or_split(store, change):
    card, other = store.create_card("a", "user"), store.create_card("b", "user")
    turn = store.add_turn(card, "user", "old")
    store.add_message("user", "go", card_id=card)

    def run(prompt, session_id=None, model=None):
        if change == "merge_into":
            store.merge(other, card)
        else:
            store.split(card, [turn], "new")
        return RunResult(True, "ok", "stale")

    process_one(store, run, now())
    assert store.get_card(card).session_id is None


def test_merge_during_classification_follows_the_merge(store):
    a, b = store.create_card("a", "user"), store.create_card("b", "user")
    store.add_message("user", "x")

    def run(prompt, session_id=None, model=None):
        if model:
            store.merge(a, b)
            return RunResult(True, into(a))
        return RunResult(True, "ok", "s")

    process_one(store, run, now())
    assert store.get_card(a).status == "closed" and "x" in texts(store, b)


def test_history_excludes_this_message_by_identity(store):
    card, src = store.create_card("a", "user"), store.create_card("b", "user")
    store.add_message("user", "MARK-ASK", card_id=card)
    process_one(store, FakeRun(RATE_LIMITED), now())
    store.add_turn(src, "agent", "MARK-MERGED")
    store.merge(src, card)
    run = FakeRun("ok")
    process_one(store, run, now(11))
    prompt = run.calls[0][0]
    assert "MARK-MERGED" in prompt and prompt.count("MARK-ASK") == 1


# I6: the user does not wait behind machine work
def test_user_messages_go_first_and_one_check_per_tick(store):
    store.add_message("agent", "a")
    store.add_message("schedule", "s")
    store.add_message("user", "u")
    assert [store.claim_message(now()).source for _ in range(3)] == ["user", "schedule", "agent"]
    for name in ("1", "2"):
        store.add_schedule("track", name, at=T0, now=T0)
    run = FakeRun(actions("-", news=False), actions("-", news=False))
    assert tick(store, run, T0) == 1 and len(run.calls) == 1


# I7: the proxy forwards only what the CLI needs
@pytest.mark.parametrize("method,path", [
    ("GET", "/v1/messages"), ("GET", "/v1/%2e%2e/api/oauth/profile"),
    ("POST", "/v1/%2e%2e/api/oauth/profile"), ("POST", "/v1/files"), ("HEAD", "/api/hello"),
])
def test_proxy_allows_only_messages(method, path):
    (status, _, _), seen = exercise(path, method=method)
    assert status in (404, 405) and seen == []


def test_proxy_keeps_the_query_string():
    (status, _, _), seen = exercise("/v1/messages?beta=true")
    assert status == 200 and len(seen) == 1


# I3: no error text ever carries the password
@pytest.mark.parametrize("url", [
    "postgresql://u:SEC%RET@127.0.0.1:1/x", "postgresql://u:SEC@RET@127.0.0.1:1/x",
    "postgresql://u:SECRET@127.0.0.1:1/x",
])
def test_connection_errors_are_generic(url):
    out = json.dumps(run_query(url, "SELECT 1"), ensure_ascii=False)
    assert "error" in out and "SEC" not in out and "RET" not in out


# regraded minors
def test_empty_session_secret_is_refused():
    with pytest.raises(SystemExit):
        app_main.check_secret("")
    app_main.check_secret("a" * 32)


def test_only_five_field_cron(store):
    with pytest.raises(ValueError):
        store.add_schedule("track", "x", cron="* * * * * *")


def test_cards_record_their_agent_tier(store):
    assert store.get_card(store.create_card("t", "user")).tier == "general"
