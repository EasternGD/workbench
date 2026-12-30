"""A change to the workbench itself, as the center sees it: agreed to, built, tried, kept or dropped."""
import base64
import re
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import changes
from app.lookups import rule
from app.store import TZ, Store
from app.web import create_app, hash_password

NOW = datetime.now(TZ)
CHECK = {"setup": [{"do": "在清單加一項", "paste": "\"logs\": 1"}], "ask": "搜尋一次 disk full", "do": "看結果", "see": "12 月 3 日那筆"}
TOLD = {"steps": [{"do": "按按鈕", "see": "出現選單", "wrong": "沒有反應"}], "cannot": ["試不到 agent"],
        "can": ["可以搜尋 log"], "reach": ["只有一個資料夾"], "stops": ["夾帶的指令"], "untested": ["沒連過真的主機"], "check": CHECK,
        "no_way_back": ""}
PNG = b"\x89PNG\r\n\x1a\nrest"
READY = {"state": "ready", "summary": "多了一個按鈕", "looks": True, "told": TOLD, "shots": [base64.b64encode(PNG).decode()], "tests": "9 passed", "files": ["app/static/page.js"],
         "guarded": [], "old_tests": [], "commit": "c1", "base": "b0", "diff": "+button"}
URL = "http://center.test:8781"


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


@pytest.fixture
def client(store, tmp_path):
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32, memory=tmp_path, worker_token="t" * 32),
                        follow_redirects=False)
    client.post("/login", data={"password": "pw"})
    return client


def agreed(store, about="加按鈕", scope="framework"):
    card = store.create_card(about, "user")
    store.add_turn(card, "user", "可以加按鈕嗎")
    store.add_request(card, about, "好用", scope=scope)
    store.settle_request(store.requests(card)[0].id, True)
    return card


def ready(store, about="加按鈕", opening=False, **more):
    """Made, and by default with no trial open, as after it was put away. opening: as it comes out, see test_prewarm.py."""
    card = agreed(store, about)
    others = {c.id: "opening" for c in store.changes("state='opening'")}  # theirs are not what is asked for here
    job = changes.take(store, busy=others)
    if job["do"] == "planning":
        changes.finish(store, job["id"], {"state": "planned", "spots": [], "same_as": []})
        job = changes.take(store, busy=others)
    changes.finish(store, job["id"], READY | more)
    if not opening and store.change(job["id"]).state == "opening":
        store.set_change(job["id"], state="ready")
    return card, job["id"]


def tried(store, id, base="b0"):
    if store.change(id).state != "opening":  # else it is being opened by itself
        changes.open_trial(store, id)
    assert changes.take(store, base=base)["do"] == "opening"
    changes.finish(store, id, {"state": "trying", "url": URL})


def test_yes_starts_the_work_only_for_the_framework(store):
    agreed(store, "改設定", scope="personal")
    assert changes.take(store) is None
    card = agreed(store)
    assert store.get_card(card).state == "處理中"
    job = changes.take(store)
    assert (job["do"], job["about"], job["slot"]) == ("building", "加按鈕", None) and "可以加按鈕嗎" in job["talk"]
    assert "加按鈕" in rule(store) and "不要重複提出" in rule(store)


def test_what_was_agreed_to_before_waits_for_a_click(store, client):
    card = agreed(store)
    with store._db() as db:
        db.execute("DELETE FROM changes")
    assert "開始做" in client.get(f"/cards/{card}").text and changes.take(store) is None
    grant = store.to_start(card)[0].id
    for _ in range(2):  # twice does no harm
        assert client.post(f"/grants/{grant}/start").headers["location"] == f"/cards/{card}"
    assert len(store.changes()) == 1


def test_tried_and_kept(store, client):
    card, id = ready(store)
    assert client.post(f"/changes/{id}/keep", data={"commit": "c1"}).status_code == 409  # not tried yet
    assert client.post(f"/changes/{id}/try").status_code == 303 and store.get_card(card).state == "處理中"
    assert changes.take(store)["slot"] == 1
    changes.finish(store, id, {"state": "trying", "url": URL})
    html = client.get(f"/cards/{card}").text
    assert URL in html and "多了一個按鈕" in html and "9 passed" in html
    assert store.get_card(card).state == "待處理" and [a.title for a in store.artifacts(card)] == ["程式差異"]
    assert client.post(f"/changes/{id}/keep", data={"commit": "other"}).status_code == 409
    assert client.post(f"/changes/{id}/keep", data={"commit": "c1"}).status_code == 303
    assert client.post(f"/changes/{id}/drop").status_code == 409
    job = changes.take(store)
    assert (job["do"], job["commit"]) == ("keeping", "c1")
    changes.finish(store, id, {"state": "live"})
    changes.finish(store, id, {"state": "live"})  # sent twice
    assert store.change(id).state == "live" and store.to_start(card) == [] and "加按鈕" not in rule(store)
    assert sum("已上線" in t.text for t in store.turns(card)) == 1


