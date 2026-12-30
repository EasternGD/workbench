"""A card the agent says it opens is really there, with a link under the reply; otherwise the reason is said."""
from datetime import datetime

import pytest

from app.lookups import improve
from app.store import TZ, Store
from app.worker import DAILY_AGENT_LIMIT, RULES, process_one
from tests.fakes import BROKEN, RATE_LIMITED, FakeRun, actions, into, new_card


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


def now():
    return datetime.now(TZ)


def said(store, card):
    return "\n".join(t.text for t in store.turns(card) if t.role == "agent")


def linked(store, card):
    return [(how, c.id) for _, how, c in store.links(card)]


def talk(store, *replies, source="user"):
    card = store.create_card("原本的事", "user")
    store.add_message(source, "處理一下", card_id=card)
    run = FakeRun(*replies)
    process_one(store, run, now())
    return card, run


@pytest.mark.parametrize("sorted_to", ["same", "new", BROKEN, RATE_LIMITED])
def test_a_card_is_opened_and_linked_whatever_the_sorting_says(store, sorted_to):
    reply = {"same": into(1), "new": new_card("另一件")}.get(sorted_to, sorted_to) if isinstance(sorted_to, str) else sorted_to
    card, _ = talk(store, actions("好。", open=["整理另一件事"]), reply)
    [child] = store.children(card)
    assert linked(store, card) == [("opened", child.id)] and store.pending(child.id) == ["整理另一件事"]
    process_one(store, FakeRun("做好了。"), now())
    assert said(store, child.id) == "整理另一件事\n做好了。"


def test_the_same_thing_as_another_card_goes_there(store):
    card = store.create_card("原本的事", "user")
    other = store.create_card("別件", "user")
    store.add_message("user", "處理一下", card_id=card)
    process_one(store, FakeRun(actions("好。", open=["別件的補充"]), into(other)), now())
    assert linked(store, card) == [("joined", other)] and store.pending(other) == ["別件的補充"]
    assert not store.children(card)


def test_over_the_daily_limit_says_why(store):
    wanted = [f"子任務{i}" for i in range(DAILY_AGENT_LIMIT + 1)]
    card, _ = talk(store, actions("派工", open=wanted), *[new_card()] * DAILY_AGENT_LIMIT)
    assert len(store.children(card)) == DAILY_AGENT_LIMIT
    assert "沒有另開卡（子任務10）" in said(store, card) and "上限" in said(store, card)


def test_work_the_agent_opened_says_why_it_opens_no_more(store):
    card, _ = talk(store, actions("好。", open=["孫任務"]), source="agent")
    assert "沒有另開卡（孫任務）" in said(store, card) and not store.children(card)


def test_saying_so_without_asking_for_it_is_asked_about(store):
    card, run = talk(store, "好，我另外開一張卡處理。", actions("", open=["整理另一件事"]), new_card())
    assert len(store.children(card)) == 1 and linked(store, card)[0][0] == "opened"


@pytest.mark.parametrize("answer,told", [
    (actions("", cannot="只能讀，改不了"), "沒有另開卡：只能讀，改不了"), ("不知道", "沒有另開卡"), (BROKEN, "沒有另開卡"),
])
def test_a_card_that_is_not_opened_is_said_so(store, answer, told):
    card, _ = talk(store, "這項會另外開一張卡去改。", answer)
    assert told in said(store, card) and not store.children(card)


def test_only_mentioning_a_card_adds_nothing(store):
    card, run = talk(store, "之前另外開了一張卡做過了。", actions(""))
    assert said(store, card) == "之前另外開了一張卡做過了。" and len(run.calls) == 2
    card, run = talk(store, "這件事不另外開卡。")
    assert len(run.calls) == 1


def test_an_improvement_of_its_own_card_is_linked(store):
    card, _ = talk(store, actions("好。", lookups=[{"want": "顯示花費時間", "scope": "framework", "here": False}]))
    [child] = store.children(card)
    assert linked(store, card) == [("opened", child.id)]


def test_one_already_under_way_is_linked_instead(store):
    first = store.create_card("舊的", "user")
    improve(store, first, "顯示花費時間", "", "framework")
    [child] = store.children(first)
    card, _ = talk(store, actions("好。", lookups=[{"want": "顯示花費時間", "scope": "framework", "here": False}]))
    assert linked(store, card) == [("joined", child.id)]


def test_the_card_of_a_command_is_linked(store):
    card = store.create_card("原本的事", "user", "improve")
    store.add_message("user", "/do 3 改顏色", card_id=card)
    process_one(store, FakeRun(actions("好。", use="do")), now())
    store.add_message("user", "/do 3 改字", card_id=card)
    process_one(store, FakeRun(actions("好。", use="do")), now())
    [child] = store.children(card)
    assert linked(store, card) == [("opened", child.id)]
    assert store.links(card)[0][0] == store.turns(card)[-1].id


def test_the_agent_is_told_not_to_promise_what_it_cannot_do():
    assert "Claude Code" in RULES and "做不到" in RULES


def test_a_change_to_a_repo_and_a_card_to_open_both_happen(store):
    card, _ = talk(store, actions("好。", open=["整理另一件事"], edit={"repo": "sample", "task": "改問候語"}), new_card())
    assert len(store.children(card)) == 1 and linked(store, card)[0][0] == "opened"
    assert [r.scope for r in store.requests(card)] == ["edit"]
