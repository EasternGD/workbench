"""What a trial cannot show: explained, approved, checked once it is live, and taken back if it is not right."""
from datetime import datetime

import pytest

from app import changes
from app.runclient import RunResult
from app.store import TZ
from app.worker import process_one
from runner.change import GUARDED
from tests.fakes import FakeRun, actions
from tests.test_changes import PNG, READY, TOLD, client, ready, says_yes, store, tried  # noqa: F401

ABILITY = {"looks": False, "guarded": ["runner/worker.py"], "files": ["runner/worker.py"], "shots": [], "told": {
    k: v for k, v in TOLD.items() if k not in ("steps", "cannot")}}


def now():
    return datetime.now(TZ)


def live(store, about="查主機", **more):
    card, id = ready(store, about, **ABILITY | more)
    changes.keep(store, id, "c1", approved=True)
    assert changes.take(store)["do"] == "keeping"
    changes.finish(store, id, {"state": "live"})
    return card, id


def test_an_ability_is_never_to_be_tried(store, client):
    card, id = ready(store, **ABILITY)
    page = client.get(f"/cards/{card}").text
    assert "可以試用" not in store.turns(card)[-1].text and "/try" not in page and "看說明並核准" in page
    page = client.get(f"/changes/{id}/approve").text
    for said in ("可以搜尋 log", "只有一個資料夾", "夾帶的指令", "沒連過真的主機", "12 月 3 日那筆"):
        assert said in page
    assert client.post(f"/changes/{id}/try").status_code == 409
    assert client.post(f"/changes/{id}/keep", data={"commit": "c1"}).status_code == 409
    assert client.post(f"/changes/{id}/keep", data={"commit": "c1", "approved": "1"}).status_code == 409
    assert client.post(f"/changes/{id}/keep", data=says_yes(client, id)).status_code == 303


def test_what_can_be_seen_comes_with_steps_and_pictures(store, client):
    card, id = ready(store)
    page = client.get(f"/cards/{card}").text
    for said in ("按按鈕", "出現選單", "沒有反應", "試不到 agent", f"/changes/{id}/shot/1"):
        assert said in page
    assert "可以搜尋 log" not in page and client.get(f"/changes/{id}/shot/1").content == PNG
    assert client.get(f"/changes/{id}/shot/2").status_code == 404
    tried(store, id)
    changes.keep(store, id, "c1")
    changes.take(store)
    changes.finish(store, id, {"state": "live"})
    assert client.get(f"/changes/{id}/shot/1").status_code == 404 and store.get_card(card).status == "suggest_close"


def test_pictures_that_are_none_are_left_out(store, client):
    _, id = ready(store, shots=["bm90IGEgcGljdHVyZQ=="])
    assert client.get(f"/changes/{id}/shot/1").status_code == 404


def test_one_without_explanations_waits_for_them(store, client):
    card, id = ready(store, told={})
    assert "還沒有說明" in client.get(f"/cards/{card}").text
    assert client.post(f"/changes/{id}/try").status_code == 409


def test_documents_alone_need_neither(store, client):
    card, id = ready(store, looks=False, told={"looks": False}, files=["docs/a.md"])
    assert "在試用版看不到" in client.get(f"/cards/{card}").text
    assert client.post(f"/changes/{id}/keep", data={"commit": "c1"}).status_code == 303


def test_done_only_after_a_real_check_and_the_users_yes(store, client):
    card, id = live(store)
    assert store.change(id).state == "unproven" and store.get_card(card).status == "waiting"
    assert "等你確認" in client.get(f"/cards/{card}").text and client.post(f"/changes/{id}/confirm").status_code == 409
    assert client.post(f"/cards/{card}/close").status_code == 409
    assert client.post(f"/changes/{id}/prove").status_code == 303
    assert client.post(f"/changes/{id}/prove").status_code == 409 and client.post(f"/changes/{id}/confirm").status_code == 409
    run = FakeRun("查到一筆")
    process_one(store, lambda *a, **k: RunResult(**{**vars(run(*a, **k)), "ran": "### logs\n12/3 disk full"}), now())
    assert "搜尋一次 disk full" in run.calls[0][0] and "不要替使用者判定成功" in run.calls[0][0]
    assert store.artifacts(card)[-1].body == "### logs\n12/3 disk full"  # what was really found, beside what the agent says
    assert client.post(f"/changes/{id}/confirm").status_code == 303
    assert store.change(id).state == "live" and store.get_card(card).status == "suggest_close"
    assert "確認過了" in store.turns(card)[-1].text


