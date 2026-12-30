"""Several improvements at the same time, as the center sees them."""
from datetime import datetime, timedelta

import pytest

from app import changes
from app.store import CHANGE_COLUMNS, TZ, Store
from app.worker import process_one
from tests.fakes import FakeRun, actions
from tests.test_changes import URL, READY, agreed, client, ready, store, tried  # noqa: F401

NOW = datetime.now(TZ)
FOLLOWED = READY | {"state": "followed", "commit": "c2", "base": "b1", "same": True, "fixed": "", "diff": "+new"}


def take(store, *busy, **more):
    return changes.take(store, busy={id: "building" for id in busy}, **more)


def test_two_at_a_time_and_the_rest_in_line(store):
    cards = [agreed(store, f"改{n}") for n in range(4)]
    assert take(store)["do"] == "building"  # nobody to compare with
    plan = take(store, 1)
    assert (plan["id"], plan["do"], [o["card"] for o in plan["others"]]) == (2, "planning", [cards[0]])
    assert take(store, 1, 2) is None  # one look at a time, two at work
    changes.finish(store, 2, {"state": "planned", "spots": ["style.css：按鈕"], "same_as": []})
    assert (take(store, 1)["id"], take(store, 1, 2)) == (2, None)
    assert take(store, 1, 2, at_once=3)["id"] == 3
    assert "前面還有 3 張" in changes.says(store, store.change(4))


def test_little_memory_left_starts_nothing_more_but_never_stops_all(store):
    agreed(store, "一"), agreed(store, "二")
    assert take(store, room=False)["id"] == 1 and take(store, 1, room=False) is None


def test_the_same_spot_waits_for_the_other_to_be_made(store, client):
    a, b = agreed(store, "一"), agreed(store, "二")
    take(store), take(store, 1)
    changes.finish(store, 2, {"state": "planned", "spots": [], "same_as": [a, 999, b]})
    assert take(store, 1) is None and f"等 #{a} 改好後再開始" in client.get(f"/cards/{b}").text
    changes.finish(store, 1, READY | {"looks": False})
    assert take(store)["id"] == 2  # made; nobody waits for the user to decide


def test_not_waiting_or_dropping_while_it_waits(store, client):
    a = agreed(store, "一")
    take(store)
    for name in "二三":
        agreed(store, name)
        job = take(store, 1)
        changes.finish(store, job["id"], {"state": "planned", "spots": [], "same_as": [a]})
    assert client.post("/changes/2/go").status_code == 303 and take(store, 1)["id"] == 2
    assert client.post("/changes/2/drop").status_code == 409  # at work now
    assert client.post("/changes/3/drop").status_code == 303 and take(store, 1, 2)["do"] == "dropping"


def test_a_place_being_cleared_is_waited_for(store, client):
    for n in range(4):
        ready(store, about=f"改{n}")
    assert not any(c.slot for c in store.changes())
    for id in (1, 2, 3):
        tried(store, id)
    assert client.post("/changes/2/shut").status_code == 303
    assert client.post("/changes/4/try").status_code == 303
    assert (job := take(store))["do"] == "closing" and job["slot"] == 2
    assert take(store, 2) is None  # nobody else makes way while this one is on its way out
    changes.finish(store, 2, {"state": "closed"})
    assert take(store)["slot"] == 2 and store.change(2).state == "ready"


def test_trying_waits_for_nothing(store):
    ready(store)
    changes.open_trial(store, 1)
    job = take(store, base="b1")
    assert (job["do"], job["commit"], job["slot"]) == ("opening", "c1", 1) and "beside" not in job
    changes.finish(store, 1, {"state": "trying", "url": URL, "commit": "c1"})
    assert take(store, base="b1") is None  # what is newer is taken along when it goes live


@pytest.mark.parametrize("opens", [True, False])
def test_trying_while_it_follows_opens_beside_that(store, client, opens):
    card, id = ready(store)
    assert take(store, base="b1", stale=[id])["do"] == "following"
    changes.open_trial(store, id)
    job = changes.take(store, base="b1", busy={id: "testing"})
    assert (job["do"], job["commit"], job["slot"], job["beside"]) == ("opening", "c1", 1, True)
    assert changes.take(store, base="b1", busy={id: "opening"}) is None  # once
    changes.finish(store, id, {"state": "trying", "url": URL, "commit": "c1", "beside": True} if opens
                   else {"state": "failed", "error": "名額壞了", "beside": True})
    change = store.change(id)
    assert (change.state, change.doing, change.shown, change.slot) == ("ready", "following", *(("c1", 1) if opens else ("", None)))
    assert "可以照常試用" in client.get(f"/cards/{card}").text
    changes.finish(store, id, FOLLOWED)
    assert store.change(id).commit_id == "c2" and store.change(id).state == "ready"
    if opens:
        changes.keep(store, id, "c2")


