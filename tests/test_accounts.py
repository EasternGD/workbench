"""Several Claude accounts: Claude Code signs in and renews, the user changes between them with one click."""
import json
import threading
import time
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.accounts import Accounts as Center
from app.accounts import in_words
from app.broker import Broker
from app.store import TZ
from app.web import create_app, hash_password
from runner.accounts import FIRST, Accounts, read_usage
from runner.hide import Hidden
from tests.browser import files, page_at, site, store  # noqa: F401

CLAUDE = '''#!/usr/bin/env python3
import json, os, pathlib, sys, time
home = pathlib.Path(os.environ["CLAUDE_CONFIG_DIR"]); file = home / ".credentials.json"
assert "WORKER_TOKEN" not in os.environ
def sign_in(who, hours, token):
    file.write_text(json.dumps({"who": who, "claudeAiOauth": {"accessToken": token, "expiresAt": (time.time() + hours * 3600) * 1000,
                                                              "refreshTokenExpiresAt": (time.time() + 30 * 86400) * 1000}}))
if sys.argv[1:3] == ["auth", "login"]:
    print("visit:\\nhttps://example.com/sign-in?x=1", flush=True)
    while "#" not in (code := input("Paste code here if prompted > ")):
        print("That doesn't look like the full code.", flush=True)
    sign_in(code.split("#")[0], 8, "token-" + home.name)
elif sys.argv[1:3] == ["auth", "status"]:
    print(json.dumps({"email": json.loads(file.read_text())["who"] + "@example.com", "subscriptionType": "pro", "orgId": "o"}))
elif sys.argv[1:3] == ["-p", "/usage"]:
    print("Current session: 100% used · 4h 10m of 5h · resets Dec 27, 11:30pm (Asia/Taipei)\\nCurrent week (all models): 68% used")
elif sys.argv[1] == "-p" and not (home / "refused").exists():
    sign_in(json.loads(file.read_text())["who"], 8, "renewed")
'''


