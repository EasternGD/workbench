"""What the review found, and what did not get through, is decided as 待決策事項: not with one button."""
import json
from datetime import datetime

import pytest

from app import changes, worker
from app.web import version
from runner import accept
from tests.test_changes import READY, agreed, client, ready, store, tried  # noqa: F401
from tests.test_parallel import take
from tests.fakes import FakeRun

QUICK = {"told": {"looks": False, "fast": 2}, "looks": False, "tests": "", "shots": []}
FOUND = [{"what": "按兩下會送出兩次", "example": "手滑連點，訂單就有兩筆", "how": "app/x.py",
          "options": ["送出後鎖住按鈕", "把快速送出整個拿掉"]},
         {"what": "清單會漏一筆", "how": "app/y.py"}]
FIXED = [changes.LEAVE_IT, changes.TAKE_BACK]


def asked_of(store, card, id, found):  # noqa: F811
    """As a version before this one left it: what a review found is asked. Answering such questions still works."""
    listed = accept.found({"found": [x | {"level": "high"} for x in found]})
    told = [{k: x[k] for k in ("what", "how", "example", "options") if k in x} for x in listed]
    store.set_change(id, unreviewed="", told=store.change(id).told | {"found": told, "audited": True})
    turn = store.add_turn(card, "agent", "上線後的審查找到嚴重問題")
    store.set_status(card, "waiting", actor="system")
    questions = [q | {"found": i} for i, q in enumerate(changes._found_questions(told))]
    changes._ask(store, store.change(id), turn, questions, "found")


def reviewing(store):  # noqa: F811
    card, id = ready(store, **QUICK)
    changes.take(store)
    changes.finish(store, id, {"state": "live", "check": "m1"})
    changes.take(store, base="m1")
    changes.finish(store, id, {"state": "checked"})
    changes.take(store, base="m1")
    return card, id


def reviewed(store):  # noqa: F811
    card, id = reviewing(store)
    asked_of(store, card, id, FOUND)
    return card, id


def pick(client, store, card, *picks, text=""):  # noqa: F811
    data = {f"pick{n}": str(p) for n, p in enumerate(picks)} | {"text": text, "seen": version(store.asks(card)[1])}
    return client.post(f"/cards/{card}/reply", data=data)


def test_each_problem_is_a_question_of_its_own(store, client):  # noqa: F811
    card, id = reviewed(store)
    first, second = store.asks(card)[1]
    assert first["question"] == "按兩下會送出兩次（例如：手滑連點，訂單就有兩筆）"
    assert first["options"] == ["送出後鎖住按鈕", "把快速送出整個拿掉", *FIXED]
    assert len(second["options"]) == 4 and "拿掉" in second["options"][1]  # none were given
    page = client.get(f"/cards/{card}").text
    assert "繼續修" not in page and "其它，請在對話中說明" in page and "data-go" in page
    assert "在上面的待決策事項選一個" in page


def test_all_picked_at_once_goes_on_with_no_agent_in_between(store, client):  # noqa: F811
    card, id = reviewed(store)
    assert pick(client, store, card, 1, 2).status_code == 303  # the second one is left as it is
    assert store.claim_message(datetime.now(changes.TZ)) is None and not store.asks(card)[1]
    job = take(store, base="m1")
    assert job["do"] == "building" and job["id"] != id
    assert "把快速送出整個拿掉" in job["why"] and "app/x.py" in job["why"] and "app/y.py" not in job["why"]


def test_leaving_all_of_it_does_nothing(store, client):  # noqa: F811
    card, id = reviewed(store)
    pick(client, store, card, 2, 2)
    assert not store.asks(card)[1] and not changes.open_change(store, card) and "found" not in store.change(id).told
    assert "繼續修" not in client.get(f"/cards/{card}").text and "先不管" in store.turns(card)[-1].text


def test_taking_it_back_wins(store, client):  # noqa: F811
    card, id = reviewed(store)
    pick(client, store, card, 0, 3)
    assert store.change(id).state == "undoing" and not store.asks(card)[1]