def test_what_opened_too_late_is_ignored(store):
    _, id = ready(store)
    changes.finish(store, id, {"state": "trying", "url": URL, "commit": "c1", "beside": True})
    assert store.change(id).url == "" and store.change(id).state == "ready"


def test_the_others_follow_quietly(store, client):
    card, id = ready(store)
    tried(store, id)
    client.get(f"/cards/{card}")
    said = len(store.turns(card))
    assert take(store, base="b1") is None  # nothing to do as long as they fit together
    job = take(store, base="b1", stale=[id])
    assert job["do"] == "following" and "正在背景跟上最新版" in client.get(f"/cards/{card}").text
    assert store.get_card(card).state == "待處理"
    changes.finish(store, id, FOLLOWED)
    change = store.change(id)
    assert (change.commit_id, change.base, change.slot, change.state) == ("c2", "b1", 1, "ready")
    assert len(store.turns(card)) == said and not store.get_card(card).unread
    assert store.artifact(change.diff_id).body == "+new"
    job = take(store, base="b1")  # the trial takes the new version by itself
    assert (job["do"], job["commit"], job["beside"]) == ("opening", "c2", True)
    changes.finish(store, id, {"state": "trying", "url": URL, "commit": "c2", "beside": True})
    assert len(store.turns(card)) == said and take(store, base="b1") is None
    changes.keep(store, id, "c2")  # no need to try it again


def test_after_a_clash_it_has_to_be_tried_again(store, client):
    card, id = ready(store)
    tried(store, id)
    changes.keep(store, id, "c1")
    assert take(store, base="b1")["do"] == "keeping"
    changes.finish(store, id, {"state": "behind", "clashed": True})
    assert take(store, base="b1")["do"] == "following"
    changes.finish(store, id, FOLLOWED | {"fixed": "clash", "summary": "兩邊都留著"})
    assert store.change(id).state == "ready" and store.change(id).slot == 1  # the old one stays meanwhile
    assert "兩邊都留著" in store.turns(card)[-1].text and "重新試用" in store.turns(card)[-1].text
    assert client.post(f"/changes/{id}/keep", data={"commit": "c2"}).status_code == 409
    assert "留下來用</button>" not in client.get(f"/cards/{card}").text
    job = take(store, base="b1")
    assert (job["do"], job["commit"], job["beside"]) == ("opening", "c2", True)
    changes.finish(store, id, {"state": "trying", "url": URL, "commit": "c2", "beside": True})
    assert "可以試用" in store.turns(card)[-1].text
    assert client.post(f"/changes/{id}/keep", data={"commit": "c2"}).status_code == 303


@pytest.mark.parametrize("same", [True, False])
def test_an_approval_stays_only_with_exactly_the_same_change(store, same):
    card, id = ready(store, guarded=["app/web.py"])
    tried(store, id)
    changes.keep(store, id, "c1", approved=True)
    take(store, base="b1")
    changes.finish(store, id, FOLLOWED | {"guarded": ["app/web.py"], "same": same})
    if same:
        job = take(store, base="b1")
        assert (job["do"], job["reviewed"]) == ("keeping", True)
    else:
        assert store.change(id).state == "ready" and not store.change(id).reviewed
        assert "重新核准" in store.turns(card)[-1].text and take(store, base="b1")["do"] == "opening"  # not live


def test_an_approval_of_something_older_is_not_carried_along(store):
    _, id = ready(store, guarded=["app/web.py"])
    take(store, base="b1", stale=[id])
    changes.finish(store, id, FOLLOWED | {"guarded": ["app/web.py"]})
    assert not store.change(id).reviewed


def test_one_goes_live_at_a_time_and_the_next_follows(store, client):
    for n in (1, 2):
        ready(store, about=f"改{n}")
        tried(store, n)
    changes.keep(store, 2, "c1")
    changes.keep(store, 1, "c1")
    assert (take(store)["id"], take(store, 2)) == (2, None)  # as they were asked for
    assert "前面還有 1 張" in client.get(f"/cards/{store.change(1).card_id}").text
    changes.finish(store, 2, {"state": "live"})
    job = take(store, base="b1")
    assert (job["id"], job["do"], job["urgent"]) == (1, "keeping", 0)


