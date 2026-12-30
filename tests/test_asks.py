"""What the user has to decide comes last, numbered and lettered by the workbench, and stays until settled."""
import re

import pytest

from app.actions import parse_actions
from tests.browser import files, page_at, site, store  # noqa: F401
from tests.fakes import BROKEN, actions
from tests.test_own_cards import client, say  # noqa: F401

ONE = [{"question": "看哪一本？", "options": ["家庭", "工作"]}]
TWO = [*ONE, {"question": "多久看一次？", "options": ["每天", "每週"]}]


def asked(store, card):  # noqa: F811
    return store.asks(card)[1]


def send(client, card, text="", **more):  # noqa: F811
    seen = re.search(r'name="seen" value="(\w+)"', client.get(f"/cards/{card}").text)
    return client.post(f"/cards/{card}/reply", data={"text": text, "seen": seen[1] if seen else "", **more}).status_code


def test_picks_and_words_go_as_one_message(store, client):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("可以。", ask=TWO + ["x", {"question": "沒有選項"}]))
    assert asked(store, card) == TWO
    page = client.get(f"/cards/{card}").text
    assert page.index("可以。") < page.index("待決策事項") < page.index("1. 看哪一本？")
    assert page.count("建議</small>") == 2 and page.count("其它，請在對話中說明") == 2 and "送出決定" not in page
    assert send(client, card) == 400 and send(client, card, pick0="9") == 400
    assert send(client, card, pick0="0", seen="other") == 409 and store.pending(card) == []
    assert send(client, card, "另外查一下天氣", pick0="1", pick1="other") == 303
    assert store.pending(card) == ["看哪一本？\n→ 工作\n\n多久看一次？\n→ 其它（見下面的說明）\n\n另外查一下天氣"]
    assert asked(store, card) == []  # put away while the agent is at it


@pytest.mark.parametrize("typed, sent", [
    ("1b", "看哪一本？\n→ 工作"),
    ("1c. 兩本都要", "看哪一本？\n→ 兩本都要"),
    ("2C、有新的才看\n晚上看\n1a", "多久看一次？\n→ 有新的才看\n晚上看\n\n看哪一本？\n→ 家庭"),
    ("1a 2b", "看哪一本？\n→ 家庭\n\n多久看一次？\n→ 每週"),
    ("1a，但下週再開始\n2c.", "看哪一本？\n→ 家庭\n但下週再開始\n\n多久看一次？\n→ 其它（還沒說明）"),
])
def test_a_number_and_a_letter_typed_in_the_conversation_answer_that_question(store, client, typed, sent):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("可以。", ask=TWO))
    assert send(client, card, typed) == 303 and store.pending(card) == [sent]


@pytest.mark.parametrize("typed", ["不用了", "3a 之後再說", "1d", "1abc 是型號", "先做 1a", "1a\n9b"])
def test_other_words_are_sent_as_they_are(store, client, typed):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("可以。", ask=TWO))
    send(client, card, typed)
    assert store.pending(card) == [typed]


def test_a_code_means_nothing_when_nothing_is_asked(store, client):  # noqa: F811
    card, _ = say(store, "看行事曆", "好")
    send(client, card, "1a")
    assert store.pending(card) == ["1a"]


def test_what_is_not_answered_is_listed_again(store):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("可以。", ask=TWO))
    _, run = say(store, "看哪一本？\n→ 工作", "好", card=card)
    assert asked(store, card) == TWO[1:]
    assert "## 還沒回答的待決策事項\n1. 看哪一本？（a. 家庭；b. 工作）" in run.calls[0][0]
    say(store, "是什麼意思？", "就是頻率。", card=card)
    assert asked(store, card) == TWO[1:]
    new = {"question": "要通知嗎？", "options": ["要", "不要"]}
    say(store, "再加通知", actions("好", ask=[new]), card=card)
    assert asked(store, card) == [TWO[1], new]
    say(store, "第一題隔週，通知不用了", actions("好", settled=[1, 2, 7]), card=card)
    assert asked(store, card) == []
    say(store, "謝謝", "不會", card=card)
    assert asked(store, card) == []


