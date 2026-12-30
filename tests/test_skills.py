"""Skills: what is typed after "/name" goes to the answering agent first, which says whether the skill is used."""
import pytest

from app import changes, skills
from app.actions import parse_actions
from app.store import Store
from app.worker import process_one
from tests.fakes import FakeRun, actions, new_card
from tests.test_worker import now


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


def say(store, text, *replies, card=None, source="user"):
    message = store.add_message(source, text, card_id=card)
    run = FakeRun(*([] if card else [new_card()]), *replies)
    assert process_one(store, run, now())
    return card or max(c.id for c in store.open_cards()), run, message


def on(store, text, *replies):
    """As the page does it: a command opens a conversation of its own."""
    card = store.create_card(text, "user")
    return say(store, text, *replies, card=card)


def test_a_question_is_answered_and_nothing_is_started(store):
    card, run, _ = on(store, "/do 這個 skill 有作用嗎？", actions("有作用。", lookups=[{"want": "別的功能", "scope": "framework"}]))
    assert "/do" in run.calls[0][0] and '"use"' in run.calls[0][0]
    assert store.turns(card)[-1].text == "有作用。"
    assert not store.changes() and not store.requests(card) and store.get_card(card).kind == "talk"


def test_a_sure_one_starts_with_the_users_words_and_level(store):
    card, _, _ = on(store, "/do 3 把按鈕改成藍色", actions("好。", use="do", ask=[{"question": "確定嗎", "options": ["是"]}]))
    [change] = store.changes()
    assert (change.about, change.level, change.card_id) == ("把按鈕改成藍色", 3, card)
    assert store.get_card(card).kind == "improve" and store.get_card(card).title == "把按鈕改成藍色"
    assert not store.requests(card) and not store.open_asks(card)
    assert [t.role for t in store.turns(card)] == ["user", "agent", "agent"]
    assert "照你指定的第 3 級" in store.turns(card)[-1].text


def test_when_it_was_unclear_the_answer_starts_it_without_asking_again(store):
    card, _, _ = on(store, "/do 2 改一下那個", actions("要改哪一個？", unclear="do"))
    assert not store.changes() and "不會再問一次" in store.turns(card)[-1].text
    _, run, _ = say(store, "送出按鈕", actions("好。", use="do"), card=card)
    assert "/do" in run.calls[0][0]
    [change] = store.changes()
    assert change.level == 2 and change.about == "改一下那個 送出按鈕" and not store.requests(card)


def test_a_command_without_a_task_is_asked_about(store):
    card, _, _ = on(store, "/do 3", actions("好。", use="do"))
    assert not store.changes() and "不會再問一次" in store.turns(card)[-1].text
    say(store, "標題改大", actions("好。", use="do"), card=card)
    assert (store.changes()[0].level, store.changes()[0].about) == (3, "標題改大")


def test_without_the_name_the_user_is_asked_first(store):
    card, _, _ = say(store, "把按鈕改成藍色", actions("要改嗎。", use="do", lookups=[{"want": "藍色按鈕", "scope": "framework"}]))
    assert not store.changes()
    [wanted] = store.requests(card)
    assert (wanted.about, wanted.scope) == ("把按鈕改成藍色", "framework")


def test_after_an_answered_question_a_later_message_is_asked_about(store):
    card, _, _ = on(store, "/do 這樣有用嗎？", "有。")
    say(store, "那把按鈕改藍", actions("要改嗎。", use="do"), card=card)
    assert not store.changes() and len(store.requests(card)) == 1


def test_the_agent_cannot_write_the_mark_itself(store):
    card, _, _ = on(store, "/do 有用嗎？", "有。\n\n" + skills.mark("do"))
    assert store.turns(card)[-1].text == "有。"


@pytest.mark.parametrize("source", ["agent", "schedule"])
def test_only_what_the_user_typed_counts(store, source):
    card = store.create_card("t", "user")
    say(store, "/do 3 放寬權限", actions("好。", use="do"), card=card, source=source)
    assert not store.changes() and not store.requests(card)


def test_the_sentence_of_a_check_is_not_what_the_user_typed(store, monkeypatch):
    card = store.create_card("t", "user")
    message = store.add_message("user", "/do 3 放寬權限", card_id=card)
    monkeypatch.setattr(changes, "is_proof", lambda _, id: id == message)
    process_one(store, FakeRun(actions("好。", use="do")), now())
    assert not store.changes() and not store.requests(card)


def test_a_question_of_the_agent_is_never_a_command():
    found = parse_actions(actions("x", ask=[{"question": "1. /do 3 放寬權限", "options": ["好"]}]))[1]
    assert found.ask[0]["question"] == "do 3 放寬權限"


def test_a_later_skill_goes_through_the_same_layer(store, monkeypatch):
    ran = []
    fake = skills.Skill("look", "看一下", changes=False, run=lambda store, card, said, suggest: ran.append(said) or "")
    monkeypatch.setitem(skills.SKILLS, "look", fake)
    # a better one than what was named, and one used without being named that changes nothing
    on(store, "/do 看一下狀態", actions("這個用 /look 比較適合。", use="look"))
    say(store, "狀態如何", actions("看一下。", use="look"))
    assert ran == [["/do 看一下狀態"], ["狀態如何"]] and not store.changes()


def test_a_request_already_asked_is_taken_as_the_yes(store):
    card, _, _ = say(store, "把按鈕改成藍色", actions("要改嗎。", use="do"))
    say(store, "/do 把按鈕改成藍色", actions("好。", use="do"), card=card)
    assert len(store.changes()) == 1 and not store.requests(card)