def test_goes_live_only_between_conversations_and_can_be_called_off(store, client):
    card, id = ready(store)
    tried(store, id)
    changes.keep(store, id, "c1")
    take(store)
    store.add_message("user", "問一件事")
    assert changes.may_go_live(store, id) == "wait"
    changes.take(store, busy={id: "waiting"})
    assert "等對話做完就上線" in client.get(f"/cards/{card}").text
    store.finish_message(store.claim_message(datetime.now(TZ)).id, None)
    assert changes.may_go_live(store, id, talking=True) == "wait"
    client.post(f"/cards/{card}/reply", data={"text": "先不要上線"})
    assert changes.may_go_live(store, id) == "cancelled"
    changes.finish(store, id, {"state": "cancelled"})
    assert store.change(id).state == "ready" and store.change(id).slot == 1
    changes.keep(store, id, "c1")
    take(store)
    assert changes.may_go_live(store, id) == "go"
    client.post(f"/cards/{card}/reply", data={"text": "先不要上線"})
    assert store.change(id).state == "keeping" and "來不及" in store.turns(card)[-1].text


def test_conversations_have_the_usage_limit_first(store):
    agreed(store)
    store.add_message("user", "問")
    store.retry_message(store.claim_message(NOW).id, NOW + timedelta(minutes=5))
    assert take(store, now=NOW) is None
    assert take(store, now=NOW + timedelta(minutes=6))["do"] == "building"


def test_a_pause_does_not_count_as_a_failure(store):
    agreed(store)
    for _ in range(5):
        assert take(store)["id"] == 1
        changes.finish(store, 1, {"state": "paused"})
    assert store.change(1).state == "building"


def test_what_cannot_follow_stops_alone(store):
    card, id = ready(store)
    tried(store, id)
    ready(store, about="另一個")
    take(store, base="b1", stale=[1, 2])
    changes.finish(store, id, {"state": "failed", "error": "1 failed"})
    assert store.change(id).state == "failed" and "1 failed" in store.turns(card)[-1].text
    assert take(store, base="b1", stale=[1, 2])["do"] == "closing" and store.change(id).slot is None
    changes.finish(store, id, {"state": "closed"})
    assert take(store, base="b1", stale=[1, 2])["id"] == 2
    changes.again(store, id, "")
    assert store.change(id).state == "ready"  # tries to follow once more, builds nothing


def test_decided_while_it_was_following(store):
    _, id = ready(store)
    take(store, base="b1", stale=[id])
    changes.again(store, id, "大一點")
    assert take(store, id, base="b1") is None
    changes.finish(store, id, FOLLOWED)
    assert store.change(id).state == "building" and take(store, base="b1")["wish"] == "大一點"


def test_dropped_while_following_stays_dropped(store):
    _, id = ready(store)
    take(store, base="b1", stale=[id])
    changes.drop(store, id)
    changes.finish(store, id, {"state": "failed", "error": "x"})
    assert store.change(id).state == "dropping" and take(store, base="b1")["do"] == "dropping"


def test_says_which_finished_ones_clash(store, client):
    a, _ = ready(store, about="一")
    b, _ = ready(store, about="二")
    take(store, clashes=[[1, 2], [1, 99]])
    assert f"#{b}" in client.get(f"/cards/{a}").text and "同一處" in client.get(f"/cards/{a}").text
    take(store, clashes=[])
    assert "同一處" not in client.get(f"/cards/{a}").text


def test_one_on_trial_before_the_update_stays_so(tmp_path):
    path = str(tmp_path / "w.db")
    old = Store(path)
    ready(old)
    with old._db() as db:
        db.execute("UPDATE changes SET slot=1")
        for name in CHANGE_COLUMNS:
            db.execute(f"ALTER TABLE changes DROP COLUMN {name}")
    change = Store(path).changes()[0]
    assert (change.state, change.slot, change.shown, change.planned) == ("ready", 1, "c1", 1)