def test_asking_the_same_again_takes_its_place(store):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("可以。", ask=TWO))
    changed = {"question": "看哪一本？", "options": ["兩本", "工作"]}
    say(store, "有別的選項嗎", actions("有", ask=[changed]), card=card)
    assert asked(store, card) == [changed, TWO[1]]


def test_only_the_user_settles_a_question(store):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("可以。", ask=ONE))
    say(store, "提醒：看行事曆", actions("該看了", settled=[1]), card=card, source="schedule")
    assert asked(store, card) == ONE


def test_questions_from_before_are_kept_only_while_unanswered(store):  # noqa: F811
    card, _ = say(store, "看行事曆", "好")
    with store._db() as db:
        db.execute("INSERT INTO asks VALUES (?,?)", (store.turns(card)[-1].id, '[{"question": "舊題", "options": ["好"]}]'))
    assert asked(store, card)[0]["question"] == "舊題"
    store.add_turn(card, "user", "好")
    assert asked(store, card) == []
    store.add_turn(card, "agent", "知道了")
    assert store.open_asks(card) == []


@pytest.mark.parametrize("reply", ["兩種都可以。你要哪一個？", "做法有兩種，需要你決定。", "想改的話跟我說一聲。"])
def test_a_decision_written_only_in_the_words_gets_its_options(store, reply):  # noqa: F811
    card, run = say(store, "看行事曆", reply, actions("", ask=ONE))
    assert len(run.calls) == 2 and reply in run.calls[1][0] and run.calls[1][1] == "sess-1"
    assert asked(store, card) == ONE and store.turns(card)[-1].text == reply


def test_nothing_to_decide_after_all(store):  # noqa: F811
    card, run = say(store, "看行事曆", "你問的是哪一本？是家庭那本。", actions(""  # an empty block: looked, nothing
                                                                  ))
    assert len(run.calls) == 2 and asked(store, card) == []


def test_a_plain_answer_is_not_looked_at_twice(store):  # noqa: F811
    _, run = say(store, "看行事曆", "今天沒有會議。")
    assert len(run.calls) == 1


@pytest.mark.parametrize("failed", [BROKEN, "好的"])
def test_options_are_there_even_if_the_agent_cannot_add_them(store, failed):  # noqa: F811
    card, _ = say(store, "看行事曆", "你要哪一個？", failed)
    assert asked(store, card)[0]["options"] == ["照回覆建議的做", "先不做"]


def test_the_workbench_does_the_numbering():
    _, found = parse_actions(actions("好", ask=[{"question": "1. 看哪一本？", "options": ["a. 家庭", "(b) 工作", "c) 其它", "其它，請說明"]},
                                               {"question": "1.5 倍夠嗎？", "options": ["e.g. 夠", "其他天再看"]}]))
    assert found.ask == [{"question": "看哪一本？", "options": ["家庭", "工作"]},
                         {"question": "1.5 倍夠嗎？", "options": ["e.g. 夠", "其他天再看"]}]


@pytest.mark.parametrize("width", [390, 1200])
def test_a_click_only_marks_and_the_send_button_sends(page_at, store, width):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("可以。", ask=ONE))
    page = page_at(width, f"/cards/{card}")
    home, work = page.locator(".ask label", has_text="家庭"), page.locator(".ask label", has_text="工作")
    checked = lambda: page.locator(".ask input:checked").count()  # noqa: E731
    home.click()
    work.click()
    assert checked() == 1 and work.locator("input").is_checked()
    work.click()
    assert checked() == 0 and store.pending(card) == []
    work.click()
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    page.locator(".send button[aria-label=送出]").click()
    page.get_by_text("→ 工作").wait_for()
    assert store.pending(card) == ["看哪一本？\n→ 工作"]