def test_the_others_go_live_without_waiting_for_that(store, client):
    first, _ = live(store)
    other, id = ready(store, "按鈕")
    tried(store, id)
    changes.keep(store, id, "c1")
    assert "後再上線" not in client.get(f"/cards/{other}").text
    assert "直接說「退回」" in client.get(f"/cards/{first}").text
    changes.undo(store, 1)  # only going back comes first
    assert f"等 #{first} 退回後再上線" in client.get(f"/cards/{other}").text
    assert changes.take(store)["do"] == "undoing"
    assert changes.may_go_live(store, 1) == "go" and changes.take(store, busy={1: "undoing"}) is None
    changes.finish(store, 1, {"state": "undone", "commit": "c9", "base": "b1"})
    assert changes.take(store)["do"] == "keeping"


def test_one_not_confirmed_can_be_taken_back_after_others_went_live(store):
    live(store)
    _, id = ready(store, "按鈕")
    tried(store, id)
    changes.keep(store, id, "c1")
    assert changes.take(store)["do"] == "keeping"
    changes.finish(store, id, {"state": "live"})
    assert store.change(id).live_at and changes.can_undo(store, store.change(1))


def test_taken_back_says_what_the_user_has_to_remove(store, client):
    card, id = live(store)
    assert client.post(f"/changes/{id}/undo").status_code == 303
    changes.finish(store, changes.take(store)["id"], {"state": "undone", "commit": "c9", "base": "b1"})
    change, said = store.change(id), store.turns(card)[-1].text
    assert (change.state, change.up, change.commit_id) == ("undone", "", "c9")
    assert "已退回上一版" in said and "自己刪" in said
    assert "確定丟棄" in client.get(f"/cards/{card}").text and "核准並上線" not in client.get(f"/cards/{card}").text
    changes.again(store, id, "再小心一點")
    assert changes.take(store)["do"] == "building"


def test_a_better_version_replaces_it_and_giving_that_up_leaves_it(store):
    card, id = live(store)
    changes.again(store, id, "再快一點")
    job = changes.take(store)
    assert (job["do"], job["up"]) == ("building", True)
    changes.finish(store, id, READY | ABILITY | {"commit": "c2"})
    assert changes.can_undo(store, store.change(id))
    changes.drop(store, id)
    changes.finish(store, changes.take(store)["id"], {"state": "dropped"})
    assert (store.change(id).state, store.change(id).commit_id) == ("unproven", "c1")
    changes.again(store, id, "再快一點")
    changes.finish(store, changes.take(store)["id"], READY | ABILITY | {"commit": "c3"})
    changes.keep(store, id, "c3", approved=True)
    changes.finish(store, changes.take(store)["id"], {"state": "live"})
    assert (store.change(id).state, store.change(id).up) == ("unproven", "c3")


def test_a_background_service_that_fell_back_takes_all_of_it_back(store, client):
    card, id = live(store)
    body = {"why": "120 秒內沒有連上"}
    assert client.post(f"/worker/change/fell/{id}", json=body).status_code == 401
    token = {"Authorization": "Bearer " + "t" * 32}
    assert client.post(f"/worker/change/fell/{id}", json=body, headers=token).status_code == 200
    assert "120 秒內" in store.turns(card)[-1].text and changes.take(store)["do"] == "undoing"
    turns = len(store.turns(card))
    client.post(f"/worker/change/fell/{id}", json=body, headers=token)  # said again after a restart
    client.post("/worker/change/fell/99", json=body, headers=token)
    assert len(store.turns(card)) == turns