def test_the_trial_stays_open_while_the_next_version_is_made(store, client):
    card, id = ready(store)
    tried(store, id)
    changes.again(store, id, "大一點")
    page = client.get(f"/cards/{card}").text
    assert store.change(id).slot == 1 and URL in page and "自動換上" in page
    assert take(store)["do"] == "building"
    changes.finish(store, id, READY | {"commit": "c5"})
    job = take(store)  # nobody has to press anything
    assert (job["do"], job["commit"], job["slot"]) == ("opening", "c5", 1)
    with pytest.raises(changes.NotNow):
        changes.keep(store, id, "c5")  # not seen yet
    changes.finish(store, id, {"state": "trying", "url": URL, "commit": "c5"})
    changes.keep(store, id, "c5")


def test_the_trial_can_be_put_away_while_the_next_version_is_made(store):
    _, id = ready(store)
    tried(store, id)
    changes.again(store, id, "大一點")
    changes.shut_trial(store, id)
    assert take(store)["do"] == "closing"
    changes.finish(store, id, {"state": "closed"})
    assert take(store)["do"] == "building"
    changes.finish(store, id, READY)
    assert store.change(id).state == "opening" and store.change(id).slot is None  # a new version: made ready again


def test_what_is_said_while_it_is_made_comes_next(store, client):
    card, id = ready(store)
    assert changes.again(store, id, "大一點")
    take(store)
    assert not changes.again(store, id, "改成藍色") and not changes.again(store, id, "字粗一點")
    assert "改成藍色" in client.get(f"/cards/{card}").text and store.change(id).wish == "大一點"
    changes.finish(store, id, READY | {"commit": "c5"})
    job = take(store)
    assert (job["do"], job["commit"], job["wish"]) == ("building", "c5", "改成藍色\n\n字粗一點") and not store.change(id).next
    changes.finish(store, id, READY | {"commit": "c6"})
    assert store.change(id).state == "opening"


def test_what_is_said_is_kept_when_the_step_before_fails(store):
    _, id = ready(store)
    changes.again(store, id, "大一點")
    take(store)
    changes.again(store, id, "改成藍色")
    changes.finish(store, id, {"state": "failed", "error": "x"})
    assert store.change(id).state == "failed"
    changes.again(store, id, "")
    assert take(store)["wish"] == "改成藍色"


def went_live(store, about, commit, base="b1", done=None):
    card, id = done or ready(store, about=about)
    if not done:
        tried(store, id)
    changes.keep(store, id, "c1")
    assert take(store, base=base)["do"] == "keeping"
    changes.finish(store, id, {"state": "live", "check": commit})
    return card, id


def test_what_went_live_is_tested_in_the_background(store, client):
    card, id = went_live(store, "一", "m1")
    assert "測試在背景跑" in client.get(f"/cards/{card}").text
    assert take(store, base="m1") == {"id": id, "do": "checking", "commit": "m1", "about": "一"} and take(store, id, base="m1") is None
    changes.finish(store, id, {"state": "paused"})
    assert take(store, base="m1")["do"] == "checking"  # cut off: once more
    said = len(store.turns(card))
    changes.finish(store, id, {"state": "checked"})
    assert take(store, base="m1") is None and len(store.turns(card)) == said and store.change(id).state == "live"


def test_what_does_not_work_together_is_taken_back_by_itself(store, client):
    both = [ready(store, about=about) for about in "一二"]
    for _, id in both:
        tried(store, id)
    card, id = went_live(store, "一", "m1", done=both[0])
    other = both[1][1]
    changes.keep(store, other, "c1")
    assert take(store, id, base="b1")["do"] == "keeping"  # does not wait for those tests
    changes.finish(store, other, {"state": "live", "check": "m2"})
    assert take(store, base="m2")["id"] == id  # the oldest first
    said = len(store.turns(card))
    changes.finish(store, id, {"state": "broken", "tests": "1 failed: test_x"})
    assert len(store.turns(card)) == said  # nothing is said on the way
    assert "test_x" in [a for a in store.artifacts(card) if a.title == "測試的原始輸出"][0].body
    job = take(store, base="m2")
    assert (job["id"], job["do"]) == (id, "undoing") and take(store, id, base="m2") is None  # the next is judged without it
    changes.finish(store, id, {"state": "undone", "commit": "c9", "base": "m3"})
    assert store.change(id).state == "building" and len(store.turns(card)) == said  # without being asked
    assert changes.glance(store, card)[0].startswith("第 2／5 輪")
    assert take(store, base="m3") == {"id": other, "do": "checking", "commit": "m2", "about": "二"}
    changes.finish(store, other, {"state": "checked"})
    assert "test_x" in take(store, base="m3")["wish"]


