"""Whose turn it is: three states, whatever happens behind them. And what only some cards are marked with."""
from datetime import datetime, timedelta

import pytest

from app.schedule import tick
from app.store import TZ, Store
from app.worker import process_one
from tests.fakes import BROKEN, RATE_LIMITED, FakeRun, actions, new_card

YOU, BENCH, CLOSED = "待處理", "處理中", "已關閉"
GROUP = {"今天關閉": CLOSED}


def now(minutes=0):
    return datetime.now(TZ) + timedelta(minutes=minutes)


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


def a_card(store, status="waiting"):
    card = store.create_card("t", "user")
    store.add_turn(card, "agent", "好了")
    store.set_status(card, status, "user")
    return card


def state(store, card):
    [found] = [(GROUP.get(name, name), c.mark) for name, cards in store.grouped_cards() for c in cards if c.id == card]
    assert store.get_card(card).state == found[0] and store.get_card(card).mark == found[1]
    return found


def remind(store, card):
    store.add_schedule("remind", "看待辦清單", at=now(-1), card_id=card, now=now(-5))
    tick(store, None, now())  # the computer is away


def test_from_asking_to_closing(store):
    card = store.create_card("t", "user")
    store.add_message("user", "x", card_id=card)
    assert state(store, card) == (BENCH, "")
    seen = []

    def run(prompt, **kw):
        seen.append(state(store, card))
        return FakeRun("答")(prompt)

    process_one(store, run, now())
    assert seen == [(BENCH, "")] and state(store, card) == (YOU, "")
    store.add_message("user", "再查", card_id=card)
    assert state(store, card) == (BENCH, "")  # from the moment it is sent
    process_one(store, FakeRun(actions("完成", suggest_close="都做完了")), now())
    assert state(store, card) == (YOU, "可關閉")
    store.set_status(card, "closed", "user")
    assert state(store, card) == (CLOSED, "")


def test_trouble_is_yours_only_when_it_gives_up(store):
    card = a_card(store)
    store.add_message("user", "x", card_id=card)
    process_one(store, FakeRun(RATE_LIMITED), now())
    assert state(store, card) == (BENCH, "")
    for minutes in (20, 40):
        process_one(store, FakeRun(BROKEN), now(minutes))
        assert state(store, card) == (BENCH, "")
    process_one(store, FakeRun(BROKEN), now(60))
    assert state(store, card) == (YOU, "失敗")
    store.add_message("user", "再試一次", card_id=card)
    assert state(store, card) == (BENCH, "")


@pytest.mark.parametrize("before", ["waiting", "suggest_close", "closed"])
def test_a_reminder_is_in_sight_while_the_computer_is_away(store, before):
    other, card = a_card(store, "failed"), a_card(store, before)
    remind(store, card)
    assert state(store, card) == (YOU, "")
    first = store.grouped_cards()[0][1][0]
    assert first.id == card and first.summary == "提醒：看待辦清單"  # before everything else
    assert store.closed_today() == [] and other


def test_a_reminder_that_was_seen_and_closed_does_not_come_back(store):
    card = a_card(store, "closed")
    remind(store, card)
    store.set_status(card, "closed", "user")
    assert state(store, card) == (CLOSED, "")
    assert not process_one(store, FakeRun(), now())  # nothing left for the agent
    assert store.turns(card)[-1].text == "提醒：看待辦清單"  # but it is on record


def test_a_reminder_without_a_card_waits_for_you_too(store):
    remind(store, None)
    [card] = store.open_cards()
    assert state(store, card.id) == (YOU, "") and card.kind == "remind"


def test_a_split_card_waits_for_you(store):
    card = a_card(store)
    new = store.split(card, [store.add_turn(card, "user", "另一件")], "另一件")
    assert state(store, new) == (YOU, "")


def test_a_message_to_a_merged_card_still_goes_to_the_other(store):
    src, dst = a_card(store), a_card(store)
    store.merge(src, dst)
    store.add_message("user", "x", card_id=src)
    process_one(store, FakeRun("ok"), now())
    assert store.turns(dst)[-1].text == "ok" and store.get_card(src).state == CLOSED


def test_unsorted_messages_do_not_disturb(store):
    store.add_message("user", "x")
    assert store.inbox() == ["x"]
    process_one(store, FakeRun(new_card("n"), "ok"), now())
    assert store.inbox() == []
