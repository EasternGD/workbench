"""What the look promises: the list in sight, the talk in the middle, no controls that are not needed yet."""
from datetime import datetime, timedelta

import pytest

from app.artifacts import to_html
from app.store import TZ
from app.when import ago
from tests.browser import files, page_at, site, store  # noqa: F401

LONG = "a_repo/docs/superpowers/specs/2026-10-24-a-very-long-file-name-for-a-design.md"
OPEN = "() => openPanel('報告', document.createElement('p'))"


@pytest.fixture
def card(store):
    card = store.create_card("比較", "user")
    store.add_turn(card, "user", "短短一句")
    store.add_turn(card, "agent", f"結論\n\n| 文件 | 狀態 |\n|---|---|\n| `{LONG}` §10 | {'已經寫好實作結果，' * 6} |")
    store.set_status(card, "waiting", actor="user")
    return card


def box(page, selector):
    return page.locator(selector).first.bounding_box()


def test_the_list_is_in_sight_in_an_ordinary_window(page_at, card):
    page = page_at(1393, f"/cards/{card}")
    assert page.locator("#list .item.current").is_visible() and not page.locator("#menu").is_visible()
    page.evaluate(OPEN)  # now the room is for the talk and what is beside it
    assert not page.locator("#list").is_visible() and page.locator("#menu").is_visible()
    page.click("#menu")
    assert page.locator("#list").is_visible()
    page.keyboard.press("Escape")
    page.click("#panel .close")
    assert page.locator("#list").is_visible()


def test_the_talk_stays_in_the_middle(page_at, card):
    page = page_at(1393, f"/cards/{card}")
    talk, mine, reply, send = (box(page, s) for s in ("#talk", "article.user", "article.agent", "#talk > .send"))
    assert reply["width"] <= 961 and abs(send["x"] - reply["x"]) < 2 and abs(send["width"] - reply["width"]) < 2
    assert abs((reply["x"] - talk["x"]) - (talk["x"] + talk["width"] - reply["x"] - reply["width"])) < 20
    assert mine["width"] < 300 and abs(mine["x"] + mine["width"] - reply["x"] - reply["width"]) < 2
    assert page.evaluate("(() => { const w = document.querySelector('.wide'); return w.scrollWidth <= w.clientWidth; })()")


def test_ticks_show_only_while_they_are_needed(page_at, card):
    page = page_at(1393, f"/cards/{card}")
    tick = page.locator("article.user input[type=checkbox]")
    assert not tick.is_visible()
    page.locator("article.user label").click(force=True)
    assert not tick.is_checked()  # nothing gets chosen out of sight
    page.locator(".more > summary").click()
    tick.check()
    assert tick.is_checked() and page.locator(".more").get_attribute("open") is not None


@pytest.mark.parametrize("width", [1393, 1700])
def test_home_shows_what_waits_beside_the_whole_list(page_at, store, width):
    for status in ("closed", "new", "waiting"):
        store.set_status(store.create_card(f"卡 {status}", "user"), status, actor="user")
    store.add_message("user", "x", card_id=2)  # 卡 new
    page = page_at(width)
    assert page.get_by_role("heading", name="1 件待處理").is_visible()
    home, side = page.locator("#home").inner_text(), page.locator("#list").inner_text()
    assert "卡 waiting" in home and "卡 new" not in home
    assert "卡 waiting" in side and "卡 new" in side and "今天關閉（1）" in side


def test_the_number_of_waiting_cards_follows_the_news(page_at, store, card):
    page = page_at(1393)
    store.set_status(store.create_card("新的", "user"), "waiting", actor="user")
    page.get_by_role("heading", name="2 件待處理").wait_for()


def test_copy_never_covers_the_code(page_at, store, card):
    store.add_turn(card, "agent", "```\n" + "x" * 200 + "\n```")
    page = page_at(390, f"/cards/{card}")
    button, code = box(page, ".box:has(pre) .copy"), box(page, ".box pre")
    assert code["x"] + code["width"] <= button["x"] + 1


def test_ago():
    now = datetime(2026, 12, 25, 15, 0, tzinfo=TZ)
    at = lambda **d: (now - timedelta(**d)).isoformat()  # noqa: E731
    assert ago(at(seconds=20), now) == "剛剛"
    assert ago(at(minutes=8), now) == "8 分鐘前"
    assert ago(at(hours=2), now) == "今天 13:00"
    assert ago(at(hours=20), now) == "昨天 19:00"
    assert ago(at(days=3), now) == "12-22 15:00"
    assert ago(at(days=400), now) == "2025-11-20 15:00"


def test_only_columns_of_numbers_go_to_the_right():
    html, _ = to_html("csv", "t", "年份,名稱,報酬,空\n2024,甲,-1.5%,\n2025,乙,\"1,200\",\n".encode())
    assert html.count('<th class="right">') == 1 and "<th>年份</th>" in html and '<td class="right">-1.5%</td>' in html
    assert "<th>名稱</th>" in html and "<th>空</th>" in html and "<td>甲</td>" in html


@pytest.mark.parametrize("width", [1393, 390])
def test_titles_in_the_list_take_one_line(page_at, store, width):
    long = "請幫我把這件說明很長的事情整理好 " * 4 + "a_very_long_name" * 6
    for title in ("短", long):
        store.set_status(store.create_card(title, "user"), "waiting", actor="user")
    store.add_message("user", long)  # not on a card yet
    page = page_at(width)
    # wide: the whole list at the side, what waits in the middle; on a phone everything is in the middle
    titles = page.locator(".item b:visible")
    assert titles.count() == (4 if width == 1393 else 2)
    assert len({round(titles.nth(i).bounding_box()["height"]) for i in range(titles.count())}) == 1
    assert page.locator(".item.pending:visible").bounding_box()["height"] < 60  # two lines would be 78 or more
    assert all(t.bounding_box()["width"] > 10 for t in page.locator(".item time:visible").all())
    assert page.locator("a.item").first.get_attribute("title") == long  # the rest shows when pointed at
    assert page.evaluate("document.documentElement.scrollWidth") <= width


def test_the_theme_in_use_goes_along_with_an_improvement(page_at, store):
    from app import changes
    from tests.test_changes import agreed
    agreed(store, "按鈕")
    page = page_at(1200)
    page.emulate_media(color_scheme="dark")
    with page.expect_response(lambda r: r.request.headers.get("x-theme") == "dark", timeout=9000):
        pass
    assert store.theme() == "dark" and changes.take(store)["theme"] == "dark"
