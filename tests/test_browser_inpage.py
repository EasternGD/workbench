"""Moving around the workbench changes what is on the page, and never follows a link to another one.

A browser that sends followed links elsewhere (Edge's split screen) then has nothing to send."""
import pytest

from tests.browser import files, page_at, site, store  # noqa: F401

REPLY = "form[action$='/reply'] textarea"


@pytest.fixture
def cards(store):
    made = []
    for title in ("第一張", "第二張"):
        card = store.create_card(title, "user")
        store.add_turn(card, "agent", f"{title}的內容，[外部](https://example.com/a)")
        store.set_status(card, "waiting", "system")
        made.append(card)
    return made


def watched(page):
    """Marks this document, and collects every page load from here on."""
    loads = []
    page.on("request", lambda r: r.is_navigation_request() and r.frame == page.main_frame and loads.append(r.url))
    page.evaluate("window.same = true")
    return loads


def same(page, loads):
    return page.evaluate("window.same === true") and loads == []


def head(page, title):
    page.locator("#head h1", has_text=title).wait_for()


def test_switching_stays_on_the_same_page(page_at, store, cards):
    page = page_at(1200)
    loads = watched(page)
    page.click("#list >> text=第一張")
    head(page, "第一張")
    assert page.url.endswith(f"/cards/{cards[0]}")
    page.click("#list >> text=第二張")
    head(page, "第二張")
    page.click("#list a[aria-label=新對話]")
    page.locator("textarea[autofocus]").wait_for()
    assert page.evaluate("document.activeElement.matches('textarea')")
    page.click("#list a.calendar")
    page.locator("#calendar").wait_for()
    page.click("a[aria-label=下個月]")
    page.wait_for_url("**/calendar/*")
    page.click("#list a.brand")
    page.locator("#hello").wait_for()
    page.click("#home >> text=第一張")
    head(page, "第一張")
    page.go_back()
    page.locator("#hello").wait_for()
    page.go_forward()
    head(page, "第一張")
    assert same(page, loads)


def test_each_card_keeps_its_own_draft_and_gets_news(page_at, store, cards):
    page = page_at(1200, f"/cards/{cards[0]}")
    loads = watched(page)
    page.fill(REPLY, "給第一張")
    page.click("#list >> text=第二張")
    head(page, "第二張")
    assert page.input_value(REPLY) == ""
    store.add_turn(cards[1], "agent", "剛到的回覆")
    page.locator("#log").get_by_text("剛到的回覆").wait_for()
    assert page.locator("#log").get_by_text("第一張的內容").count() == 0
    page.click("#list >> text=第一張")
    head(page, "第一張")
    assert page.input_value(REPLY) == "給第一張" and same(page, loads)


def test_what_moves_on_after_sending_stays_on_the_page(page_at, store, cards):
    page = page_at(1200, "/new")
    loads = watched(page)
    page.fill("#talk textarea", "開一張新的")
    page.click("#talk button[aria-label=送出]")
    head(page, "開一張新的")
    assert page.input_value(REPLY) == ""
    page.fill(REPLY, "再一句")
    page.click("#talk button[aria-label=送出]")
    page.locator(".pending", has_text="再一句").wait_for()
    page.click("#list >> text=第一張")
    head(page, "第一張")
    page.click("#head button[aria-label=關閉對話]")
    page.locator("#hello").wait_for()
    assert same(page, loads)


def test_closing_the_settings_page_stays_on_the_page(page_at, cards):
    page = page_at(1200, "/settings")
    loads = watched(page)
    page.click("#box .close")
    page.wait_for_url("**/")
    page.locator("#box").wait_for(state="detached")
    page.click("#list >> text=第一張")
    head(page, "第一張")
    assert same(page, loads)


def test_a_narrow_window_switches_in_place(page_at, cards):
    page = page_at(600, f"/cards/{cards[0]}")
    loads = watched(page)
    page.click("#menu")
    page.click("#list >> text=第二張")
    head(page, "第二張")
    assert not page.locator("#list").is_visible() and same(page, loads)


def test_outside_links_and_new_tabs_are_left_alone(page_at, cards):
    page = page_at(1200, f"/cards/{cards[0]}")
    page.context.route("https://example.com/**", lambda route: route.fulfill(body="外面"))
    with page.context.expect_page() as other:
        page.click("#log a[href^=https]")
    assert other.value.url == "https://example.com/a"
    with page.context.expect_page() as tab:
        page.click("#list >> text=第二張", modifiers=["Control"])
    tab.value.wait_for_url(f"**/cards/{cards[1]}")
    assert page.url.endswith(f"/cards/{cards[0]}")