def test_saying_how_in_words_puts_the_block_away(store, client):  # noqa: F811
    card, id = reviewed(store)
    assert "rework" in changes.progress(store, card)
    assert changes.say_how(store, card, "送出後跳出提示就好")
    assert not store.asks(card)[1] and "送出後跳出提示就好" in changes.open_change(store, card).why


def test_a_check_before_trying_that_did_not_pass_is_asked_too(store, client):  # noqa: F811
    card, id = ready(store, told={"looks": True, "failing": "測試沒有全過：\n\n1 failed"}, shots=[])
    [asked] = store.asks(card)[1]
    assert "例如" in asked["question"] and asked["options"][-2:] == FIXED and "拿掉" in " ".join(asked["options"])
    assert "繼續修" not in client.get(f"/cards/{card}").text
    pick(client, store, card, 0)
    job = take(store, base="b9")
    assert job["do"] == "building" and job["wish"].startswith(changes.RETEST) and "1 failed" in job["wish"]


def test_taken_back_with_something_still_to_do_is_asked(store, client):  # noqa: F811
    card, id = ready(store, **QUICK)
    changes.take(store)
    changes.finish(store, id, {"state": "live", "check": "m1"})
    changes.undo(store, id)
    store.set_change(id, next="按鈕大一點")
    take(store, base="m1")
    changes.finish(store, id, {"state": "undone", "commit": "c9", "base": "m2"})
    [asked] = store.asks(card)[1]
    assert asked["options"][-2:] == FIXED and "繼續修" not in client.get(f"/cards/{card}").text
    pick(client, store, card, len(asked["options"]) - 1)
    assert store.change(id).state == "dropping"


def test_what_did_not_get_made_is_asked_without_a_button(store, client):  # noqa: F811
    card = agreed(store)
    id = take(store)["id"]
    changes.finish(store, id, {"state": "failed", "error": "做不出來"})
    [asked] = store.asks(card)[1]
    assert asked["options"] == [*changes.ASK["options"], *FIXED]
    assert "從卡住的地方繼續</button>" not in client.get(f"/cards/{card}").text
    pick(client, store, card, 0)
    assert store.change(id).state == "building" and not store.asks(card)[1]


def test_the_reviewer_is_asked_for_an_example_and_ways(store):  # noqa: F811
    assert "example" in accept.SERIOUS and "options" in accept.SERIOUS and "拿掉" in accept.SERIOUS
    [one] = accept.found({"found": [{"level": "high", "what": "a", "how": "b", "example": "c", "options": ["d", "e"]}]})
    assert one["example"] == "c" and one["options"] == ["d", "e"]


def test_picking_on_the_page_waits_for_the_user_as_the_button_did(store, client):  # noqa: F811
    card, id = ready(store, told={"looks": True, "failing": "測試沒有全過：\n\n1 failed"}, shots=[], files=["app/store.py"])
    pick(client, store, card, 0)
    job = take(store)
    changes.finish(store, job["id"], READY | QUICK | {"commit": "c2"})
    assert store.change(id).state == "ready"


def test_a_card_with_six_choices_can_still_be_asked_about(store, client):  # noqa: F811
    card = agreed(store)
    id = take(store)["id"]
    changes.finish(store, id, {"state": "failed", "error": "x",
                               "ask": [{"question": "怎麼做？", "options": ["甲", "乙", "丙", "丁"]}]})
    assert len(store.asks(card)[1][0]["options"]) == 6
    client.post(f"/cards/{card}/reply", data={"text": "為什麼沒做成？"})
    message = store.claim_message(datetime.now(changes.TZ))
    assert "e. 先不管；f. 退回這項改動" in worker._prompt(store, card, message, False, datetime.now(changes.TZ))


