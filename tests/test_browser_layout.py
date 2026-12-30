from datetime import datetime

import pytest
from playwright.sync_api import expect

from app.store import TZ
from tests.browser import files, page_at, site, store  # noqa: F401

OPEN = "() => openPanel('報告', Object.assign(document.createElement('p'), {textContent: '成品內容'}))"


@pytest.fixture
def card(store):
    card = store.create_card("比較", "user")
    store.add_turn(card, "agent", "結論\n\n|" + "很寬的欄位|" * 12 + "\n|" + "-|" * 12 + "\n|" + "123456789|" * 12
                   + "\n\nhttps://a.example/" + "x" * 300)
    store.set_status(card, "waiting", actor="user")
    return card


def shown(page):
    return [name for name in ("#list", "#talk", "#panel") if page.locator(name).is_visible()]


def test_three_columns_in_a_wide_window(page_at, card):
    page = page_at(1700, f"/cards/{card}")
    assert shown(page) == ["#list", "#talk"]  # the panel takes no room until something is open
    page.evaluate(OPEN)
    assert shown(page) == ["#list", "#talk", "#panel"]
    page.click("#panel .close")
    assert shown(page) == ["#list", "#talk"]


def test_two_columns_in_a_normal_window(page_at, card):
    page = page_at(1200, f"/cards/{card}")
    page.evaluate(OPEN)
    assert shown(page) == ["#talk", "#panel"]
    page.click("#menu")
    assert "#list" in shown(page)
    page.keyboard.press("Escape")
    assert shown(page) == ["#talk", "#panel"]


def test_one_column_at_a_time_in_a_small_window(page_at, card):
    page = page_at(390, f"/cards/{card}")
    assert not page.locator("#tabs").is_visible()
    page.evaluate(OPEN)
    assert shown(page) == ["#panel"]
    page.get_by_role("button", name="對話").click()
    assert shown(page) == ["#talk"]
    page.get_by_role("button", name="成品").click()
    assert shown(page) == ["#panel"]


def test_the_columns_follow_the_window_as_it_changes(page_at, card):
    page = page_at(1700, f"/cards/{card}")
    page.evaluate(OPEN)
    page.set_viewport_size({"width": 850, "height": 800})
    assert shown(page) == ["#panel"]


def test_the_panel_width_is_remembered(page_at, card):
    page = page_at(1200, f"/cards/{card}")
    page.evaluate(OPEN)
    width = lambda: page.locator("#panel").bounding_box()["width"]  # noqa: E731
    before, bar = width(), page.locator("#divider").bounding_box()
    page.mouse.move(bar["x"] + 2, 300)
    page.mouse.down()
    page.mouse.move(bar["x"] - 148, 300, steps=5)
    page.mouse.up()
    after = width()
    assert 130 < after - before < 170
    page.reload()
    page.evaluate(OPEN)
    assert abs(width() - after) < 3


@pytest.mark.parametrize("width", [360, 390, 900, 1100, 1393, 1600])
def test_no_sideways_scroll(page_at, card, width):
    page = page_at(width, f"/cards/{card}")
    for step in (None, OPEN):
        if step:
            page.evaluate(step)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth && document.body.scrollWidth <= innerWidth")
    page.goto("/")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width", [390, 1000])
def test_home_lists_what_waits_first(page_at, store, width):
    for status in ("closed", "new", "waiting", "failed"):
        store.set_status(store.create_card(f"卡 {status}", "user"), status, actor="user", reason="原因" if status == "failed" else "")
    store.add_message("user", "x", card_id=2)  # 卡 new
    page = page_at(width)
    text = page.locator("#home").inner_text()
    marks = ["待處理", "卡 failed", "原因", "卡 waiting", "處理中", "卡 new", "今天關閉（1）"]
    assert [text.index(m) for m in marks] == sorted(text.index(m) for m in marks)
    assert not page.locator("#home").get_by_text("卡 closed").is_visible()
    assert page.get_by_placeholder("丟一件事給工作台").is_visible()


def test_empty_states(page_at, store):
    page = page_at(1200)
    assert "丟一件事給工作台" in page.locator("#home").inner_text()
    store.set_status(store.create_card("t", "user"), "closed", actor="user")
    page.reload()
    assert "目前沒有待處理的事" in page.locator("#home").inner_text()


def test_running_card_shows_elapsed_time(page_at, store, card):
    store.add_message("user", "再查", card_id=card)
    store.claim_message(datetime.now(TZ))
    page = page_at(1200, f"/cards/{card}")
    page.locator(".running", has_text="處理中").wait_for()
    first = page.locator(".running").inner_text()
    expect(page.locator(".running")).not_to_have_text(first, use_inner_text=True)


def test_everything_from_before_works_on_a_phone(page_at, store, card):
    other = store.create_card("另一張", "user")
    turn = store.add_turn(card, "user", "要拆走的")
    store.add_schedule("remind", "舊提醒", cron="0 9 * * *")
    page = page_at(390, f"/cards/{card}")

    def menu(selector="#menu"):
        page.click(selector)

    def more():
        page.locator(".more > summary").click()

    page.fill("#talk textarea[name=text]", "不對，查錯表")
    page.get_by_role("button", name="送出").click()
    page.get_by_text("不對，查錯表").first.wait_for()
    more()
    page.fill("input[name=title]", "拆出來")
    page.check(f"input[value='{turn}']")
    page.get_by_role("button", name="拆卡").click()
    page.wait_for_url(lambda url: not url.endswith(f"/cards/{card}"))
    new = int(page.url.rsplit("/", 1)[1])
    assert [t.text for t in store.turns(new)] == ["要拆走的"]
    more()
    page.select_option("select[name=into]", str(other))
    page.get_by_role("button", name="併入").click()
    page.wait_for_url(f"**/cards/{other}")
    page.get_by_role("button", name="關閉對話").click()
    page.wait_for_url(lambda url: url.endswith("/"))
    assert store.get_card(other).status == "closed"
    page.goto(f"/cards/{other}")
    page.get_by_role("button", name="重開").click()
    page.get_by_role("button", name="關閉對話").wait_for()
    menu()
    page.locator("#me summary").click()
    page.locator("#me").get_by_role("link", name="設定").click()
    page.get_by_role("tab", name="提醒").click()
    page.get_by_role("button", name="停止提醒").click()
    page.get_by_text("沒有提醒").wait_for()
    assert store.schedules() == []
    page.get_by_role("tab", name="記憶").click()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390


def test_nothing_waiting_is_said_in_line_with_its_heading(page_at):
    page = page_at(1200, "/")
    left = page.evaluate("""[...document.querySelectorAll("#cards h2, #cards .empty")].map(e => {
      const text = document.createRange(); text.selectNodeContents(e); return Math.round(text.getBoundingClientRect().left); })""")
    assert len(left) >= 2 and len(set(left)) == 1