# every time this document is left for another: "push" within it, "reload", or a link or form going elsewhere
LEAVING = """navigation.addEventListener("navigate", e => sessionStorage.setItem("left",
    (sessionStorage.getItem("left") || "") + (e.destination.sameDocument ? "" : e.navigationType + " ")))"""


def test_a_new_version_is_loaded_by_reloading_the_page_asked_for(page_at, cards):
    page = page_at(1200)
    loads = watched(page)
    page.evaluate(LEAVING)
    page.evaluate("document.querySelector('script[src*=page\\\\.js]').setAttribute('src', '/static/page.js?v=old')")
    with page.expect_navigation():
        page.click("#list >> text=第一張")
    head(page, "第一張")
    assert page.evaluate("sessionStorage.getItem('left')") == "reload "
    assert page.url.endswith(f"/cards/{cards[0]}") and loads == [page.url]
    page.go_back()
    page.locator("#hello").wait_for()


def held_back(page, path):
    """Opens a page whose page.js does not arrive until the returned function is called."""
    held = []
    page.route("**/static/page.js*", lambda route: held.append(route))
    page.goto(path, wait_until="commit")

    def release():
        held[0].continue_()
        page.unroute("**/static/page.js*")
    return release


def test_a_click_before_the_page_is_ready_opens_in_place_once_it_is(page_at, cards):
    page = page_at(1200)
    release = held_back(page, "/")
    page.locator("#cards b >> text=第二張").wait_for()
    loads = watched(page)
    page.click("#cards b >> text=第二張", no_wait_after=True)
    page.wait_for_timeout(200)
    assert same(page, loads) and page.url.endswith("/")
    release()
    head(page, "第二張")
    assert page.url.endswith(f"/cards/{cards[1]}") and same(page, loads)


def test_settings_clicked_before_the_page_is_ready_open_over_it(page_at, cards):
    page = page_at(600)
    release = held_back(page, "/")
    page.locator("a[aria-label=設定]:visible").wait_for()
    loads = watched(page)
    page.click("a[aria-label=設定]:visible", no_wait_after=True)
    release()
    page.locator("#box").wait_for()
    assert same(page, loads)


@pytest.mark.parametrize("moved", [False, True])
def test_a_press_still_counts_when_the_list_changes_before_the_release(page_at, store, cards, moved):
    page = page_at(1200)
    loads = watched(page)
    page.locator("#cards b >> text=第一張").hover()
    page.mouse.down()
    if moved:  # another card arrives above the one being pressed
        store.set_status(store.create_card("剛到的一張", "user"), "waiting", "system")
    else:
        store.add_turn(cards[0], "agent", "摘要換了")
    page.evaluate("news()")
    page.mouse.up()
    head(page, "第一張")
    assert same(page, loads)
    page.evaluate("news()")  # what was held back arrives afterwards
    page.locator("#list", has_text="剛到的一張" if moved else "摘要換了").wait_for()


def test_links_to_the_workbench_in_a_reply_change_the_page(page_at, site, store, cards):
    store.add_turn(cards[0], "agent", f"[那一張]({site}/cards/{cards[1]})")
    page = page_at(1200, f"/cards/{cards[0]}")
    loads = watched(page)
    page.click("#log >> text=那一張")
    head(page, "第二張")
    assert page.url.endswith(f"/cards/{cards[1]}") and same(page, loads) and len(page.context.pages) == 1


def test_a_reply_link_clicked_before_the_page_is_ready_opens_in_place(page_at, site, store, cards):
    store.add_turn(cards[0], "agent", f"[那一張]({site}/cards/{cards[1]})")
    page = page_at(1200)
    release = held_back(page, f"/cards/{cards[0]}")
    page.locator("#log >> text=那一張").wait_for()
    loads = watched(page)
    page.click("#log >> text=那一張", no_wait_after=True)
    release()
    head(page, "第二張")
    assert same(page, loads) and len(page.context.pages) == 1


def test_the_list_stays_where_it_was_scrolled_to(page_at, store, cards):
    for i in range(30):
        store.set_status(store.create_card(f"其他 {i}", "user"), "waiting", "system")
    page = page_at(1200)
    page.evaluate("document.querySelector('#cards').scrollTop = 300")
    page.evaluate("document.querySelector('#cards a:nth-of-type(8)').click()")
    page.locator("#head h1").wait_for()
    assert page.evaluate("document.querySelector('#cards').scrollTop") == 300