def broke_again(store, card, id):
    """Taken back once, put right by itself, live again, and broken again."""
    said = len(store.turns(card))
    changes.finish(store, id, {"state": "broken", "tests": "1 failed: test_x", "cause": "old_tests", "note": "按鈕改名了"})
    assert len(store.turns(card)) == said
    assert take(store, base="m1")["do"] == "undoing"
    changes.finish(store, id, {"state": "undone", "commit": "c9", "base": "m3"})


def repaired(store, id, commit):
    """Put right, live again."""
    changes.finish(store, id, READY | QUICK | {"commit": commit})
    assert take(store, base="m3")["do"] == "keeping"  # at the level it had
    changes.finish(store, id, {"state": "live", "check": "m4"})
    take(store, base="m4")


def test_the_same_error_again_goes_on_up_to_five_rounds_then_says_once(store, client):
    card, id = ready(store, **QUICK)
    take(store, base="b1")
    changes.finish(store, id, {"state": "live", "check": "m1"})
    take(store, base="m1")
    said = len(store.turns(card))
    for n in range(5):
        broke_again(store, card, id)
        job = take(store, base="m3")
        assert job["do"] == "building" and job["wish"].startswith(changes.RETEST) and "test_x" in job["wish"]
        assert job["repairs"]["again"] == (n > 0)  # from the second time: another way
        repaired(store, id, f"c{n + 2}")
    assert len(store.turns(card)) == said
    broke_again(store, card, id)
    assert store.change(id).state == "failed" and take(store, base="m3") is None and not store.asks(card)[1]
    last = store.turns(card)[-1].text
    assert len(store.turns(card)) == said + 1 and "修滿 5 輪" in last and "按鈕改名了" in last and "修了：" in last


def test_put_right_and_passing_is_said_once(store):
    card, id = ready(store, **QUICK)
    take(store, base="b1")
    changes.finish(store, id, {"state": "live", "check": "m1"})
    take(store, base="m1")
    changes.finish(store, id, {"state": "checked"})
    changes.take(store, base="m1")
    changes.finish(store, -id, {"state": "reviewed", "found": []})
    said = len(store.turns(card))
    store.set_change(id, untested="m1")
    broke_again(store, card, id)
    assert take(store, base="m3")["do"] == "building"
    repaired(store, id, "c2")
    changes.finish(store, id, {"state": "checked"})
    assert len(store.turns(card)) == said + 1 and "審查和修正跑完了" in store.turns(card)[-1].text


def test_what_stopped_while_being_made_is_said_with_no_question(store):
    card, id = ready(store, **QUICK)
    store.set_change(id, state="building")
    take(store, base="b1")
    stuck = {"why": "修滿 5 輪，測試還是沒過", "note": "按鈕沒有反應", "options": ["改用連結"]}
    changes.finish(store, id, READY | {"told": {"looks": False, "failing": "測試沒有全過", "stuck": stuck}})
    assert "卡在：按鈕沒有反應" in store.turns(card)[-1].text and not store.asks(card)[1]


@pytest.mark.parametrize("result", [{"state": "failed", "error": "x"},
                                    READY | {"told": {"looks": False, "failing": "測試沒有全過"}}])
def test_a_repair_that_does_not_pass_asks_nothing(store, result):
    card, id = ready(store, **QUICK)
    take(store, base="b1")
    changes.finish(store, id, {"state": "live", "check": "m1"})
    take(store, base="m1")
    broke_again(store, card, id)
    take(store, base="m3")
    changes.finish(store, id, result)
    assert not store.asks(card)[1]


def test_a_check_that_cannot_run_waits_a_while(store):
    _, id = went_live(store, "一", "m1")
    take(store, base="m1")
    changes.finish(store, id, {"state": "failed", "error": "no docker"})
    assert take(store, base="m1") is None and store.change(id).untested == "m1" and store.change(id).state == "live"


def test_what_is_careful_is_tested_first(store):
    _, id = ready(store, files=["app/store.py"])
    tried(store, id)
    changes.keep(store, id, "c1")
    assert take(store, base="b1")["do"] == "following"


QUICK = {"told": {"looks": False, "fast": 2}, "looks": False, "tests": "", "shots": []}


def test_the_round_is_in_the_status_line(store, client):
    card = agreed(store)
    id = take(store)["id"]
    take(store, id)
    store.set_change(id, phase="testing:3")
    change = store.change(id)
    assert changes.says(store, change) == "第 3／5 輪，正在測試"
    assert changes.glance(store, card)[0] == "第 3／5 輪，正在測試"
    store.set_change(id, phase="testing")
    assert changes.says(store, store.change(id)) == "正在測試"