@pytest.mark.parametrize("text", ["", "先鎖按鈕"])
@pytest.mark.parametrize("pick0", [0, 3, "other"])
def test_the_review_questions_go_only_all_at_once(store, client, pick0, text):  # noqa: F811
    card, id = reviewed(store)
    data = {"pick0": str(pick0), "text": text, "seen": version(store.asks(card)[1])}
    refused = client.post(f"/cards/{card}/reply", data=data)
    assert refused.status_code == 409 and "全部選完" in refused.json()["detail"]
    assert len(store.asks(card)[1]) == 2 and store.claim_message(datetime.now(changes.TZ)) is None
    assert store.change(id).state == "live" and not changes.open_change(store, card)
    assert "data-all" in client.get(f"/cards/{card}").text


@pytest.mark.parametrize("picks", [("other", "other"), (0, "other")])
def test_other_with_words_is_for_the_agent_to_answer(store, client, picks):  # noqa: F811
    card, id = reviewed(store)
    pick(client, store, card, *picks, text="這兩個是什麼意思？先不要改")
    assert not changes.open_change(store, card) and store.change(id).told["found"]
    assert "先不要改" in store.claim_message(datetime.now(changes.TZ)).text


def reworks(store, wish="送出後鎖住按鈕", **more):  # noqa: F811
    """The agent in the conversation answers, and says to get going."""
    block = json.dumps({"rework": wish, **more}, ensure_ascii=False)
    assert worker.process_one(store, FakeRun(f"好。\n\n```actions\n{block}\n```"), datetime.now(changes.TZ))


@pytest.mark.parametrize("live", [True, False])
@pytest.mark.parametrize("text,settled", [("另外把標題改成藍色", []), ("第一個鎖住按鈕就好", [1])])
def test_saying_something_else_is_only_a_conversation(store, client, text, settled, live):  # noqa: F811
    card, id = reviewed(store)
    if not live:
        store.set_change(id, state="ready")
    asked = [q["question"] for q in store.asks(card)[1]]
    client.post(f"/cards/{card}/reply", data={"text": text})
    reworks(store, "標題改成藍色", settled=settled)
    assert store.change(id).state == ("live" if live else "ready") and len(store.change(id).told["found"]) == 2
    assert not live or not changes.open_change(store, card)
    assert [q["question"] for q in store.asks(card)[1]] == asked and "不開工" in store.turns(card)[-1].text
    assert "later" not in store.change(id).told
    pick(client, store, card, 0, 0)
    change = changes.open_change(store, card)
    assert "標題" not in (change.wish if change.id == id else change.why)


def test_other_without_a_word_leaves_the_questions(store, client):  # noqa: F811
    card, id = reviewed(store)
    pick(client, store, card, 0, "other")
    assert worker.process_one(store, FakeRun("想怎麼改？"), datetime.now(changes.TZ))
    assert sum(q.get("kind") == "found" for q in store.asks(card)[1]) == 2 and not changes.open_change(store, card)


def test_words_for_every_question_start(store, client):  # noqa: F811
    card, id = reviewed(store)
    client.post(f"/cards/{card}/reply", data={"text": "兩個都照建議修"})
    reworks(store, "兩個都修", settled=[1, 2])
    assert "兩個都修" in changes.open_change(store, card).why and not store.asks(card)[1]


def test_the_agent_is_told_not_to_start_with_questions_left(store, client):  # noqa: F811
    card, id = reviewed(store)
    assert "不要加 rework" in changes.progress(store, card)
    store.set_change(id, state="ready")
    assert "不要加 rework" in changes.progress(store, card)


ONE = {"what": "重新整理後草稿不見", "how": "app/z.py", "options": ["送出前一直保留草稿", "拿掉草稿"]}
MINOR = {"what": "名稱超長時會換行", "minor": True}


def live_with(store, found):  # noqa: F811
    card, id = reviewing(store)
    changes.finish(store, -id, {"state": "reviewed", "found": found})
    return card, id


