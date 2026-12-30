import pytest

from app.artifacts import NewArtifact
from tests.browser import page_at, site, store  # noqa: F401
from tests.test_browser_panel import evil, hostile  # noqa: F401
from tests.test_shown_files import PNG, FakeFiles, code, notebook, shown


@pytest.fixture
def files():
    return FakeFiles(a_ipynb=notebook(code("plot()", shown(image_png=PNG)), code("df", shown(text_html="<table><tr><td>格</td></tr></table>"))),
                     a_svg=b'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"/>')


def open_file(page_at, store, *paths):
    card = store.create_card("t", "user")
    turn = store.add_turn(card, "agent", "x")
    for path in paths:
        store.add_artifact(turn, NewArtifact("file", path, repo="r", path=path))
    page = page_at(1200, f"/cards/{card}")
    page.get_by_role("button", name=paths[0]).click()
    return page


SEEN = "img => img.decode().then(() => img.naturalWidth)"


def test_pictures_are_seen(page_at, store):
    page = open_file(page_at, store, "a.ipynb", "a.svg")
    frame = page.frame_locator("#panel iframe")
    assert frame.locator("img").evaluate(SEEN) > 0
    assert frame.get_by_text("格").is_visible() and not frame.locator("pre", has_text="plot()").is_visible()
    frame.locator("summary").first.click()
    assert frame.locator("pre", has_text="plot()").is_visible()
    page.select_option("#panel select", label="a.svg")
    assert page.locator("#panel img").evaluate(SEEN) > 0


def test_hostile_notebook_and_picture_reach_nobody(page_at, store, evil, files):
    url, calls = evil
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="99" height="99" '
           f'onload="fetch(\'{url}/a\')"><script>fetch("{url}/b")</script><image xlink:href="{url}/c" width="9" height="9"/>'
           f'<style>@import "{url}/d";</style></svg>')
    files.files |= {"x_svg": svg.encode(), "x_ipynb": notebook(
        {"cell_type": "markdown", "source": f"[連結]({url}/md) ![圖]({url}/mdimg)\n{hostile(url)}"},
        code("x", shown(text_html=hostile(url)), shown(image_svg__xml=svg)))}
    page = open_file(page_at, store, "x.ipynb", "x.svg")
    page.frame_locator("#panel iframe").get_by_text("看起來正常").last.wait_for()
    page.wait_for_timeout(1500)
    page.mouse.click(1000, 400)
    page.select_option("#panel select", label="x.svg")
    page.locator("#panel img").evaluate(SEEN)
    page.goto("/artifacts/1/view")
    page.get_by_text("連結").first.click(force=True)
    page.get_by_text("連結").first.dispatch_event("click")
    page.wait_for_timeout(1000)
    assert page.url.endswith("/artifacts/1/view") and calls == []


@pytest.mark.parametrize("scheme, dark", [("light", False), ("dark", True)])
def test_notebook_follows_the_theme_and_scrolls_wide_tables(page_at, store, files, scheme, dark):
    wide = "<table class='dataframe'><tr>" + "<td>很寬的 欄位 內容</td>" * 30 + "</tr></table>"
    files.files["w_ipynb"] = notebook(code("plot()", shown(image_png=PNG)), code("df", shown(text_html=wide)))
    card = store.create_card("t", "user")
    store.add_artifact(store.add_turn(card, "agent", "x"), NewArtifact("file", "w", repo="r", path="w.ipynb"))
    page = page_at(1200, f"/cards/{card}", color_scheme=scheme)
    page.get_by_role("button", name="w").click()
    frame = page.frame_locator("#panel iframe")
    body = frame.locator("body").evaluate("e => getComputedStyle(e).backgroundColor")
    assert body == page.locator("body").evaluate("e => getComputedStyle(e).backgroundColor")
    padding = frame.locator("img").evaluate("e => getComputedStyle(e).paddingTop")
    assert (padding != "0px") == dark
    assert frame.locator(".wide").evaluate("e => e.scrollWidth > e.clientWidth")


def test_own_colours_stay_readable_in_dark(page_at, store, files):
    marked = '<style type="text/css">#m {background-color: yellow}</style><table><tr><td id="m">最大</td></tr></table>'
    drawing = '<svg width="40" height="20"><text x="0" y="15">圖</text></svg>'
    files.files["c_ipynb"] = notebook(code("a", shown(text_html=marked)), code("b", shown(text_html=drawing)),
                                      code("c", shown(text_html="<table><tr><td id='p'>一般</td></tr></table>")))
    card = store.create_card("t", "user")
    store.add_artifact(store.add_turn(card, "agent", "x"), NewArtifact("file", "c", repo="r", path="c.ipynb"))
    page = page_at(1200, f"/cards/{card}", color_scheme="dark")
    page.get_by_role("button", name="c").click()
    frame = page.frame_locator("#panel iframe")
    ink = "e => getComputedStyle(e).color"
    assert frame.locator("#m").evaluate(ink) == "rgb(29, 29, 31)"
    paper = "e => getComputedStyle(e.closest('.wide')).backgroundColor"
    assert frame.locator("svg").evaluate(paper) == "rgb(255, 255, 255)"
    assert frame.locator("#p").evaluate(ink) == "rgb(232, 232, 230)"