def test_the_last_resort_works_after_the_users_yes_too(store):
    _, id = live(store, told=ABILITY["told"] | {"check": TOLD["check"] | {"ask": ""}})
    changes.confirm(store, id)
    changes.fell(store, id, "在電腦上手動退回")
    assert changes.take(store)["do"] == "undoing"


def test_a_failure_to_go_back_says_so(store):
    card, id = live(store)
    changes.undo(store, id)
    changes.take(store)
    changes.finish(store, id, {"state": "failed", "error": "改到同一處"})
    assert store.change(id).state == "unproven" and "沒有退回" in store.turns(card)[-1].text


def test_what_was_tried_can_go_back_after_the_next_too(store, client):
    cards = []
    for about in ("甲", "乙"):
        card, id = ready(store, about)
        tried(store, id)
        changes.keep(store, id, "c1")
        changes.finish(store, changes.take(store)["id"], {"state": "live"})
        cards.append(card)
        assert "確定退回" not in client.get(f"/cards/{card}").text
    assert client.post("/changes/1/undo").status_code == 303


@pytest.mark.parametrize("setup", [None, [], [{"do": "x"}]])
def test_a_check_the_user_makes_alone(store, client, setup):
    check = {"ask": "", "do": "登出再登入", "see": "進得去", "setup": setup or []}
    card, id = live(store, told=ABILITY["told"] | {"check": check, "no_way_back": "舊的登入會失效"})
    page = client.get(f"/cards/{card}").text
    assert "登出再登入" in page and "/prove" not in page and client.post(f"/changes/{id}/confirm").status_code == 303


# findings of the review of all this
STYLE = READY | {"files": ["app/static/style.css"], "commit": "c2"}


def test_a_better_looking_version_does_not_hide_what_was_not_confirmed(store, client):
    card, id = live(store)
    changes.again(store, id, "字大一點")
    changes.take(store)
    changes.finish(store, id, STYLE)
    tried(store, id)
    changes.drop(store, id)
    changes.finish(store, changes.take(store)["id"], {"state": "dropped"})
    change = store.change(id)
    assert change.guarded == ["runner/worker.py"] and change.told["can"] == ["可以搜尋 log"] and "steps" not in change.told and not change.looks
    changes.again(store, id, "字大一點")
    changes.take(store)
    changes.finish(store, id, STYLE)
    tried(store, id)
    changes.keep(store, id, "c2")
    changes.finish(store, changes.take(store)["id"], {"state": "live"})
    change = store.change(id)
    assert change.state == "unproven" and change.ability and changes.to_prove(store, change)
    assert client.post(f"/changes/{id}/confirm").status_code == 409
    changes.undo(store, id)
    changes.finish(store, changes.take(store)["id"], {"state": "undone", "commit": "c9", "base": "b1"})
    assert store.change(id).state == "undone"


def test_an_attempt_that_failed_or_only_asked_is_no_check(store, client):
    card, id = live(store)
    client.post(f"/changes/{id}/prove")
    store.finish_message(store.change(id).proof, card)  # given up after the last failure: nothing was said
    store.set_status(card, "failed", "system", "x")
    assert client.post(f"/changes/{id}/confirm").status_code == 409 and "/prove" in client.get(f"/cards/{card}").text
    client.post(f"/changes/{id}/prove")
    process_one(store, FakeRun(actions("要先問你", lookups=[{"run": "uptime", "in": "sample", "why": "驗證"}])), now())
    assert store.requests(card) and client.post(f"/changes/{id}/confirm").status_code == 409


def test_two_do_not_wait_for_each_other(store):
    _, a = live(store)
    _, b = ready(store, "按鈕")
    tried(store, b)
    changes.keep(store, b, "c1")
    changes.again(store, a, "再快一點")
    job = changes.take(store)
    assert (job["id"], job["do"]) == (b, "keeping")
    changes.finish(store, b, {"state": "live"})
    changes.finish(store, changes.take(store)["id"], READY | ABILITY | {"commit": "c2"})
    changes.keep(store, a, "c2", approved=True)
    job = changes.take(store)
    assert (job["id"], job["do"]) == (a, "keeping")