def fixed_and_live(store, base="m1"):  # noqa: F811
    """The next round: made, live, tested, and about to be looked at."""
    job = take(store, base=base)
    changes.finish(store, job["id"], READY | QUICK | {"commit": "c2"})
    assert take(store, base=base)["do"] == "keeping"
    changes.finish(store, job["id"], {"state": "live", "check": "m2"})
    take(store, base="m2")
    changes.finish(store, job["id"], {"state": "checked"})
    return job["id"]


def test_what_is_found_is_put_right_as_suggested_with_nothing_said(store, client):  # noqa: F811
    card, id = reviewing(store)
    said = len(store.turns(card))
    changes.finish(store, -id, {"state": "reviewed", "found": [ONE]})
    assert not store.asks(card)[1] and len(store.turns(card)) == said
    made = changes.open_change(store, card)
    assert "送出前一直保留草稿" in made.why and "拿掉草稿" not in made.why
    assert changes.glance(store, card)[0].startswith("第 2／5 輪")
    fix = fixed_and_live(store)
    assert fix != id and len(store.turns(card)) == said
    job = take(store, base="m2")
    assert job["id"] == -fix and job["due"][0]["what"] == ONE["what"]  # only what was put right is looked at
    changes.finish(store, -fix, {"state": "reviewed", "found": []})
    assert len(store.turns(card)) == said + 1 and "loop" not in store.change(fix).told
    assert f"修了：{ONE['what']}。" in store.turns(card)[-1].text and "還剩：沒有。" in store.turns(card)[-1].text
    assert not changes.open_change(store, card)


def rounds_with(store, one):  # noqa: F811
    card, id = live_with(store, [one])
    ids = [id]
    for _ in range(4):
        ids.append(fixed_and_live(store, base="m2" if len(ids) > 1 else "m1"))
        assert take(store, base="m2")["id"] == -ids[-1]
        changes.finish(store, -ids[-1], {"state": "reviewed", "found": [one]})
    return card, ids


def test_what_is_small_after_five_rounds_stays_live_and_is_listed(store, client):  # noqa: F811
    card, ids = rounds_with(store, ONE | {"harm": False})
    assert not changes.open_change(store, card) and not store.asks(card)[1]
    assert all(store.change(i).state == "live" for i in ids) and ONE["what"] in store.change(ids[-1]).told["known"]
    assert f"還剩：{ONE['what']}。" in store.turns(card)[-1].text


def test_what_loses_data_after_five_rounds_is_all_taken_back(store, client):  # noqa: F811
    card, ids = rounds_with(store, ONE)
    said, undone = len(store.turns(card)), []
    while job := take(store, base="m2"):
        if job["do"] == "undoing":
            undone.append(job["id"])
            changes.finish(store, job["id"], {"state": "undone", "commit": "c9", "base": "m2"})
        else:
            assert job["do"] == "dropping"
            changes.finish(store, job["id"], {"state": "dropped"})
    assert undone == ids[::-1] and [store.change(i).state for i in ids] == ["failed", *["dropped"] * 4]
    assert len(store.turns(card)) == said + 1 and "已退回上一版" in store.turns(card)[-1].text
    assert not store.asks(card)[1] and store.get_card(card).status != "closed"


def test_what_is_rare_is_only_listed_folded(store, client):  # noqa: F811
    card, id = live_with(store, [MINOR])
    assert not store.asks(card)[1] and not changes.open_change(store, card) and "found" not in store.change(id).told
    page = client.get(f"/cards/{card}").text
    assert '<details class="known"><summary>已知的小問題（1）</summary>' in page and MINOR["what"] in page


def test_the_review_is_told_what_to_ask_about():
    assert "弄丟資料" in accept.SERIOUS and "只有一種" in accept.SERIOUS and "原本能用的功能" not in accept.SERIOUS


