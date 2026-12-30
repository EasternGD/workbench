from datetime import datetime, timedelta

import pytest

from app.runclient import RunResult
from app.store import TZ, Store
from app.worker import DAILY_AGENT_LIMIT, process_one
from tests.fakes import BROKEN, RATE_LIMITED, FakeRun, actions, into, new_card


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


def now(minutes=0):
    return datetime.now(TZ) + timedelta(minutes=minutes)


def texts(store, card):
    return [(t.role, t.text) for t in store.turns(card)]


def test_new_message_becomes_planned_card(store):
    store.add_message("user", "查今天訂單")
    run = FakeRun(new_card("今天訂單"), "初步規劃")
    assert process_one(store, run, now())
    [card] = store.open_cards()
    assert (card.title, card.status, card.session_id) == ("今天訂單", "waiting", "sess-1")
    assert texts(store, card.id) == [("user", "查今天訂單"), ("agent", "初步規劃")]
    assert not process_one(store, FakeRun(), now())


def test_same_card_resumes(store):
    store.add_message("user", "MARK-FIRST")
    process_one(store, FakeRun(new_card(), "a"), now())
    [card] = store.open_cards()
    store.add_message("user", "MARK-SECOND", card_id=card.id)
    run = FakeRun("b")
    process_one(store, run, now())
    [(prompt, session, _)] = run.calls  # a reply to a card is not classified
    assert session == "sess-1" and "MARK-SECOND" in prompt and "MARK-FIRST" not in prompt


def test_history_is_sent_when_there_is_no_session(store):
    card = store.create_card("t", "user")
    store.add_turn(card, "agent", "先前結論")
    store.add_message("user", "接著做", card_id=card)
    run = FakeRun("ok")
    process_one(store, run, now())
    assert "先前結論" in run.calls[0][0] and run.calls[0][1] is None


def test_lost_session_starts_over_with_history(store):
    card = store.create_card("t", "user")
    store.add_turn(card, "agent", "先前結論")
    store.set_session(card, "gone")
    store.add_message("user", "再來", card_id=card)
    run = FakeRun(RunResult(False, error="No conversation found with session ID: gone"), "ok")
    process_one(store, run, now())
    assert run.calls[1][1] is None and "先前結論" in run.calls[1][0]
    assert store.get_card(card).status == "waiting"


def test_suggest_close_does_not_close(store):
    store.add_message("user", "x")
    process_one(store, FakeRun(new_card(), actions("做完了", suggest_close="測試通過")), now())
    [card] = store.open_cards()
    assert (card.status, card.reason) == ("suggest_close", "測試通過")
    assert texts(store, card.id)[-1] == ("agent", "做完了")


def test_bad_actions_keep_the_reply(store):
    store.add_message("user", "x")
    reply = "回覆\n```actions\n{broken\n```"
    process_one(store, FakeRun(new_card(), reply), now())
    [card] = store.open_cards()
    assert card.status == "waiting" and texts(store, card.id)[-1] == ("agent", reply)


def test_agent_open_is_capped_per_day(store):
    store.add_message("user", "x")
    wanted = [f"子任務{i}" for i in range(DAILY_AGENT_LIMIT + 1)]
    process_one(store, FakeRun(new_card(), actions("派工", open=wanted)), now())
    assert store.agent_messages_on(now().date()) == DAILY_AGENT_LIMIT == 10


def test_agent_opened_work_cannot_open_more(store):
    store.add_message("agent", "子任務")
    process_one(store, FakeRun(new_card(), actions("x", open=["孫任務"])), now())
    assert store.agent_messages_on(now().date()) == 1
    assert store.open_cards()[0].created_by == "agent"


@pytest.mark.parametrize("replies", [
    [RATE_LIMITED],                 # while classifying
    [new_card(), RATE_LIMITED],     # while planning
])
def test_rate_limited_requeues_without_a_second_card(store, replies):
    store.add_message("user", "x")
    process_one(store, FakeRun(*replies), now())
    assert not process_one(store, FakeRun(), now(9))  # not before ten minutes
    rest = [new_card(), "ok"] if len(replies) == 1 else ["ok"]
    assert process_one(store, FakeRun(*rest), now(11))
    [card] = store.open_cards()
    assert texts(store, card.id) == [("user", "x"), ("agent", "ok")]


def test_failure_after_two_retries(store):
    store.add_message("user", "x")
    process_one(store, FakeRun(new_card(), BROKEN), now())
    process_one(store, FakeRun(BROKEN), now(5))
    assert store.open_cards()[0].status != "failed"
    process_one(store, FakeRun(BROKEN), now(10))
    [card] = store.open_cards()
    assert card.status == "failed" and "boom" in card.reason
    assert texts(store, card.id) == [("user", "x")]
    assert not process_one(store, FakeRun(), now(60))


def test_message_on_a_closed_card_reopens_it(store):
    card = store.create_card("t", "user")
    store.set_status(card, "closed", actor="user")
    store.add_message("schedule", "提醒", card_id=card)
    process_one(store, FakeRun("ok"), now())
    assert store.get_card(card).status == "waiting"


def test_card_closed_while_planning_stays_closed(store):
    store.add_message("user", "x")

    def run(prompt, session_id=None, model=None):
        if model:
            return RunResult(True, new_card())
        store.set_status(store.open_cards()[0].id, "closed", actor="user")
        return RunResult(True, "ok", "s")

    process_one(store, run, now())
    assert store.open_cards() == []


def test_reply_follows_a_card_merged_while_planning(store):
    other = store.create_card("目標", "user")
    store.add_message("user", "x")

    def run(prompt, session_id=None, model=None):
        if model:
            return RunResult(True, new_card())
        src = next(c.id for c in store.open_cards() if c.id != other)
        store.merge(src, other)
        return RunResult(True, "ok", "s")

    process_one(store, run, now())
    assert texts(store, other)[-1] == ("agent", "ok")
    assert store.get_card(other).session_id is None


def test_memory_is_only_proposed(store):
    store.add_message("user", "x")
    process_one(store, FakeRun(new_card(), actions("ok", memory=["訂單看 orders"])), now())
    assert [p.text for p in store.proposals()] == ["訂單看 orders"]