def test_marks_and_draft_stay_when_the_page_brings_in_news(page_at, store):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("可以。", ask=TWO))
    page = page_at(1200, f"/cards/{card}")
    page.fill(".send textarea", "另外查天氣")
    page.locator(".ask label", has_text="工作").click()
    store.add_request(card, "新消息", "")  # changes the same part of the page
    page.get_by_text("新消息").wait_for(timeout=10_000)
    assert page.locator(".ask label", has_text="工作").locator("input").is_checked()
    page.reload()
    assert page.locator(".ask label", has_text="工作").locator("input").is_checked()
    page.locator(".send textarea").press("Enter")
    page.get_by_text("另外查天氣").last.wait_for()
    page.wait_for_function("!document.querySelector('.ask')")
    assert store.pending(card) == ["看哪一本？\n→ 工作\n\n另外查天氣"]


def test_other_is_explained_in_the_conversation(page_at, store):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("可以。", ask=TWO))
    page = page_at(390, f"/cards/{card}")
    box = page.locator(".send textarea")
    other = page.locator(".ask fieldset").nth(1).locator("label", has_text="其它")
    other.click()
    assert box.input_value() == "2c. " and box.evaluate("e => e === document.activeElement")
    other.click()
    assert box.input_value() == ""
    other.click()
    page.keyboard.type("隔週")
    page.locator(".ask label", has_text="工作").click()
    box.press("Enter")
    page.get_by_text("→ 隔週").wait_for()
    assert store.pending(card) == ["看哪一本？\n→ 工作\n\n多久看一次？\n→ 隔週"]


def test_a_mark_that_was_never_sent_is_gone_once_something_else_was_said(page_at, store):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("可以。", ask=ONE))
    page = page_at(1200, f"/cards/{card}")
    page.locator(".ask label", has_text="工作").click()
    say(store, "不用了", actions("好", settled=[1]), card=card)  # said from somewhere else
    say(store, "再看一次", actions("好", ask=ONE), card=card)
    page.reload()
    page.locator(".ask").wait_for()
    assert page.locator(".ask input:checked").count() == 0
    page.fill(".send textarea", "謝謝")
    page.locator(".send textarea").press("Enter")
    page.locator("article.pending", has_text="謝謝").wait_for()
    assert store.pending(card) == ["謝謝"]


def test_a_typed_code_never_picks_what_was_not_there_when_it_was_typed(page_at, store):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("可以。", ask=ONE))
    page = page_at(1200, f"/cards/{card}")
    page.fill(".send textarea", "1a")
    say(store, "提醒：看行事曆", actions("改了。", ask=[{"question": "看哪一本？", "options": ["全部刪掉", "工作"]}]),
        card=card, source="schedule")
    page.get_by_text("全部刪掉").wait_for(timeout=10_000)
    page.locator(".send textarea").press("Enter")
    page.locator("#notice:not([hidden]), article.pending").first.wait_for()
    assert store.pending(card) == [] and page.locator(".send textarea").input_value() == "1a"
    page.locator(".send textarea").press("Enter")  # sent again, having been told
    page.locator("article.pending", has_text="→ 全部刪掉").wait_for()
    assert store.pending(card) == ["看哪一本？\n→ 全部刪掉"]


def test_a_code_from_a_page_that_showed_no_questions_is_not_an_answer(store, client):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("可以。", ask=ONE))
    assert client.post(f"/cards/{card}/reply", data={"text": "1a"}).status_code == 409
    assert store.pending(card) == []


@pytest.mark.parametrize("width", [390, 1200])
def test_picking_at_the_end_of_a_long_talk_leaves_the_page_in_place(page_at, store, width):  # noqa: F811
    card, _ = say(store, "看行事曆", actions("很長的一段。\n\n" * 60, ask=TWO))
    page = page_at(width, f"/cards/{card}")
    page.locator(".ask label").last.click()
    size = page.evaluate("[scrollY, scrollX, document.documentElement.scrollHeight - innerHeight, document.documentElement.scrollWidth - innerWidth]")
    assert size == [0, 0, 0, 0]