@pytest.mark.parametrize("how", ["failed", "cut off"])
def test_going_back_that_fails_leaves_what_is_live_as_it_was(store, client, how):
    card, id = live(store)
    changes.again(store, id, "字大一點")
    changes.take(store)
    changes.finish(store, id, STYLE)
    changes.undo(store, id)
    if how == "failed":
        changes.take(store)
        changes.finish(store, id, {"state": "failed", "error": "改到同一處"})
    else:
        for _ in range(changes.MAX_ATTEMPTS + 1):
            changes.take(store)
    change = store.change(id)
    assert (change.state, change.commit_id, change.guarded) == ("unproven", "c1", ["runner/worker.py"]) and changes.to_prove(store, change)
    assert client.post(f"/changes/{id}/confirm").status_code == 409


def test_no_look_reaches_the_page_where_the_yes_is_given(store, client):
    card, id = ready(store, **ABILITY)
    page = client.get(f"/changes/{id}/approve").text
    assert "style.css" not in page and "<script" not in page and "approve.css" in page
    parts = [GUARDED.fullmatch(f"app/{x}") for x in ("templates/approve.html", "templates/_sheet.html", "static/approve.css")]
    assert all(parts)
    old = says_yes(client, id)
    store.set_change(id, commit_id="c5")  # it followed the newest version while the page was open
    answer = client.post(f"/changes/{id}/keep", data=old)
    assert answer.headers["location"].endswith("/approve?changed=1") and store.change(id).state == "ready"
    assert "請再看一次" in client.get(answer.headers["location"]).text
    assert client.post(f"/changes/{id}/keep", data=says_yes(client, id)).status_code == 303
    assert client.get(f"/changes/{id}/approve").status_code == 303 and client.get("/changes/99/approve").status_code == 404


def test_a_finished_one_can_be_closed_while_it_can_still_go_back(store, client):
    card, id = ready(store, "按鈕")
    tried(store, id)
    close = f'action="/cards/{card}/close"'
    assert close not in client.get(f"/cards/{card}").text  # there is something to decide first
    changes.keep(store, id, "c1")
    changes.finish(store, changes.take(store)["id"], {"state": "live"})
    page = client.get(f"/cards/{card}").text
    assert page.count(close) == 1 and 'aria-label="關閉對話"' in page
    assert client.post(f"/cards/{card}/close").status_code == 303 and store.get_card(card).status == "closed"


def test_an_older_one_can_go_back_after_a_newer_one_did(store, client):
    cards = []
    for about in ("甲", "乙"):
        card, id = ready(store, about)
        tried(store, id)
        changes.keep(store, id, "c1")
        changes.finish(store, changes.take(store)["id"], {"state": "live"})
        cards.append(card)
    changes.undo(store, 2)
    changes.finish(store, changes.take(store)["id"], {"state": "undone", "commit": "c9", "base": "b1"})
    assert client.post("/changes/1/undo").status_code == 303


@pytest.mark.parametrize("at", ["waiting", "busy", "limited"])
def test_what_is_live_can_go_back_while_the_next_one_is_made(store, client, at):
    card, id = live(store)
    changes.again(store, id, "再快一點")
    busy = {}
    if at != "waiting":
        assert changes.take(store)["do"] == "building"
        busy = {id: "building"}
    if at == "limited":
        changes.finish(store, id, {"state": "later"})
        busy = {}
    assert client.post(f"/changes/{id}/undo").status_code == 303
    if busy:
        assert changes.take(store, busy=busy) is None  # that step ends first, and what comes of it is not used
        assert "停下來" in client.get(f"/cards/{card}").text
        changes.finish(store, id, READY | ABILITY | {"commit": "c2"})
    assert store.change(id).state == "undoing" and changes.take(store)["do"] == "undoing"
