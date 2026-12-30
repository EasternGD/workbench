"""The trial version is made ready before the user is asked, and makes way by itself."""
from app import changes
from tests.test_changes import URL, READY, agreed, client, store  # noqa: F401
from tests.test_changes import ready
from tests.test_parallel import FOLLOWED, take

NEW = "http://center.test:8782"


def made(store, about="加按鈕", **more):
    return ready(store, about, opening=True, **more)


def opened(store, id, url=URL, **more):
    job = take(store)
    assert (job["id"], job["do"]) == (id, "opening")
    changes.finish(store, id, {"state": "trying", "url": url, "commit": job["commit"], "slot": job["slot"]}
                   | ({"beside": True} if job.get("beside") else {}) | more)
    return job


def said(store, card):
    return [t.text for t in store.turns(card) if t.role == "agent"]


def test_made_ready_first_and_only_then_told(store, client):
    card, id = made(store)
    assert store.change(id).state == "opening" and store.get_card(card).state == "處理中"
    assert not any("可以試用" in t for t in said(store, card))
    assert opened(store, id)["slot"] == 1
    assert "可以試用" in said(store, card)[-1] and f"]({URL})" in said(store, card)[-1]
    page = client.get(f"/cards/{card}").text
    assert f"/changes/{id}/try" not in page and "留下來用</button>" in page and URL in page


def test_nothing_to_see_is_not_opened(store):
    card, id = made(store, looks=False)
    assert store.change(id).state == "ready" and take(store) is None


def test_what_could_not_be_opened_is_said_in_plain_words(store, client):
    card, id = made(store)
    job = take(store)
    changes.finish(store, id, {"state": "failed", "error": "RuntimeError: boom", "slot": job["slot"]})
    assert store.change(id).state == "ready" and store.change(id).slot is None
    assert "改好了" in said(store, card)[-1] and "試用版沒開成" in said(store, card)[-1] and "boom" not in said(store, card)[-1]
    assert f"/changes/{id}/try" in client.get(f"/cards/{card}").text
    assert take(store)["do"] == "closing"


def test_the_newest_version_takes_the_place_without_a_word(store, client):
    card, id = made(store)
    opened(store, id)
    before = said(store, card)
    assert take(store, base="b1", stale=[id])["do"] == "following"
    changes.finish(store, id, FOLLOWED)
    job = take(store, base="b1")
    assert (job["do"], job["commit"], job["slot"], job["beside"]) == ("opening", "c2", 1, True)
    page = client.get(f"/cards/{card}").text  # the old one is there meanwhile, and nothing else changes
    assert URL in page and "留下來用</button>" in page and store.change(id).state == "ready"
    changes.finish(store, id, {"state": "trying", "url": URL, "commit": "c2", "slot": 1, "beside": True})
    assert store.change(id).shown == "c2" and said(store, card) == before and take(store, base="b1") is None


def test_a_repaired_version_is_announced_once_it_is_open(store, client):
    card, id = made(store)
    opened(store, id)
    take(store, base="b1", stale=[id])
    changes.finish(store, id, FOLLOWED | {"fixed": "clash"})
    assert store.change(id).slot == 1 and "留下來用</button>" not in client.get(f"/cards/{card}").text
    assert client.post(f"/changes/{id}/keep", data={"commit": "c2"}).status_code == 409
    job = take(store, base="b1")
    changes.finish(store, id, {"state": "trying", "url": URL, "commit": job["commit"], "slot": 1, "beside": True})
    assert "可以試用" in said(store, card)[-1] and "留下來用</button>" in client.get(f"/cards/{card}").text


def test_a_new_version_that_does_not_come_up_is_not_tried_for_ever(store, client):
    card, id = made(store)
    opened(store, id)
    take(store, base="b1", stale=[id])
    changes.finish(store, id, FOLLOWED)
    take(store, base="b1")
    changes.finish(store, id, {"state": "failed", "error": "x", "slot": 1, "kept": True, "beside": True})
    assert store.change(id).slot == 1 and store.change(id).url == URL and take(store, base="b1") is None
    assert "換成最新版" in client.get(f"/cards/{card}").text


def four(store):
    ids = []
    for n in range(3):
        ids.append(made(store, f"改{n}")[1])
        opened(store, ids[-1])
    return ids + [made(store, "改3")[1]]


def test_the_least_recently_opened_makes_way(store, client):
    one, two, three, four_ = four(store)
    job = take(store)
    assert (job["do"], job["slot"]) == ("opening", None)
    assert job["full"] == [{"id": i, "slot": n} for n, i in enumerate((one, two, three), 1)]
    changes.finish(store, four_, {"state": "trying", "url": NEW, "commit": "c1", "slot": 2, "evicted": two})
    assert (store.change(four_).slot, store.change(two).slot, store.change(two).url) == (2, None, "")
    assert f"/changes/{two}/try" in client.get(f"/cards/{store.change(two).card_id}").text
    assert take(store) is None


def test_all_in_use_leaves_them_alone(store):
    *others, last = four(store)
    take(store)
    changes.finish(store, last, {"state": "full"})
    card = store.change(last).card_id
    assert [store.change(i).slot for i in others] == [1, 2, 3] and store.change(last).state == "ready"
    assert "可以試用" not in said(store, card)[-1] and "按「試用」" in said(store, card)[-1]


def test_one_trial_is_made_at_a_time(store):
    made(store, "一"), made(store, "二")
    assert take(store)["do"] == "opening"
    assert changes.take(store, busy={1: "opening"}) is None


def test_closing_the_conversation_takes_it_down(store):
    card, id = made(store)
    opened(store, id)
    store.set_status(card, "closed", actor="user")
    assert take(store)["do"] == "closing" and store.change(id).slot is None


def test_going_back_does_not_wait_for_a_trial_being_made(store):
    card, id = made(store)
    job = take(store)
    store.set_change(id, up="c0")  # an earlier version is live and not confirmed
    changes.undo(store, id)
    changes.finish(store, id, {"state": "trying", "url": URL, "commit": "c1", "slot": job["slot"]})
    assert store.change(id).state == "undoing" and take(store)["do"] == "closing"
