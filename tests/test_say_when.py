"""Reminders and checks are asked for in the conversation, in plain words."""
from datetime import datetime

import pytest

from app.store import TZ, Store
from app.when import every, moment
from app.worker import process_one
from tests.fakes import FakeRun, actions

NOW = datetime(2026, 12, 25, 15, 0, tzinfo=TZ)  # a Friday


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


def say(store, *replies, source="user", card=None):
    card = card or store.create_card("t", "user")
    store.add_message(source, "每個工作日早上八點提醒我看待辦清單", card_id=card)
    run = FakeRun(*replies)
    process_one(store, run, NOW)
    return card, run


def test_the_agent_knows_the_time_and_what_is_registered(store):
    id = store.add_schedule("track", "新版", cron="0 9 * * 1", now=NOW)
    _, run = say(store, "好")
    prompt = run.calls[0][0]
    assert "2026-12-25 15:00（週五）" in prompt and f"{id}：追蹤「新版」" in prompt and "每週一 09:00" in prompt


def test_registers_and_says_what_was_really_stored(store):
    card, _ = say(store, actions("好的", schedule=[{"mode": "remind", "text": "看待辦清單", "cron": "0 8 * * 1-5"}]))
    [s] = store.schedules()
    assert (s.mode, s.text, s.card_id) == ("remind", "看待辦清單", store.children(card)[0].id)
    assert s.next_run.startswith("2026-12-28T08:00")
    last = store.turns(card)[-1].text
    assert "已登記提醒：看待辦清單（每週一到週五 08:00，下次 12-28（週一） 08:00）" in last and "1-5" not in last


def test_once(store):
    card, _ = say(store, actions("好", schedule=[{"mode": "remind", "text": "開會", "at": "2026-12-26T09:30"}]))
    assert store.schedules()[0].next_run.startswith("2026-12-26T09:30")
    assert "已登記提醒：開會（明天 09:30，一次）" in store.turns(card)[-1].text


def test_cancels_and_changes(store):
    old = store.add_schedule("remind", "舊的", cron="0 9 * * *", now=NOW)
    card, _ = say(store, actions("改好了", unschedule=[old, 999],
                                 schedule=[{"mode": "remind", "text": "新的", "cron": "0 10 * * *"}]))
    assert [s.text for s in store.schedules()] == ["新的"]
    assert "已取消提醒：舊的" in store.turns(card)[-1].text


@pytest.mark.parametrize("bad", [
    {"mode": "remind", "text": "x", "at": "2026-12-25T14:00"},   # already past
    {"mode": "remind", "text": "x", "at": "明天"},
    {"mode": "remind", "text": "x", "cron": "nope"},
    {"mode": "remind", "text": "x", "cron": "* 9 * * *"},        # every minute from nine to ten
    {"mode": "remind", "text": "x", "cron": "0 0 30 2 *"},       # never
    {"mode": "remind", "text": "x"},
    {"mode": "shout", "text": "x", "cron": "0 9 * * *"},
])
def test_what_cannot_be_registered_is_said(store, bad):
    card, _ = say(store, actions("登記好了", schedule=[bad]))
    assert store.schedules() == [] and "沒有登記成功：x" in store.turns(card)[-1].text


@pytest.mark.parametrize("bad", ["x", [1], [{"mode": "remind", "text": 3, "cron": "0 9 * * *"}], {"a": 1}])
def test_malformed_requests_do_no_harm(store, bad):
    card, _ = say(store, actions("好", schedule=bad, unschedule=bad))
    assert store.schedules() == [] and store.get_card(card).status == "waiting"


@pytest.mark.parametrize("source", ["agent", "schedule"])
def test_only_what_the_user_says_can_change_them(store, source):
    old = store.add_schedule("remind", "舊的", cron="0 9 * * *", now=NOW)
    say(store, actions("好", unschedule=[old], schedule=[{"mode": "track", "text": "x", "cron": "0 9 * * *"}]), source=source)
    assert [s.text for s in store.schedules()] == ["舊的"]


@pytest.mark.parametrize("cron, words", [
    ("0 8 * * *", "每天 08:00"), ("30 13 * * 1-5", "每週一到週五 13:30"), ("0 9 * * 1,3", "每週一、週三 09:00"),
    ("0 9 * * 0", "每週日 09:00"), ("0 9 1 * *", "每月 1 日 09:00"), ("0 9,14 * * *", "每天 09:00、14:00"),
    ("0 * * * *", "每小時"), ("*/30 * * * *", "每 30 分鐘"), ("0 9 1 1 *", "定期"), ("0 9 1 * 1", "定期"),
])
def test_in_words(cron, words):
    assert every(cron) == words


def test_moment():
    assert moment("2026-12-25T16:00:00+08:00", NOW) == "今天 16:00"
    assert moment("2027-01-02T09:00:00+08:00", NOW) == "2027-01-02（週六） 09:00"
