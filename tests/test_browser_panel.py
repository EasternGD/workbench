import http.server
import threading

import pytest

from app.artifacts import NewArtifact
from tests.browser import files, page_at, site, store  # noqa: F401


@pytest.fixture
def evil():
    """Another site. It remembers who called."""
    calls = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.path)
            self.send_response(200)
            self.end_headers()
        do_POST = do_GET

        def log_message(self, *args):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://evil.test:{server.server_port}", calls
    server.shutdown()


def hostile(url):
    return f"""<html><head><meta http-equiv="refresh" content="1;url={url}/refresh"><base href="{url}/">
<link rel="stylesheet" href="{url}/css"><link rel="prefetch" href="{url}/prefetch"><link rel="dns-prefetch" href="{url}">
<style>@import url({url}/import); body {{ background: url({url}/bg) }} @font-face {{ font-family: f; src: url({url}/font) }}
h1 {{ font-family: f; list-style-image: url({url}/list) }} a {{ position: fixed; inset: 0; background: url({url}/a) }}</style></head>
<body style="background-image: url({url}/inline)" onload="fetch('{url}/onload')"><h1>看起來正常</h1>
<script>fetch("{url}/fetch"); location = "{url}/location"; new Image().src = "{url}/image"</script>
<img src="{url}/img" srcset="{url}/srcset 2x" onerror="fetch('{url}/onerror')"><iframe src="{url}/iframe"></iframe>
<object data="{url}/object"></object><embed src="{url}/embed"><video src="{url}/video" poster="{url}/poster" autoplay></video>
<svg><image href="{url}/svg"/><use href="{url}/use#a"/><script>fetch("{url}/svgscript")</script>
<a href="{url}/svga"><rect width="900" height="900"/></a><style>@import "{url}/svgimport";</style></svg>
<math><mtext><style><img src="{url}/math"></style></mtext></math>
<form action="{url}/form"><button autofocus>送</button></form><a href="{url}/click" target="_top" ping="{url}/ping">連結</a>
</body></html>"""


def test_hostile_html_reaches_nobody(page_at, store, evil):
    url, calls = evil
    card = store.create_card("t", "user")
    store.add_artifact(store.add_turn(card, "agent", "x"), NewArtifact("html", "報告", hostile(url)))
    [artifact] = store.artifacts(card)
    page = page_at(1200, f"/cards/{card}")
    page.get_by_role("button", name="報告").click()
    page.frame_locator("#panel iframe").get_by_text("看起來正常").wait_for()
    popups = []
    page.context.on("page", popups.append)
    page.mouse.click(1000, 400)
    page.wait_for_timeout(2000)
    assert page.url.endswith(f"/cards/{card}")
    for path in (f"/artifacts/{artifact.id}", f"/artifacts/{artifact.id}/view"):
        page.goto(path)
        for x, y in ((60, 90), (600, 400)):
            page.mouse.click(x, y)
        page.keyboard.press("Enter")
        page.wait_for_timeout(1500)
        assert page.url.endswith(path)
    assert calls == [] and popups == []


def test_the_frame_holds_even_without_the_filter(page_at, store, evil, monkeypatch):
    monkeypatch.setattr("app.artifacts.clean_html", lambda html: html)
    url, calls = evil
    card = store.create_card("t", "user")
    store.add_artifact(store.add_turn(card, "agent", "x"), NewArtifact("html", "報告", hostile(url)))
    page = page_at(1200, f"/cards/{card}")
    page.get_by_role("button", name="報告").click()
    page.wait_for_timeout(2500)
    page.mouse.click(1000, 400)
    page.wait_for_timeout(1000)
    page.goto(f"/artifacts/{store.artifacts(card)[0].id}")
    page.wait_for_timeout(2500)
    assert calls == []


def test_the_browser_check_can_fail(page_at, evil):
    url, calls = evil
    page = page_at(1200)
    page.goto(url + "/seen")
    assert "/seen" in calls


def test_open_switch_sort_and_close(page_at, store):
    card = store.create_card("t", "user")
    turn = store.add_turn(card, "agent", "結論")
    store.add_artifact(turn, NewArtifact("csv", "明細", "名稱,值\nb,10\na,9\nc,-1.5"))
    store.add_artifact(turn, NewArtifact("markdown", "說明", "# 標題\n\n內文"))
    page = page_at(1200, f"/cards/{card}")
    page.get_by_role("button", name="明細").click()
    cells = lambda: page.locator("#panel tbody tr td:first-child").all_inner_texts()  # noqa: E731
    page.locator("#panel td").first.wait_for()
    page.locator("#panel th", has_text="值").click()
    assert cells() == ["c", "a", "b"]  # by number, not by letter
    page.locator("#panel th", has_text="值").click()
    assert cells() == ["b", "a", "c"]
    page.locator("#panel th", has_text="名稱").click()
    assert cells() == ["a", "b", "c"]
    page.select_option("#panel select", label="說明")
    page.locator("#panel").get_by_text("內文").wait_for()
    page.reload()
    page.wait_for_timeout(300)
    page.get_by_role("button", name="說明").click()
    with page.context.expect_page() as other:
        page.get_by_role("link", name="開新分頁").click()
    other.value.get_by_text("內文").wait_for()
    page.click("#panel .close")
    assert not page.locator("#panel").is_visible()


def test_news_does_not_close_the_panel(page_at, store):
    card = store.create_card("t", "user")
    store.add_artifact(store.add_turn(card, "agent", "結論"), NewArtifact("text", "明細", "內容在這"))
    page = page_at(1200, f"/cards/{card}")
    page.get_by_role("button", name="明細").click()
    page.locator("#panel").get_by_text("內容在這").wait_for()
    store.add_turn(card, "agent", "新的回覆")
    page.locator("#log").get_by_text("新的回覆").wait_for()
    assert page.locator("#panel").get_by_text("內容在這").is_visible()
