from datetime import datetime, timedelta

import pytest

from app.schedule import tick
from app.store import TZ, Store
from app.worker import process_one
from tests.fakes import BROKEN, RATE_LIMITED, FakeRun, actions, new_card


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


T0 = datetime(2026, 12, 28, 8, 0, tzinfo=TZ)


def later(**kw):
    return T0 + timedelta(**kw)


def claim(store):
    return store.claim_message(datetime.now(TZ))


def test_remind_without_card_opens_one_and_stays_on_it(store):
    store.add_schedule("remind", "看待辦清單", cron="0 9 * * *", now=T0)
    assert tick(store, FakeRun(), later(minutes=59)) == 0
    assert tick(store, FakeRun(), later(hours=1)) == 1
    process_one(store, FakeRun(new_card("早會"), "ok"), datetime.now(TZ))
    [card] = store.open_cards()
    [schedule] = store.schedules()
    assert schedule.card_id == card.id
    store.set_status(card.id, "closed", actor="user")
    tick(store, FakeRun(), later(days=1, hours=1))
    process_one(store, FakeRun("again"), datetime.now(TZ))  # no classification
    assert [c.id for c in store.open_cards()] == [card.id]


def test_one_off_fires_once(store):
    store.add_schedule("remind", "x", at=later(hours=1), now=T0)
    assert tick(store, FakeRun(), later(hours=2)) == 1
    assert tick(store, FakeRun(), later(days=3)) == 0
    assert store.schedules() == []


def test_missed_runs_fire_once(store):
    store.add_schedule("remind", "x", cron="0 9 * * *", now=T0)
    assert tick(store, FakeRun(), later(days=5, hours=2)) == 1
    assert store.schedules()[0].next_run.startswith("2027-01-03T09:00")


def test_same_moment_twice(store):
    store.add_schedule("remind", "x", cron="0 9 * * *", now=T0)
    assert tick(store, FakeRun(), later(hours=1)) == 1
    assert tick(store, FakeRun(), later(hours=1)) == 0


def test_track_without_news_stays_quiet(store):
    card = store.create_card("t", "user")
    before = store.get_card(card).updated_at
    sid = store.add_schedule("track", "有新財報嗎", cron="0 9 * * *", card_id=card, now=T0)
    run = FakeRun(actions("還沒有", news=False))
    assert tick(store, run, later(hours=1)) == 1
    assert claim(store) is None and store.get_card(card).updated_at == before
    assert store.checks(sid) == ["還沒有"]
    tick(store, FakeRun(actions("仍無", news=False)), later(days=1, hours=1))
    assert store.checks(sid) == ["仍無", "還沒有"]


def test_track_sends_previous_check_for_comparison(store):
    store.add_schedule("track", "x", cron="0 9 * * *", now=T0)
    tick(store, FakeRun(actions("版本 1.0", news=False)), later(hours=1))
    run = FakeRun(actions("版本 1.0", news=False))
    tick(store, run, later(days=1, hours=1))
    assert "版本 1.0" in run.calls[0][0]


@pytest.mark.parametrize("reply", [actions("出了 2.0", news=True), "看不懂的回覆", actions("x", news="maybe")])
def test_track_news_or_unclear_surfaces(store, reply):
    store.add_schedule("track", "有新版嗎", cron="0 9 * * *", now=T0)
    tick(store, FakeRun(reply), later(hours=1))
    assert "有新版嗎" in claim(store).text


@pytest.mark.parametrize("failure", [BROKEN, RATE_LIMITED])
def test_track_failure_retries_later(store, failure):
    store.add_schedule("track", "x", at=later(hours=1), now=T0)
    tick(store, FakeRun(failure), later(hours=1))
    assert claim(store) is None and len(store.schedules()) == 1
    assert tick(store, FakeRun(actions("有了", news=True)), later(hours=1, minutes=11)) == 1
    assert claim(store) is not None and store.schedules() == []


@pytest.mark.parametrize("kwargs", [
    {}, {"cron": "bad"}, {"cron": "0 9 * * *", "at": T0}, {"cron": "* * * * *", "mode": "other"},
])
def test_invalid_schedules_rejected(store, kwargs):
    with pytest.raises(ValueError):
        store.add_schedule(kwargs.pop("mode", "remind"), "x", now=T0, **kwargs)


def test_disable_and_merge(store):
    a, b = store.create_card("a", "user"), store.create_card("b", "user")
    sid = store.add_schedule("remind", "x", cron="0 9 * * *", card_id=a, now=T0)
    store.merge(a, b)
    assert store.schedules()[0].card_id == b
    store.disable_schedule(sid)
    assert tick(store, FakeRun(), later(days=2)) == 0
