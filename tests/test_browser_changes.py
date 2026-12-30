"""Trying, keeping and dropping a change to the workbench, in a real browser."""
import threading
from datetime import datetime

import pytest

from app import changes
from app.gate import make_server
from tests.browser import HOST, files, page_at, site, store  # noqa: F401
from app.store import TZ
from app.worker import process_one
from tests.fakes import FakeRun, actions
from tests.test_changes import READY, URL, agreed, ready, tried


def test_from_yes_to_live(store, page_at):
    card = store.create_card("加按鈕", "user")
    store.add_request(card, "加一個附件按鈕", "不用先複製", scope="framework")
    page = page_at(1393, f"/cards/{card}")
    page.locator(".request").get_by_role("button", name="同意").click()
    page.locator(".change", has_text="排隊中").wait_for()
    changes.take(store)
    page.locator(".glance .running").wait_for()
    changes.finish(store, 1, READY | {"guarded": ["app/web.py"], "files": ["app/web.py"]})
    page.locator(".change", has_text="排隊中").wait_for()  # nothing to press: it is opened by itself
    assert changes.take(store)["do"] == "opening"
    page.locator(".change", has_text="正在準備試用版").wait_for()
    changes.finish(store, 1, {"state": "trying", "url": URL})
    keep = page.get_by_role("button", name="看說明並核准")
    keep.wait_for()
    assert page.get_by_role("link", name="打開試用版", exact=True).get_attribute("href") == URL
    page.locator(".change summary", has_text="改了 1 個檔案").click()
    page.get_by_role("button", name="看程式差異").click()
    page.locator("#panel-body", has_text="+button").wait_for()
    keep.click()
    assert "+button" in page.content()
    page.get_by_role("button", name="核准並上線").click()
    page.locator(".change", has_text="排隊中").wait_for()
    assert changes.take(store)["do"] == "keeping"
    changes.finish(store, 1, {"state": "live"})
    page.locator("article", has_text="已上線").wait_for()
    done = page.get_by_role("button", name="正常，完成")
    done.wait_for()
    assert done.is_disabled()
    page.get_by_role("button", name="驗證", exact=True).click()
    page.locator(".change", has_text="正在實際跑一次").wait_for()
    process_one(store, FakeRun("查到了"), datetime.now(TZ))
    page.locator(".change button.main", has_text="正常，完成").click()
    page.locator("article", has_text="你確認過了").wait_for()


def test_going_back_from_a_phone(store, page_at):
    card, id = ready(store)
    tried(store, id)
    changes.keep(store, id, "c1")
    changes.finish(store, changes.take(store)["id"], {"state": "live"})
    page = page_at(390, f"/cards/{card}")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.locator("textarea[name=text]").fill("退回")
    page.locator("textarea[name=text]").press("Control+Enter")
    page.locator(".change", has_text="排隊中").wait_for()
    assert store.change(id).state == "undoing"


def test_one_press_puts_it_live_even_with_something_that_cannot_be_undone(store, page_at):
    told = READY["told"] | {"no_way_back": "舊的登入會失效"}
    card, id = ready(store, guarded=["app/web.py"], looks=False, told=told)
    page = page_at(1393, f"/cards/{card}")
    page.get_by_role("button", name="看說明並核准").click()
    page.get_by_role("button", name="核准並上線").wait_for()
    assert page.locator("input[type=checkbox]").count() == 0 and "我知道退不回去" not in page.content()
    page.get_by_role("button", name="核准並上線").click()
    page.locator(".change", has_text="排隊中").wait_for()
    assert store.change(id).reviewed == "c1"


def test_the_way_to_the_approval_page_and_back_has_no_links(store, page_at):
    card, id = ready(store, guarded=["app/web.py"], looks=False)
    page = page_at(1200, f"/cards/{card}")
    for back in ("← 回到", "先不要"):
        page.get_by_role("button", name="看說明並核准").click()
        page.wait_for_url(f"**/changes/{id}/approve?")
        assert page.locator("a").count() == 0
        page.get_by_role("button", name=back).click()
        page.locator("#head").wait_for()
    assert store.change(id).state == "ready"