@pytest.fixture
def mine(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKER_TOKEN", "w" * 32)
    claude = tmp_path / "claude"
    claude.write_text(CLAUDE)
    claude.chmod(0o755)
    return Accounts(tmp_path / "accounts", tmp_path / "proxy", first=True, claude=str(claude))


def sign_in(mine, who):
    mine.do({"do": "add"})
    assert mine.state()["login"] == {"url": "https://example.com/sign-in?x=1"}
    mine.do({"do": "code", "code": f"{who}#x"})
    state = mine.state()
    assert state["login"] is None and state["error"] == ""
    return next(a["id"] for a in state["accounts"] if a["email"] == f"{who}@example.com")


def used(tmp_path):
    return json.loads((tmp_path / "proxy" / "current.json").read_text())


def test_sign_in_change_and_remove(mine, tmp_path):
    assert mine.current() == FIRST
    a = sign_in(mine, "a")
    assert mine.current() == a and used(tmp_path)["token"] == f"token-{a}"  # in place of the long-lived one
    b = sign_in(mine, "b")
    assert mine.current() == a  # only the user changes it
    mine.do({"do": "use", "id": b})
    assert used(tmp_path) == {"id": b, "token": f"token-{b}"}
    assert (tmp_path / "proxy" / "current.json").stat().st_mode & 0o77 == 0
    assert "token-" not in json.dumps(mine.state())
    mine.do({"do": "remove", "id": b})
    assert "使用中" in mine.state()["error"]
    mine.do({"do": "remove", "id": a})
    assert [x["id"] for x in mine.state()["accounts"]] == [b, FIRST] and not (tmp_path / "accounts" / a).exists()
    for id in ("../proxy", "zz", ""):
        mine.do({"do": "remove", "id": id})
        assert "找不到" in mine.state()["error"]


def test_what_is_left_is_known_before_an_account_is_used(mine, tmp_path):
    a, b = sign_in(mine, "a"), sign_in(mine, "b")
    kept = tmp_path / "proxy" / f"limits-{b}.json"
    assert json.loads(kept.read_text())["7d-utilization"] == "0.68"
    for id in (a, b):
        (tmp_path / "proxy" / f"limits-{id}.json").write_text("{}")
    mine.keep()
    assert kept.read_text() == "{}"  # asked for just now
    mine._asked.clear()
    mine.keep()
    assert json.loads(kept.read_text())["5h-utilization"] == "1.0"
    assert (tmp_path / "proxy" / f"limits-{a}.json").read_text() == "{}"  # in use: authproxy hears of it


def test_usage_in_words_becomes_numbers():
    now = datetime(2026, 12, 30, 12, tzinfo=TZ).timestamp()
    said = """Current session: 7% used · 1h of 5h · resets Dec 30, 3pm (Asia/Taipei)
Current week (all models): 68% used · day 6 of 7 · resets Jan 2, 11:30am (Asia/Taipei)"""
    assert read_usage(said, now) == {
        "5h-utilization": "0.07", "5h-reset": str(int(datetime(2026, 12, 30, 15, tzinfo=TZ).timestamp())),
        "7d-utilization": "0.68", "7d-reset": str(int(datetime(2027, 1, 2, 11, 30, tzinfo=TZ).timestamp()))}
    assert read_usage("Current session: 0% used", now)["5h-reset"] == str(int(now + 5 * 3600))
    assert read_usage("something else", now) == {}


def test_a_wrong_code_can_be_pasted_again(mine):
    mine.do({"do": "add"})
    mine.do({"do": "code", "code": "half"})
    assert "代碼不對" in mine.state()["error"] and mine.state()["login"]
    mine.do({"do": "code", "code": "a#x"})
    assert mine.state()["error"] == "" and len(mine.state()["accounts"]) == 2
    mine.do({"do": "add"})
    mine.do({"do": "cancel"})
    assert mine.state()["login"] is None and len(mine.state()["accounts"]) == 2


def test_signing_in_again_replaces_the_old_sign_in(mine, tmp_path):
    old, new = sign_in(mine, "a"), sign_in(mine, "a")
    assert old != new and mine.current() == new and [a["id"] for a in mine.state()["accounts"]] == [new, FIRST]


def ending(tmp_path, id, seconds):
    file = tmp_path / "accounts" / id / ".credentials.json"
    said = json.loads(file.read_text())
    said["claudeAiOauth"]["expiresAt"] = (time.time() + seconds) * 1000
    file.write_text(json.dumps(said))


def test_the_one_in_use_is_renewed_before_it_ends(mine, tmp_path):
    a = sign_in(mine, "a")
    mine.keep()
    assert used(tmp_path)["token"] == f"token-{a}"
    ending(tmp_path, a, 200)
    mine.keep()
    assert used(tmp_path)["token"] == "renewed"


def test_one_that_cannot_be_renewed_is_not_changed_to(mine, tmp_path):
    a, b = sign_in(mine, "a"), sign_in(mine, "b")
    ending(tmp_path, b, -5)
    (tmp_path / "accounts" / b / "refused").touch()
    mine.do({"do": "use", "id": b})
    assert "重新登入" in mine.state()["error"] and mine.current() == a


def test_a_lost_sign_in_is_said_until_it_works_again(mine, tmp_path):
    a = sign_in(mine, "a")
    ending(tmp_path, a, -5)
    (tmp_path / "accounts" / a / "refused").touch()
    mine.keep()
    center = Center()
    center.tell(mine.state())
    assert center.shown()["lost"]["name"] == "a@example.com"
    (tmp_path / "accounts" / a / "refused").unlink()
    mine._tried = float("-inf")
    mine.keep()
    center.tell(mine.state())
    assert center.shown()["lost"] is None
    (tmp_path / "accounts" / a / ".credentials.json").unlink()
    assert mine.state()["accounts"][0]["lost"]


def test_what_another_machine_prints_is_searched_for_these_tokens(mine, tmp_path):
    a = sign_in(mine, "a")
    hidden = Hidden("false", [tmp_path / "accounts", tmp_path / "proxy"])
    hidden.find([])
    (tmp_path / "proxy" / "current.json").unlink()  # changed meanwhile
    assert hidden.obvious()(f"x token-{a} x".encode()) and not hidden.obvious()(b"nothing")


def limits(week, hours=0.1, reset=3600):
    return {f"{w}-{k}": str(v) for w, u in (("7d", week), ("5h", hours)) for k, v in (("utilization", u), ("reset", time.time() + reset))}


def told(*accounts):
    return {"accounts": [{"id": id, "email": f"{id}@example.com", "plan": "pro", "current": n == 0, "ends": time.time() + days * 86400,
                          "limits": left} for n, (id, left, days) in enumerate(accounts)], "login": None, "error": ""}


@pytest.fixture
def accounts():
    center = Center(poll=0.2, wait=3)
    center.tell(told(("a", limits(0.9, 1.0), 20), ("b", limits(0.8), 20), ("c", limits(0.2), 20), ("d", limits(0.1, 1.0), 20)))
    return center


def test_the_one_with_most_left_this_week_is_suggested(accounts):
    assert [a["id"] for a in accounts.shown()["others"]] == ["c", "b", "d"]  # d has nothing left right now
    assert not accounts.shown()["limited"]
    accounts.limited("You've hit your 5-hour limit · resets 3:30pm (UTC)")
    assert accounts.shown()["limited"] and accounts.shown()["again"]
    accounts.tell(told(("a", {}, 20)))
    assert accounts.shown()["again"].endswith("23:30") and accounts.shown()["accounts"][0]["week"] is None


def test_what_is_over_counts_as_unused_and_a_sign_in_about_to_end_is_said():
    center = Center()
    center.tell(told(("a", limits(1.0, 1.0, reset=-5), 2), ("b", {"7d-utilization": "x"}, 20)))
    [a, b] = center.shown()["accounts"]
    assert (a["week"], a["full"], b["week"]) == (0, False, None) and [x["id"] for x in center.shown()["ending"]] == ["a"]


def test_the_agent_is_told_how_much_is_left(accounts, tmp_path):
    said = in_words(accounts.shown())
    assert "- a（使用中）：5 小時已用 100%（" in said and "本週已用 20%（" in said and "@" not in said
    assert in_words(Center().shown()) == ""
    broker = Broker(tmp_path, poll=1)
    broker.usage = lambda: in_words(accounts.shown())
    threading.Thread(target=lambda: broker.run("還剩多少額度？"), daemon=True).start()
    job = broker.take()
    assert said in job["prompt"] and job["prompt"].endswith("還剩多少額度？")
    broker.finish(job["id"], {"ok": True, "text": ""})


def test_the_settings_say_when_the_week_starts_anew(accounts, store, tmp_path):  # noqa: F811
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32, tmp_path, accounts=accounts))
    client.post("/login", data={"password": "pw"})
    anew = accounts.shown()["accounts"][0]["anew"][1]
    assert anew and f"本週已用 90%（{anew} 重算）" in client.get("/settings").text
    accounts.tell(told(("a", limits(0.9, reset=-5), 20)))  # already over: there is no time to tell
    page = client.get("/settings").text
    assert "本週已用 0% · " in page and "重算" not in page