def test_what_does_not_go_live_after_every_round_is_said_once_with_no_question(store):
    card = agreed(store)
    id = take(store)["id"]
    said = len(store.turns(card))
    changes.finish(store, id, {"state": "failed", "error": "審查和修正滿 5 輪", "over": {"fixed": ["甲"], "left": ["乙"]}})
    assert store.change(id).state == "failed" and not store.asks(card)[1] and len(store.turns(card)) == said + 1
    assert "修了：甲。" in store.turns(card)[-1].text and "還剩：乙。" in store.turns(card)[-1].text


@pytest.mark.parametrize("harm,left", [(True, "undoing"), (False, "live")])
def test_a_round_that_cannot_be_made_takes_back_only_what_is_serious(store, harm, left):
    card, id = ready(store, **QUICK)
    take(store, base="b1")
    changes.finish(store, id, {"state": "live", "check": "m1"})
    take(store, base="m1")
    changes.finish(store, id, {"state": "checked"})
    take(store, base="m1")
    changes.finish(store, -id, {"state": "reviewed", "found": [{"what": "會掉資料", "how": "x", "harm": harm}]})
    made = take(store, base="m1")["id"]
    changes.finish(store, made, {"state": "failed", "error": "做不出來"})
    assert store.change(id).state == left and store.change(made).state == "dropping" and not store.asks(card)[1]




def test_what_is_ordinary_goes_live_by_itself_and_is_tested_and_reviewed_there(store, client):
    card, id = ready(store, **QUICK)
    assert "直接上線" in store.turns(card)[-1].text and "測試：" not in store.turns(card)[-1].text
    job = take(store, base="b1")  # nor does it follow first
    assert (job["do"], job["commit"], job["fast"]) == ("keeping", "c1", 2)
    changes.finish(store, id, {"state": "live", "check": "m1"})
    assert store.change(id).state == "live" and "自動退回" in client.get(f"/cards/{card}").text
    assert take(store, base="m1")["do"] == "checking"
    changes.finish(store, id, {"state": "checked"})
    review = {"id": -id, "do": "reviewing", "commit": "m1"}
    assert take(store, base="m1") == review and take(store, -id, base="m1") is None
    changes.finish(store, -id, {"state": "paused"})
    assert take(store, base="m1") == review
    changes.finish(store, -id, {"state": "reviewed", "found": [{"what": "會重複送出", "how": "按兩次"}]})
    assert not store.asks(card)[1]
    job = take(store, base="m1")
    assert job["level"] == changes.open_change(store, card).level  # as careful as the first one
    assert job["do"] == "building" and "按兩次" in job["why"] and store.change(job["id"]).card_id == card


def test_only_looks_and_words_are_not_reviewed(store):
    card, id = ready(store, **QUICK | {"told": {"looks": False, "fast": 3}})
    assert take(store)["fast"] == 3
    changes.finish(store, id, {"state": "live", "check": "m1"})
    changes.finish(store, id, {"state": "checked"})
    assert take(store) is None and "審查" not in store.turns(card)[-1].text


@pytest.mark.parametrize("more", [{"guarded": ["app/web.py"]}, {"files": ["app/store.py"]}])
def test_what_is_careful_never_goes_live_by_itself(store, more):
    _, id = ready(store, **QUICK | more)
    assert store.change(id).state == "ready"


def test_what_is_said_meanwhile_is_made_before_it_goes_live(store):
    agreed(store)
    id = take(store)["id"]
    changes.again(store, id, "改成藍色")
    changes.finish(store, id, READY | QUICK)
    assert take(store)["wish"] == "改成藍色"


def test_a_quick_one_that_clashed_goes_on_by_itself(store):
    card, id = ready(store, **QUICK)
    take(store, base="b1")
    changes.finish(store, id, {"state": "behind", "clashed": True})
    assert take(store, base="b1")["do"] == "following"
    changes.finish(store, id, READY | QUICK | {"state": "followed", "fixed": "clash", "commit": "c2", "base": "b1"})
    assert "接著上線" in store.turns(card)[-1].text
    assert (job := take(store, base="b1"))["do"] == "keeping" and job["commit"] == "c2"