def test_waiting_for_another_and_calling_it_off(store, page_at):
    first = agreed(store)
    changes.take(store)
    second = agreed(store, "也改按鈕")
    changes.take(store, busy={1: "building"})
    changes.finish(store, 2, {"state": "planned", "spots": [], "same_as": [first]})
    page = page_at(390, f"/cards/{second}")
    page.locator(".change", has_text=f"等 #{first} 改好後再開始").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.get_by_role("button", name="不等，直接做").click()
    page.locator(".change", has_text="排隊中").wait_for()
    changes.finish(store, 1, READY)
    store.set_change(2, state="live")
    tried(store, 1)
    changes.keep(store, 1, "c1")
    page.goto(page.url.rsplit("/", 1)[0] + f"/{first}")
    page.locator("#reply textarea").fill("先不要上線")
    page.get_by_role("button", name="送出").click()
    page.get_by_role("button", name="先收起").click()
    page.get_by_role("button", name="試用", exact=True).wait_for()
    assert store.change(1).state == "ready" and store.change(1).slot is None


def test_asking_for_more_and_dropping_on_a_phone(store, page_at):
    card = agreed(store, "加一個很長很長的說明" * 6)
    changes.finish(store, changes.take(store)["id"], READY)
    tried(store, 1)
    page = page_at(390, f"/cards/{card}")
    page.locator(".send textarea").fill("按鈕大一點")
    page.get_by_role("button", name="送出").click()
    page.locator("article", has_text="按鈕大一點").wait_for()
    process_one(store, FakeRun(actions("好", rework="按鈕大一點")), datetime.now(TZ))
    page.locator(".change", has_text="排隊中").wait_for()
    assert changes.take(store)["wish"] == "按鈕大一點"
    changes.finish(store, 1, READY)
    tried(store, 1)
    page.locator(".choices summary", has_text="丟棄").click()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.get_by_role("button", name="確定丟棄").click()
    page.locator(".change", has_text="正在丟棄").wait_for()
    assert store.change(1).state == "dropping"


@pytest.fixture
def trial(site):
    """The same page behind the gate, on another port of the same host."""
    gate = make_server(site.removeprefix("http://").replace(HOST, "127.0.0.1"), ("127.0.0.1", 0))
    threading.Thread(target=gate.serve_forever, daemon=True).start()
    yield f"http://{HOST}:{gate.server_port}"
    gate.shutdown()


def test_the_trial_neither_gets_nor_changes_the_real_login(store, page_at, site, trial):
    page = page_at(1393)
    other = page.context.new_page()
    other.goto(trial + "/")
    other.wait_for_url("**/login*")  # logged in to the real one, not to this
    other.fill("input[name=password]", "pw")
    other.click("button")
    other.wait_for_url(trial + "/")
    real = {c["name"] for c in page.context.cookies()}
    assert real == {"wb", "trial-wb"}
    # code in the trial cannot press a button on the real page
    card = agreed(store)
    tried = other.evaluate("""async url => { try { await fetch(url, { method: 'POST', mode: 'no-cors', credentials: 'include' }); return 'sent' }
        catch { return 'blocked' } }""", f"{site}/cards/{card}/close")
    assert tried == "blocked" and store.get_card(card).status != "closed"
    page.reload()
    assert page.locator("#cards").count() == 1


def test_the_questions_about_a_change_go_off_once_all_are_picked(store, page_at):
    found = [{"what": "會重複送出", "how": "", "options": ["鎖住按鈕", "整個拿掉"]},
             {"what": "清單會漏一筆", "how": "", "options": ["補上", "整個拿掉"]}]
    card, id = ready(store, looks=False, told={"looks": False, "found": found})
    page = page_at(390, f"/cards/{card}")
    questions = page.locator(".ask fieldset")
    questions.nth(0).get_by_text("鎖住按鈕").click()
    assert store.change(id).state == "ready"  # one is still open
    questions.nth(1).get_by_text("整個拿掉").click()
    page.locator(".change", has_text="排隊中").wait_for()
    assert store.change(id).state == "building" and "鎖住按鈕" in store.change(id).wish


def test_throwing_the_work_away_is_asked_once_more(store, page_at):
    card, id = ready(store, looks=False, told={"looks": False, "found": [{"what": "會重複送出", "how": ""}]})
    page = page_at(1200, f"/cards/{card}")
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator(".ask").get_by_text("退回這項改動").click()
    assert not page.locator(".ask input:checked").count() and store.change(id).state == "ready"
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator(".ask").get_by_text("退回這項改動").click()
    page.locator(".change", has_text="正在丟棄").wait_for()
    assert store.change(id).state == "dropping"
