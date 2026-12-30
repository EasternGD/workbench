from datetime import datetime

import pytest

from app.classify import MODEL, RateLimited, classify
from app.store import TZ, Card, Store
from app.worker import process_one
from tests.fakes import BROKEN, RATE_LIMITED, FakeRun, into, new_card

CARDS = [Card(3, "對帳", "waiting", "", None, "user", "")]


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


def test_joins_an_open_card():
    run = FakeRun(into(3))
    assert classify("又失敗了", CARDS, run).card_id == 3
    assert MODEL == "claude-sonnet-5-6" and run.calls[0][2] == MODEL
    assert "對帳" in run.calls[0][0]


@pytest.mark.parametrize("reply", [into(99), "not json", "", '{"card_id": "3"}', '[1]', BROKEN])
def test_anything_unclear_opens_a_new_card(reply):
    decision = classify("今天訂單\n第二行", CARDS, FakeRun(reply))
    assert decision.card_id is None and decision.title == "今天訂單"


def test_rate_limit_is_not_a_decision():
    with pytest.raises(RateLimited):
        classify("x", CARDS, FakeRun(RATE_LIMITED))


def test_the_instructions_are_the_rule_and_the_examples_about_pills():
    run = FakeRun(into(3))
    classify("x", CARDS, run)
    prompt = run.calls[0][0]
    for words in ("同一個主題的訊息，一律進同一個對話", "在講哪一件事", "不確定就開新卡", "明天 12:00 提醒我吃藥",
                  "明天中午吃的藥要配水喝", "明天下午吃的藥要咬碎吃", "下午吃藥"):
        assert words in prompt
    assert "結案" not in prompt


# The three examples of the design. The model's answers are made up here: this is what follows from each.
PILL, WATER, CHEW = "明天 12:00 提醒我吃藥", "明天中午吃的藥要配水喝", "明天下午吃的藥要咬碎吃"


def send(store, text, reply):
    store.add_message("user", text)
    run = FakeRun(reply, "好")
    process_one(store, run, datetime.now(TZ))
    return run.calls[0][0]


@pytest.mark.parametrize("closed", [False, True])
def test_the_pill_examples(store, closed):
    send(store, PILL, new_card("12:00 吃藥"))
    [noon] = store.open_cards()
    if closed:
        store.set_status(noon.id, "closed", "user")
    assert f"- {noon.id}: 12:00 吃藥" in send(store, WATER, into(noon.id))
    assert [c.id for c in store.open_cards()] == [noon.id]  # open again
    assert [t.text for t in store.turns(noon.id)] == [PILL, "好", WATER, "好"]
    send(store, CHEW, new_card("下午吃藥"))
    assert sorted(c.title for c in store.open_cards()) == ["12:00 吃藥", "下午吃藥"]


def test_no_topic_is_left_out_for_its_age_or_their_number(store):
    old = store.create_card("很久以前的事", "user")
    store.set_status(old, "closed", "user")
    with store._db() as db:
        db.execute("UPDATE cards SET updated_at='2020-01-01T00:00:00.000000+00:00' WHERE id=?", (old,))
    for n in range(60):
        store.create_card(f"事 {n}", "user")
    assert f"- {old}: 很久以前的事" in send(store, "那件事", into(old))
    assert store.get_card(old).status != "closed" and len(store.open_cards(limit=-1)) == 61


def test_a_merged_topic_leads_to_the_card_it_went_into(store):
    src, dst = store.create_card("舊說法", "user"), store.create_card("合併後", "user")
    store.merge(src, dst)
    store.set_status(dst, "closed", "user")
    assert f"- {src}: 舊說法" in send(store, "補充", into(src))
    assert store.turns(dst)[0].text == "補充" and store.turns(src) == []
    assert store.get_card(src).status == "closed" and store.get_card(dst).status != "closed"


def test_closing_leaves_the_schedule(store):
    card = store.create_card("12:00 吃藥", "user")
    store.add_schedule("remind", "吃藥", cron="0 12 * * *", card_id=card)
    store.set_status(card, "closed", "user")
    send(store, WATER, into(card))
    assert [s.card_id for s in store.schedules()] == [card]