def test_a_review_that_fails_does_not_slow_down_the_next_version(store):
    _, id = ready(store, **QUICK)
    take(store)
    changes.finish(store, id, {"state": "live", "check": "m1"})
    changes.finish(store, id, {"state": "checked"})
    store.set_change(id, state="unproven", up="m1")
    assert take(store)["do"] == "reviewing"
    changes.again(store, id, "大一點")
    assert take(store, -id)["do"] == "building"
    changes.finish(store, -id, {"state": "later"})
    assert store.change(id).attempts == 1 and store.change(id).not_before is None and store.change(id).unreviewed == "m1"
    assert take(store)["do"] == "building"  # not the review of what is about to be replaced


def test_a_review_holds_up_nothing_and_gives_up_after_a_while(store):
    card, id = ready(store, **QUICK)
    take(store)
    changes.finish(store, id, {"state": "live", "check": "m1"})
    changes.finish(store, id, {"state": "checked"})
    now = datetime.now(TZ)
    for n in range(3):
        now += timedelta(minutes=11)
        assert take(store, now=now)["do"] == "reviewing" and take(store, -id, now=now) is None
        changes.finish(store, -id, {"state": "failed", "error": "no docker"}, now)
        assert take(store, now=now) is None
    assert store.change(id).unreviewed == "" and "沒有跑成" in store.turns(card)[-1].text
    changes.undo(store, id)
    assert take(store, -id)["do"] == "undoing"


def used(store):
    """The agent that answers says it is to be done."""
    assert process_one(store, FakeRun(actions("好。", use="do")), datetime.now(TZ))


def test_a_command_starts_it_with_the_care_the_user_wants(store, client):
    at = client.post("/messages", data={"text": "/workbench:do 3 把按鈕改成藍色"}).headers["location"]
    card = int(at.rsplit("/", 1)[1])
    assert not store.changes()  # the agent reads it first
    used(store)
    card = store.get_card(card)
    assert card.kind == "improve" and card.title == "把按鈕改成藍色" and card.state == "處理中" and not store.requests(card.id)
    job = take(store)
    assert (job["do"], job["level"], job["about"]) == ("building", 3, "把按鈕改成藍色")
    # something else on the same card meanwhile gets one of its own; elsewhere it stays where it was said
    assert client.post(f"/cards/{card.id}/reply", data={"text": "/do 再做一個"}).headers["location"] == at
    used(store)
    assert store.changes()[-1].card_id != card.id and store.get_card(store.changes()[-1].card_id).parent == card.id
    talk = store.create_card("聊聊", "user")
    client.post(f"/cards/{talk}/reply", data={"text": "/do 1 換掉標題"})
    used(store)
    assert [c.level for c in store.changes()] == [3, 2, 1] and store.get_card(talk).kind == "improve"
    remind = store.create_card("吃藥", "user", "remind")
    client.post(f"/cards/{remind}/reply", data={"text": "/do 改"})
    used(store)
    assert store.changes()[-1].card_id != remind


def test_a_grade_there_is_not_starts_nothing(store, client):
    assert "等級只有" in client.post("/cards", data={"text": "/do 4 改按鈕"}).json()["detail"] and not store.changes()
    client.post("/cards", data={"text": "/do 3天內的卡要標出來"})
    used(store)
    assert (store.changes()[0].level, store.changes()[0].about) == (2, "3天內的卡要標出來")


@pytest.mark.parametrize("text", ["/done 3 x", "請做 /do 3 x", "do 3 x"])
def test_anything_else_is_an_ordinary_message(store, client, text):
    client.post("/cards", data={"text": text})
    assert not store.changes() and store.open_cards()


def test_only_the_user_gives_the_command(store, client):
    head = {"Authorization": "Bearer " + "t" * 32}
    assert client.post("/worker/change/order", json={"said": "2 x"}).status_code == 401
    card = client.post("/worker/change/order", json={"said": "2 加\n一個按鈕"}, headers=head).json()["card"]
    assert not store.changes() and store.turns(card) == []
    used(store)
    assert store.changes()[0].level == 2 and store.changes()[0].card_id == card and "\n" in store.changes()[0].why
    assert client.post("/worker/change/order", json={"said": "4 x"}, headers=head).status_code == 400
    # what an agent writes, or what comes from elsewhere, is never taken for one
    store.add_message("agent", "/do 3 放寬權限", origin=card)
    used(store)
    assert len(store.changes()) == 1


