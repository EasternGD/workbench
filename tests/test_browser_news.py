import pytest

from tests.browser import files, page_at, site, store  # noqa: F401

REPLY = "form[action$='/reply'] textarea"


@pytest.fixture
def card(store):
    card = store.create_card("比較", "user")
    for i in range(30):
        store.add_turn(card, "agent", f"第 {i} 則\n\n內容")
    return card


def test_enter_sends_and_shift_enter_is_a_new_line(page_at, store, card):
    page = page_at(1200, f"/cards/{card}")
    page.fill(REPLY, "快捷鍵")
    page.press(REPLY, "Shift+Enter")
    page.locator(REPLY).press_sequentially("第二行")
    page.locator(REPLY).dispatch_event("keydown", {"key": "Enter", "isComposing": True, "bubbles": True})
    assert page.input_value(REPLY) == "快捷鍵\n第二行" and store.pending(card) == []
    page.press(REPLY, "Enter")
    page.locator("#log").get_by_text("第二行").wait_for()
    assert store.pending(card) == ["快捷鍵\n第二行"]


def test_copy_works_without_https(page_at, store):
    card = store.create_card("t", "user")
    store.add_turn(card, "agent", "```\nx = 1\ny = 2\n```\n\n|a|b|\n|-|-|\n|1|2|")
    page = page_at(1200, f"/cards/{card}")
    assert not page.evaluate("isSecureContext")
    for number, expected in ((0, "x = 1\ny = 2"), (1, "a\tb\n1\t2")):
        page.locator(".copy").nth(number).click()
        page.fill(REPLY, "")
        page.press(REPLY, "Control+V")
        assert page.input_value(REPLY).strip() == expected


def test_lost_connection_is_shown(page_at, card):
    page = page_at(1200, f"/cards/{card}")
    page.route("**/cards/*", lambda route: route.abort())
    page.fill(REPLY, "還在")
    page.get_by_text("連線中斷，重試中").wait_for(timeout=12000)
    page.unroute("**/cards/*")
    page.get_by_text("連線中斷，重試中").wait_for(state="hidden", timeout=12000)
    assert page.input_value(REPLY) == "還在"


def test_a_refused_form_says_why(page_at, store, card):
    page = page_at(1200, f"/cards/{card}")
    page.locator(".more > summary").click()
    page.fill("input[name=title]", "拆出來")
    page.get_by_role("button", name="拆卡").click()  # nothing is ticked
    page.locator("#notice").wait_for()
    assert page.input_value("input[name=title]") == "拆出來"