def test_what_waited_goes_on_as_soon_as_another_account_is_in_use(accounts, store, tmp_path):  # noqa: F811
    broker = Broker(tmp_path)
    broker.limited = accounts.limited
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32, tmp_path, broker, "w" * 32, accounts=accounts))
    store.retry_message(store.add_message("user", "問題"), datetime.now(TZ) + timedelta(hours=1))
    broker.finish("x", {"ok": False, "rate_limited": True, "error": "usage limit"})
    assert accounts.shown()["limited"] and store.conversations(datetime.now(TZ)) == "limited"
    head = {"Authorization": "Bearer " + "w" * 32}
    assert client.post("/worker/accounts", json=told(("c", limits(0.2), 20)), headers=head).status_code == 204
    assert not accounts.shown()["limited"] and store.conversations(datetime.now(TZ)) == "busy"
    assert client.post("/worker/accounts", json={}).status_code == 401


def worker(accounts, after):
    """The user's computer: fetches one order and says how it is afterwards."""
    orders = []

    def run():
        while not orders:
            if order := accounts.take():
                orders.append(order)
                accounts.tell(after)

    threading.Thread(target=run, daemon=True).start()
    return orders


def test_an_order_nobody_fetches_does_not_happen_later(accounts):
    accounts._wait = 0.1
    assert not accounts.order(do="use", id="b") and accounts.take() is None


