import pytest

from tests.browser import files, page_at, site, store  # noqa: F401

REPLY = "form[action$='/reply'] textarea"


@pytest.fixture
def card(store):
    card = store.create_card("比較", "user")
    for i in range(30):
        store.add_turn(card, "agent", f"第 {i} 則\n\n內容")
    return card


def test_refresh_keeps_what_the_user_is_doing(page_at, store, card):
    page = page_at(1200, f"/cards/{card}")
    page.fill(REPLY, "打到一半")
    page.evaluate("""() => { const log = document.querySelector('#log'); log.scrollTop = 150;
        getSelection().selectAllChildren(log.querySelectorAll('article p')[2]); }""")
    before = page.evaluate("[document.querySelector('#log').scrollTop, getSelection().toString()]")
    assert before[0] == 150 and before[1]
    store.add_turn(card, "agent", "剛到的回覆")
    page.locator("#log").get_by_text("剛到的回覆").wait_for(state="attached")
    assert page.evaluate("[document.querySelector('#log').scrollTop, getSelection().toString()]") == before
    assert page.input_value(REPLY) == "打到一半"


def test_new_replies_are_in_view_when_already_at_the_end(page_at, store, card):
    page = page_at(1200, f"/cards/{card}")
    page.evaluate("() => { const log = document.querySelector('#log'); log.scrollTop = log.scrollHeight; }")
    store.add_turn(card, "agent", "剛到的回覆")
    page.locator("#log").get_by_text("剛到的回覆").wait_for(state="attached")
    assert page.evaluate("() => { const l = document.querySelector('#log');"
                         " return l.scrollHeight - l.scrollTop - l.clientHeight < 5; }")


def test_an_expired_login_keeps_the_text(page_at, store, card):
    page = page_at(1200, f"/cards/{card}")
    page.fill(REPLY, "很長的回覆")
    page.context.clear_cookies()
    page.click("form[action$='/reply'] button[aria-label=送出]")
    page.wait_for_url("**/login?next=*")
    assert store.pending(card) == []
    page.fill("input[name=password]", "pw")
    page.click("button")
    page.wait_for_url(f"**/cards/{card}")
    assert page.input_value(REPLY) == "很長的回覆"


def test_a_sent_reply_leaves_no_draft(page_at, store, card):
    page = page_at(1200, f"/cards/{card}")
    page.fill(REPLY, "送出去")
    page.click("form[action$='/reply'] button[aria-label=送出]")
    page.locator("#log").get_by_text("送出去").wait_for()
    assert page.input_value(REPLY) == "" and store.pending(card) == ["送出去"]
    page.reload()
    assert page.input_value(REPLY) == ""


def test_what_was_left_unticked_survives_a_refresh(page_at, store):
    from app import events
    failure = {"id": "1", "key": "job", "title": "job 失敗", "status": "firing", "time": "2026-01-02T03:04:00+00:00"}
    events.preview(store, "airflow", [failure, failure | {"id": "2", "key": "other"}])
    page = page_at(1200, "/settings")
    page.click("[data-tab=sources]")
    page.click("#list-airflow summary")
    page.uncheck("#sources input[value=other]")
    store.save_source("airflow", problem="暫時讀不到")  # the section is drawn anew
    page.locator("#sources").get_by_text("暫時讀不到").wait_for()
    assert not page.is_checked("#sources input[value=other]") and page.is_checked("#sources input[value=job]")
    page.click("#sources form[action$='/enable'] button")
    page.locator("#sources").get_by_text("使用中").wait_for()
    assert store.source("airflow")["excluded"] == ["other"]