def says_yes(client, id):
    """What the button on the page with the whole explanation sends."""
    page = client.get(f"/changes/{id}/approve").text
    return {k: re.search(f'name="{k}" value="(\\w+)"', page)[1] for k in ("commit", "approved")}


def test_security_needs_its_own_yes_for_this_very_version(store, client):
    card, id = ready(store, guarded=["app/web.py"], files=["app/web.py"])
    tried(store, id)
    page = client.get(f"/cards/{card}").text
    assert "看說明並核准" in page and "留下來用</button>" not in page
    assert client.post(f"/changes/{id}/keep", data={"commit": "c1"}).status_code == 409
    assert client.post(f"/changes/{id}/keep", data={"commit": "c0", "approved": "1"}).status_code == 409
    client.post(f"/changes/{id}/again", data={"wish": "大一點"})
    job = changes.take(store)
    assert (job["do"], job["wish"], job["reviewed"], job["slot"]) == ("building", "大一點", False, 1)
    changes.finish(store, id, READY | {"guarded": ["app/web.py"], "commit": "c2"})
    assert changes.take(store)["do"] == "opening"  # in place of the old one
    changes.finish(store, id, {"state": "trying", "url": URL})
    assert client.post(f"/changes/{id}/keep", data={"commit": "c2"}).status_code == 409
    assert client.post(f"/changes/{id}/keep", data={"commit": "c2", "approved": "1"}).status_code == 409
    assert client.post(f"/changes/{id}/keep", data=says_yes(client, id)).status_code == 303
    assert changes.take(store)["reviewed"] is True


def test_dropped_only_after_a_result(store, client):
    card = agreed(store)
    id = changes.take(store)["id"]
    assert client.post(f"/changes/{id}/drop").status_code == 409
    changes.finish(store, id, {"state": "failed", "error": "測試沒過"})
    assert "測試沒過" in client.get(f"/cards/{card}").text and "從卡住的地方繼續" in client.get(f"/cards/{card}").text
    client.post(f"/changes/{id}/drop")
    assert changes.take(store)["do"] == "dropping"
    changes.finish(store, id, {"state": "dropped"})
    assert store.change(id).slot is None and store.to_start(card) == []


def test_a_failure_to_go_live_leaves_it_ready(store):
    card, id = ready(store)
    tried(store, id)
    changes.keep(store, id, "c1")
    changes.take(store)
    changes.finish(store, id, {"state": "failed", "error": "打不開，已退回上一版"})
    assert store.change(id).state == "ready" and "已退回上一版" in store.turns(card)[-1].text


def test_lost_work_is_handed_out_again_but_not_forever(store):
    card = agreed(store)
    assert [changes.take(store)["id"] for _ in range(3)] == [1, 1, 1]
    assert changes.take(store) is None and store.change(1).state == "failed"
    assert "一直中斷" in store.turns(card)[-1].text


def test_waits_when_the_usage_limit_is_reached(store):
    agreed(store)
    changes.finish(store, changes.take(store, NOW)["id"], {"state": "later"}, NOW)
    assert changes.take(store, NOW + timedelta(minutes=9)) is None
    assert changes.take(store, NOW + timedelta(minutes=11))["do"] == "building"


def test_a_setting_that_would_do_is_written_out(store):
    card = agreed(store)
    changes.finish(store, changes.take(store)["id"], {"state": "personal", "note": "在清單加一項"})
    assert "在清單加一項" in store.turns(card)[-1].text and store.get_card(card).mark == "可關閉"


def test_news_opens_a_closed_card_and_a_merged_card_takes_it_along(store):
    a, b = agreed(store), store.create_card("b", "user")
    id = changes.take(store)["id"]
    store.merge(a, b)
    store.set_status(b, "closed", actor="user")
    changes.finish(store, id, READY | {"looks": False})  # nothing to open first
    assert store.get_card(b).state == "待處理" and store.get_card(b).unread