@pytest.mark.parametrize("width", [390, 1200])
def test_one_click_changes_the_account(page_at, accounts, width):  # noqa: F811
    accounts.limited("limit")
    page = page_at(width, "/")
    orders = worker(accounts, told(("c", limits(0.2), 20), ("a", limits(0.9, 1.0), 20)))
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    page.get_by_role("button", name="換 c@example.com").click()
    page.get_by_text("c@example.com · pro · 使用中").wait_for()
    assert orders == [{"do": "use", "id": "c"}] and not page.get_by_text("額度用完").is_visible()


def test_the_page_says_that_a_sign_in_is_lost(page_at, accounts):  # noqa: F811
    lost = told(("a", {}, 0))
    lost["accounts"][0] |= {"lost": True, "ends": 0}
    accounts.tell(lost)
    page = page_at(1200, "/settings")
    page.get_by_text("工作台不能回答").wait_for()
    assert not page.get_by_text("長效 token").is_visible()


def test_signing_in_from_the_page(page_at, accounts):  # noqa: F811
    page = page_at(1200, "/settings")
    worker(accounts, told(("a", {}, 20)) | {"login": {"url": "https://example.com/sign-in"}})
    page.get_by_role("button", name="新增帳號").click()
    page.get_by_role("link", name="打開登入頁").wait_for()
    orders = worker(accounts, told(("a", {}, 20), ("new", {}, 30)))
    page.fill("#code", "abc#def")
    page.keyboard.press("Enter")
    page.locator("#claude").get_by_text("new@example.com").wait_for()
    assert orders == [{"do": "code", "code": "abc#def"}]
    assert "abc#def" not in page.evaluate("JSON.stringify(localStorage)")


@pytest.mark.parametrize("width", [390, 1200])
def test_the_account_is_at_the_foot_of_the_list_and_settings_float_over_the_card(page_at, accounts, store, width):  # noqa: F811
    card = store.create_card("看行事曆", "user")
    page = page_at(width, f"/cards/{card}")
    if width < 1100:
        page.locator("#menu").click()
    page.locator("#me summary").click()
    page.locator("#me progress").nth(1).wait_for()
    page.locator("#me").get_by_role("link", name="設定").click()
    box = page.locator("#box")
    box.get_by_text("a@example.com · pro · 使用中").wait_for()
    box.get_by_role("tab", name="記憶").click()
    assert not page.locator("#claude").is_visible() and page.locator("#memories").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= width
    page.keyboard.press("Escape")
    box.wait_for(state="detached")
    assert page.url.endswith(f"/cards/{card}")


def test_changing_the_account_in_the_menu_stays_on_the_card(page_at, accounts, store):  # noqa: F811
    card = store.create_card("看行事曆", "user")
    page = page_at(1200, f"/cards/{card}")
    orders = worker(accounts, told(("c", limits(0.2), 20), ("a", limits(0.9), 20)))
    page.locator("#me summary").click()
    page.locator("#me").get_by_role("button", name="c@example.com").click()
    page.locator("#me summary b", has_text="c").wait_for()
    assert orders == [{"do": "use", "id": "c"}] and page.url.endswith(f"/cards/{card}")


def test_what_went_wrong_is_seen_over_the_settings(page_at, accounts):  # noqa: F811
    accounts._wait = 0.1  # nobody fetches the order
    page = page_at(1200, "/settings")
    page.get_by_role("button", name="新增帳號").click()
    page.locator("#box #notice", has_text="電腦沒有回應").click()  # not covered by anything


def test_settings_stay_up_to_date_over_a_card(page_at, accounts, store):  # noqa: F811
    page = page_at(1200, f"/cards/{store.create_card('看行事曆', 'user')}")
    page.locator("#me summary").click()
    page.locator("#me").get_by_role("link", name="設定").click()
    worker(accounts, told(("a", {}, 20)) | {"login": {"url": "https://example.com/sign-in"}})
    page.get_by_role("button", name="新增帳號").click()
    page.get_by_role("link", name="打開登入頁").wait_for()
    accounts.tell(told(("a", {}, 20), ("later", {}, 30)))
    page.locator("#box").get_by_text("later@example.com").wait_for()