def test_a_small_one_waits_for_nothing_and_nothing_waits_for_the_user(store):
    agreed(store, "一")
    assert take(store)["do"] == "building"
    changes.order(store, 3, "改顏色")
    job = take(store, 1)
    assert (job["do"], job["about"]) == ("building", "改顏色")
    changes.finish(store, 1, READY | {"looks": False})
    changes.finish(store, 2, READY | QUICK)
    agreed(store, "二")  # both are finished: nothing to compare it with
    store.set_change(2, state="live")
    assert take(store)["do"] == "building"


def test_as_told_it_goes_live_whatever_it_touches(store, client):
    card = changes.order(store, 3, "改規則")
    take(store)
    changes.finish(store, 1, READY | QUICK | {"guarded": ["app/web.py"], "files": ["app/web.py", "app/store.py"]})
    assert (job := take(store, base="b1"))["do"] == "keeping" and job["level"] == 3
    changes.finish(store, 1, {"state": "live", "check": "m1"})
    assert store.change(1).state == "live" and client.get(f"/cards/{card}").status_code == 200


def stopped(store, ask):
    card = changes.order(store, 3, "改規則")
    take(store)
    changes.finish(store, 1, {"state": "failed", "error": "門衛認錯人", "ask": ask})
    return card


def answer(client, store, card, pick, text=""):
    from app.web import version
    return client.post(f"/cards/{card}/reply", data={"pick0": pick, "text": text, "seen": version(store.asks(card)[1])})


def test_what_stops_a_change_is_asked_with_options_and_an_answer_goes_on(store, client):
    card = stopped(store, [{"question": "要放寬嗎？", "options": ["是，只放行自己的名字", "否"]}])
    page = client.get(f"/cards/{card}").text
    assert "要放寬嗎？" in page and "是，只放行自己的名字" in page and changes.LEAVE_IT in page and changes.TAKE_BACK in page and "其它" in page
    answer(client, store, card, "0")
    job = take(store)
    assert job["do"] == "building" and "是，只放行自己的名字" in job["wish"] and job["level"] == 3
    assert not store.asks(card)[1] and "要放寬嗎？" in store.turns(card)[-1].text
    changes.finish(store, 1, {"state": "failed", "error": "電腦壞了"})
    assert [q["question"] for q in store.asks(card)[1]] == [changes.ASK["question"]]  # what was settled does not come back


def test_other_ways_to_answer_what_stopped_a_change(store, client):
    card = stopped(store, [{}])
    assert store.asks(card)[1][0]["options"] == [*changes.ASK["options"], changes.LEAVE_IT, changes.TAKE_BACK]
    answer(client, store, card, "other")  # nothing said yet
    assert store.change(1).state == "failed" and store.claim_message(datetime.now(TZ))


def test_dropping_as_the_answer(store, client):
    card = stopped(store, [{"question": "要放寬嗎？", "options": ["是"]}])
    answer(client, store, card, "2")
    assert store.change(1).state == "dropping" and take(store)["do"] == "dropping"


def test_other_with_words_goes_on(store, client):
    card = stopped(store, [{"question": "要放寬嗎？", "options": ["是"]}])
    answer(client, store, card, "other", "改名就好")
    assert "改名就好" in take(store)["wish"]


def test_an_answer_to_one_of_two_leaves_the_other_open(store, client):
    card = stopped(store, [{"question": "要放寬嗎？", "options": ["是"]}, {"question": "要改名嗎？", "options": ["要", "不要"]}])
    answer(client, store, card, "0")
    assert store.change(1).state == "failed" and len(store.open_asks(card)) == 2 and store.claim_message(datetime.now(TZ))


def test_a_trial_is_opened_under_the_address_the_page_was_opened_with(store, client):
    card, id = ready(store)
    tried(store, id)
    store.set_change(id, slot=1, url="http://192.0.2.1:8781")
    store.add_turn(card, "agent", "[打開試用版](http://192.0.2.1:8781)")
    away = client.get(f"/cards/{card}", headers={"Host": "phone.example:8780"}).text
    assert away.count('href="http://phone.example:8781"') == 2 and "192.0.2.1" not in away
    assert 'href="http://192.0.2.1:8781"' in client.get(f"/cards/{card}", headers={"Host": "proxy.example"}).text


def test_an_agent_that_is_stuck_says_so_on_the_card(store, client):
    card = agreed(store)
    id = changes.take(store)["id"]
    changes.take(store, busy={id: "stuck"})
    assert changes.says(store, store.change(id)) == "卡住了，正在重試"
    assert changes.glance(store, card)[0] == "卡住了，正在重試"
    assert "卡住了，正在重試" in client.get(f"/cards/{card}").text