@pytest.mark.parametrize("state", ["undone", "failed", "ready", "building"])
def test_another_item_on_the_card_is_left_as_it_is(store, client, state):  # noqa: F811
    card, id = reviewing(store)
    other = changes.order(store, 2, "另一項改動", card)  # its own card, then moved here as an older version could leave it
    second = changes.open_change(store, other).id
    store.set_change(second, card_id=card, state=state)
    before = store.change(second)
    changes.finish(store, -id, {"state": "reviewed", "found": [ONE]})
    after = store.change(second)
    assert (after.state, after.wish, after.next, after.told) == (before.state, before.wish, before.next, before.told)
    [made] = [c for c in store.changes() if c.id not in (id, second)]
    assert made.card_id != card and store.get_card(made.card_id).parent == card
    assert made.state == "building" and made.told["loop"]["chain"] == [id] and made.told["loop"]["round"] == 2
    store.set_change(second, state="dropped")  # out of the way of the helper
    assert fixed_and_live(store) == made.id  # and it goes through like any other round


@pytest.mark.parametrize("state", ["building", "ready", "failed", "keeping"])
def test_taking_the_change_back_stops_what_is_putting_it_right(store, client, state):  # noqa: F811
    card, id = live_with(store, [ONE])
    fix = changes.open_change(store, card).id
    store.set_change(fix, state=state, doing="building" if state == "building" else "")
    assert changes.said_undo(store, card, "退回")
    assert store.change(fix).state == "dropping"
    changes.finish(store, fix, READY | QUICK)  # what was under way comes back late: not used
    assert store.change(fix).state == "dropping"
    while job := take(store, base="m2"):
        done = {"state": "undone", "commit": "c9", "base": "m3"} if job["do"] == "undoing" else {"state": "dropped"}
        changes.finish(store, job["id"], done)
    assert store.change(id).state == "undone" and store.change(fix).state == "dropped"


def test_a_fix_that_is_already_going_live_is_taken_back_first(store, client):  # noqa: F811
    card, id = live_with(store, [ONE])
    job = take(store, base="m1")
    fix = job["id"]
    changes.finish(store, fix, READY | QUICK | {"commit": "c2"})
    assert take(store, base="m1")["do"] == "keeping" and changes.may_go_live(store, fix) == "go"
    changes.undo(store, id)
    changes.finish(store, fix, {"state": "live", "check": "m2"})
    assert store.change(fix).state == "undoing" and not store.change(fix).unreviewed
    assert take(store, base="m2")["id"] == fix  # the newer one first, or the older one would not come out cleanly


@pytest.mark.parametrize("under_way", [False, True])
def test_a_fix_that_is_being_taken_back_to_be_made_again_is_not(store, client, under_way):  # noqa: F811
    card, id = live_with(store, [ONE])
    fix = take(store, base="m1")["id"]
    changes.finish(store, fix, READY | QUICK | {"commit": "c2"})
    assert take(store, base="m1")["do"] == "keeping"
    changes.finish(store, fix, {"state": "live", "check": "m2"})
    assert take(store, base="m2")["do"] == "checking"
    changes.finish(store, fix, {"state": "broken", "tests": "FAILED tests/test_x.py::test_y"})
    if under_way:
        assert take(store, base="m2")["id"] == fix
    assert changes.said_undo(store, card, "退回")
    done = {"state": "undone", "commit": "c9", "base": "m3"}
    if under_way:
        changes.finish(store, fix, done)
    while job := take(store, base="m2"):
        assert job["do"] == "undoing"
        changes.finish(store, job["id"], done)
    assert [(c.id, c.state) for c in store.changes()] == [(id, "undone"), (fix, "undone")]
    assert "loop" not in store.change(fix).told


def test_taking_it_back_ends_the_rounds_of_a_fix_that_is_live(store, client):  # noqa: F811
    card, id = live_with(store, [ONE])
    fix = fixed_and_live(store)
    changes.undo(store, id)
    changes.finish(store, -fix, {"state": "reviewed", "found": [ONE]})
    assert [c.id for c in store.changes()] == [id, fix] and "loop" not in store.change(fix).told
