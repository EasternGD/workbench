"""One look at a card says whether there is anything to do."""
import pytest

from app import changes
from tests.test_changes import READY, agreed, client, ready, store, tried  # noqa: F401
from tests.test_parallel import take

QUICK = {"told": {"looks": False, "fast": 2}, "looks": False, "tests": "", "shots": []}
FAILING = {"told": {"looks": True, "failing": "1 failed"}, "shots": []}


def page(client, card):  # noqa: F811
    return client.get(f"/cards/{card}").text


def say(client, card, text):  # noqa: F811
    assert client.post(f"/cards/{card}/reply", data={"text": text}).status_code == 303


def test_every_improvement_card_ends_with_what_happens_and_what_to_do(store, client):  # noqa: F811
    card = agreed(store)
    store.set_change(1, level=2)
    assert "現在：排隊中。你要做：你不用做任何事，好了會自己上線。" in page(client, card)
    store.set_change(1, level=1)
    assert "好了會請你看過再上線" in page(client, card) and "好了會自己上線" not in page(client, card)
    changes.finish(store, changes.take(store)["id"], READY)
    assert "現在：正在準備試用版。你要做：你不用做任何事，好了再請你試。" in page(client, card)
    tried(store, 1)
    assert "現在：改好了，還沒上線。你要做：按「留下來用」。" in page(client, card)
    changes.shut_trial(store, 1)
    assert "現在：改好了，還沒上線。你要做：按「試用」。" in page(client, card)


def test_only_what_needs_the_user_counts_as_waiting(store, client):  # noqa: F811
    card, id = ready(store, **QUICK)
    assert store.get_card(card).state == "處理中"
    changes.take(store)
    changes.finish(store, id, {"state": "live", "check": "m1"})
    assert store.get_card(card).state == "處理中"  # tested in the background
    assert "現在：已上線，測試在背景跑。" in page(client, card)
    changes.take(store, base="m1")
    changes.finish(store, id, {"state": "checked"})
    assert store.get_card(card).state == "待處理" and store.get_card(card).mark == "可關閉"
    store.set_change(id, state="undoing")
    assert store.get_card(card).state == "處理中"


@pytest.mark.parametrize("level,label", [(2, "繼續修，修好自動上線"), (1, "繼續修，修好請你決定")])
def test_the_button_says_what_it_does(store, client, level, label):  # noqa: F811
    card, id = ready(store, **FAILING)
    store.set_change(id, level=level, told=FAILING["told"])  # from before there were questions: still a button
    html = page(client, card)
    assert label in html and "請它修好" not in html and html.count('class="main"') == 1
    store.set_change(id, state="failed")
    assert "從卡住的地方繼續" in page(client, card) and "再試一次</button>" not in page(client, card)


@pytest.mark.parametrize("text", ["先不要上線", "先不上線。", "請先別上線！", "等一下，先不要上線"])
def test_saying_so_stops_it_from_going_live(store, client, text):  # noqa: F811
    card, id = ready(store)
    tried(store, id)
    changes.keep(store, id, "c1")
    assert "先不上線</button>" not in page(client, card)
    say(client, card, text)
    assert store.change(id).state == "ready" and store.claim_message(changes.datetime.now(changes.TZ)) is None
    assert "先不上線" in store.turns(card)[-1].text


def test_said_while_it_is_made_holds_it_until_the_user_says_go(store, client):  # noqa: F811
    card = agreed(store)
    id = take(store)["id"]
    say(client, card, "先不要上線")
    changes.finish(store, id, READY | QUICK)
    assert store.change(id).state == "ready" and "按「留下來用」" in page(client, card)
    changes.keep(store, id, "c1")
    assert store.change(id).state == "keeping" and not store.change(id).held


def test_more_than_that_is_also_for_the_agent(store, client):  # noqa: F811
    card = agreed(store)
    id = take(store)["id"]
    say(client, card, "先不要上線，按鈕再大一點")
    assert store.change(id).held and store.claim_message(changes.datetime.now(changes.TZ)).text.endswith("大一點")


def test_a_question_about_going_live_stops_nothing(store, client):  # noqa: F811
    card = agreed(store)
    say(client, card, "不用上線就能測嗎")
    assert not store.changes()[0].held


def test_the_way_to_live_is_one_message(store, client):  # noqa: F811
    card, id = ready(store, **QUICK)
    before = len(store.turns(card))
    take(store, base="b1")
    changes.finish(store, id, {"state": "behind", "clashed": True})
    assert take(store, base="b1")["do"] == "following"
    changes.finish(store, id, {"state": "followed", "commit": "c2", "base": "b1", "fixed": "clash", "summary": "兩邊都留著",
                               "files": ["app/static/page.js"], "guarded": [], "diff": "+new"})
    assert len(store.turns(card)) == before and "兩邊都留著" in store.turns(card)[-1].text
    assert sum(a.title == "程式差異" for a in store.artifacts(card)) == 1
    assert f'id="turn{store.turns(card)[-1].id}" data-live' in page(client, card)  # an open page shows what was added
    take(store, base="b1")
    changes.finish(store, id, {"state": "live"})
    assert len(store.turns(card)) == before + 1


@pytest.mark.parametrize("state", ["live", "unproven", "ready", "undone"])
def test_a_fix_said_to_wait_for_the_user_waits_whatever_it_touches(store, client, state):  # noqa: F811
    failing = state == "ready"
    card, id = ready(store, **(FAILING if failing else QUICK), files=["app/store.py"])
    found = [{"what": "會重複送出", "how": "按兩次"}]
    if state in ("live", "unproven"):
        store.set_change(id, state=state, up="m1" if state == "unproven" else "", told={"found": found})
    elif state == "undone":
        store.set_change(id, state=state, next=changes.BROKEN)
    if failing:
        store.set_change(id, told=FAILING["told"])  # from before there were questions: still a button
    assert "繼續修，修好請你決定" in page(client, card)
    how = "mend" if state in ("live", "unproven") else "again"
    assert client.post(f"/changes/{id}/{how}").status_code == 303
    job = take(store)
    if job["do"] == "planning":
        changes.finish(store, job["id"], {"state": "planned", "spots": [], "same_as": []})
        job = take(store)
    changes.finish(store, job["id"], READY | QUICK | {"commit": "c2"})  # the fix itself touches only ordinary files
    assert store.change(job["id"]).state == "ready"


def test_a_fix_said_to_go_live_by_itself_does(store, client):  # noqa: F811
    card, id = ready(store, **QUICK)
    store.set_change(id, state="live", told={"found": [{"what": "會重複送出", "how": "按兩次"}]})
    assert "繼續修，修好自動上線" in page(client, card)
    assert client.post(f"/changes/{id}/mend").status_code == 303
    job = take(store)
    if job["do"] == "planning":
        changes.finish(store, job["id"], {"state": "planned", "spots": [], "same_as": []})
        job = take(store)
    changes.finish(store, job["id"], READY | QUICK | {"commit": "c2"})
    assert store.change(job["id"]).state == "keeping"