def test_only_the_worker_may_take_changes_and_only_our_pages_may_post(store, client):
    card = agreed(store)
    assert client.post("/worker/change/next").status_code == 401
    headers = {"Authorization": "Bearer " + "t" * 32}
    assert client.post("/worker/change/next", headers=headers).status_code == 204  # an older version of the other side
    body = {"base": "b0", "busy": {}, "at_once": 2, "room": True, "clashes": []}
    assert client.post("/worker/change/next", headers=headers, json=body).json()["do"] == "building"
    assert client.post("/worker/change/next", headers=headers, json=body | {"busy": {"1": "testing"}}).status_code == 204
    assert "正在測試" in client.get(f"/cards/{card}").text
    assert client.post("/worker/change/result/1", headers=headers, json=READY).status_code == 200
    assert client.post("/worker/change/next", headers=headers, json=body).json()["do"] == "opening"  # by itself
    assert client.post("/worker/change/live/1", headers=headers).json() == {"answer": "cancelled"}
    tried(store, 1)
    # the trial runs on the same host, where the browser sends the same cookies
    for origin in ("http://testserver:8781", "null", "http://evil.test"):
        assert client.post("/changes/1/keep", data={"commit": "c1"}, headers={"Origin": origin}).status_code == 403
    assert client.post("/changes/1/keep", data={"commit": "c1"}, headers={"Origin": "http://testserver"}).status_code == 303
    assert store.get_card(card).state == "處理中"


def test_what_does_not_work_is_shown_and_cannot_go_live(store, client):
    card, id = ready(store, told={"looks": True, "failing": "測試沒有全過：\n\n1 failed"}, shots=[])
    page = client.get(f"/cards/{card}").text
    assert "還不能上線" in page and "1 failed" in page and changes.REPAIR in page and "留下來用" not in page
    store.set_change(id, slot=1)
    assert client.post(f"/changes/{id}/keep", data={"commit": "c1"}).status_code == 409
    store.set_change(id, slot=None)
    assert changes.take(store, base="b9") is None  # it does not run after the newest version meanwhile
    client.post(f"/changes/{id}/again")
    job = changes.take(store, base="b9")
    assert job["do"] == "building" and "1 failed" in job["wish"]


def test_what_was_found_and_left_is_listed(store, client):
    review = {"high": ["同意前就會執行"], "known": ["中等：逾時說成沒找到"], "later": False}
    _, id = ready(store, looks=False, guarded=["app/lookups.py"], told=TOLD | {"review": review})
    page = client.get(f"/changes/{id}/approve").text
    assert "同意前就會執行" in page and "已知的小問題（1），沒有修" in page and "中等：逾時說成沒找到" in page


def test_what_did_not_work_is_three_sentences_and_the_record_is_put_away(store):
    card = agreed(store)
    log = "FAILED tests/test_x.py::test_a\n1 failed"
    changes.finish(store, changes.take(store)["id"], {"state": "failed", "error": f"改了 3 輪，測試沒有全過：\n\n```\n{log}\n```"})
    turn = store.turns(card)[-1]
    assert turn.text.split("\n\n") == ["**沒有做成**：改了 3 輪，測試沒有全過。", "正式站沒有受影響，但這次要的改動還沒有生效。",
                                       "選「從卡住的地方繼續」，會保留已經改好的部分，從上次停下的地方接著做。"]
    assert [(a.turn_id, a.title, a.body) for a in store.artifacts(card)] == [(turn.id, "測試紀錄", log)]


@pytest.mark.parametrize("result, first, last, kept", [
    ({"error": "KeyError: 'slot'"}, "**沒有做成**：改的過程中，程式自己出了錯。", "從上次停下的地方", "KeyError: 'slot'"),
    ({"error": "要加套件才做得到。", "ask": [{"question": "要怎麼做？", "options": ["不加套件", "先不加這個功能"]}]},
     "**沒有做成**：要加套件才做得到。", "在下面選一個做法", ""),
    ({}, "**沒有做成**：原因不明。", "從上次停下的地方", ""),
])
def test_what_did_not_work_says_only_what_can_be_done(store, result, first, last, kept):
    card = agreed(store)
    changes.finish(store, changes.take(store)["id"], {"state": "failed"} | result)
    said = store.turns(card)[-1].text.split("\n\n")
    assert len(said) == 3 and said[0] == first and last in said[2]
    assert ("從卡住的地方繼續" in said[2]) == (not result.get("ask"))
    assert [a.body for a in store.artifacts(card)] == ([kept] if kept else [])
