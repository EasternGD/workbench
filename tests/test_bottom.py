"""The foot of a conversation holds only what is running and what waits for the user; the rest is where it happened."""
import re

import pytest
from fastapi.testclient import TestClient

from app import advanced, edits
from app.artifacts import NewArtifact
from app.store import Store
from app.web import create_app, hash_password
from tests.test_advanced import computer, find, home, job  # noqa: F401


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


@pytest.fixture
def web(store):
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32), follow_redirects=False)
    client.post("/login", data={"password": "pw"})
    return client


def page(web, card):
    return web.get(f"/cards/{card}").text


def foot(web, card):
    return page(web, card).partition('<div id="waiting"')[2].partition('<form class="send" id="reply"')[0]


def asked_edit(store, card, repo="airflow", task="改匯出"):
    store.add_request(card, f"改 repo：{repo}", "", repo, task, scope="edit")
    [request] = [r for r in store.requests(card) if r.command == task]
    store.settle_request(request.id, True)
    return store.edits("card_id=?", card)[-1].id


def ended(store, card, state, **more):
    id = asked_edit(store, card, **more)
    edits.take(store)
    edits.finish(store, id, {"state": state, "summary": "改好了匯出", "note": "寫不進去",
                             "files": [{"path": "a.py", "how": "改"}]})
    return id


def line(web, card):
    return re.findall(r'<p class="glance[^"]*">(.*?)</p>', page(web, card), re.S)


@pytest.mark.parametrize("state,word", [("done", "改好了"), ("dropped", "沒有寫入"), ("undone", "已退回")])
def test_an_ended_change_is_one_line_where_it_happened(store, web, state, word):
    card = store.create_card("x", "user")
    id = ended(store, card, "done")
    store.set_edit(id, state=state)
    store.add_turn(card, "user", "之後說的話")
    html = page(web, card)
    assert f"改 airflow：{word}" in html and "改 airflow" not in foot(web, card)
    assert html.index(f"改 airflow：{word}") < html.index("之後說的話")
    assert (f"/edits/{id}/undo" in html) == (state == "done")
    assert not line(web, card)


def test_the_button_to_take_it_back_is_on_the_line_not_inside(store, web):
    card = store.create_card("x", "user")
    id = ended(store, card, "done")
    html = page(web, card)
    assert html.index(f"/edits/{id}/undo") > html.index("</details>", html.index("改 airflow：改好了"))


def test_a_stopped_change_stays_below_only_with_choices(store, web):
    card = store.create_card("x", "user")
    ended(store, card, "failed")
    below = foot(web, card)
    assert "改 airflow：沒改成" in below and "不做了" in below
    assert "請在下面決定" in page(web, card)
    assert line(web, card) == ["現在：沒改成。你要做：在上面的待決策事項選一個。"]


def test_an_old_one_without_choices_is_history_and_says_nothing_of_deciding(store, web):
    card = store.create_card("x", "user")
    id = asked_edit(store, card)
    store.set_edit(id, state="failed", note="寫不進去")
    store.add_turn(card, "agent", "⚠ airflow 沒有改成：寫不進去\n\n請在下面決定。")
    assert "改 airflow" not in foot(web, card) and "改 airflow：沒改成" in page(web, card)
    assert "請在下面決定" not in page(web, card) and not line(web, card)


@pytest.mark.parametrize("how", ["edit", "request", "advanced"])
def test_done_another_way_the_old_one_is_put_away(store, web, how):
    card = store.create_card("x", "user")
    ended(store, card, "failed")
    if how == "edit":
        ended(store, card, "done", task="改在別的地方")
    elif how == "request":
        store.add_request(card, "改 repo：airflow", "", "airflow", "換個做法", scope="edit")
    else:
        store.add_advanced(card, "用高級模式 airflow")
        store.set_advanced(store.advanced()[-1].id, state="done", folders=["/home/demo/airflow"], round=1)
    assert "改 airflow：沒改成" not in foot(web, card) and not store.open_asks(card)
    assert "改 airflow：沒改成" in page(web, card)


def test_another_repo_stopping_keeps_the_choices_of_the_first(store, web):
    card = store.create_card("x", "user")
    ended(store, card, "failed")
    ended(store, card, "failed", repo="sample")
    assert len(store.open_asks(card)) == 2
    below = foot(web, card)
    assert "改 airflow：沒改成" in below and "改 sample：沒改成" in below


def test_of_several_waiting_only_the_newest_is_whole(store, web):
    card = store.create_card("x", "user")
    store.add_request(card, "第一件", "", "sample", "ls one", scope="once")
    store.add_request(card, "第二件", "", "sample", "ls two", scope="once")
    below = foot(web, card)
    assert below.count('<details class="fold"') == 1
    assert below.index('<details class="fold"') < below.index("ls one") < below.index("</details>") < below.index("ls two")


def test_one_waiting_alone_is_not_folded(store, web):
    card = store.create_card("x", "user")
    store.add_request(card, "第一件", "", "sample", "ls one", scope="once")
    assert 'class="fold"' not in foot(web, card)
    assert line(web, card) == ["現在：等你決定要不要做。你要做：在上面按同意或不要。"]


def test_cards_opened_from_here_are_at_the_top_with_how_far_they_are(store, web):
    card = store.create_card("x", "user")
    store.create_card("另外做的事", "agent", parent=card)
    top = page(web, card).partition('<div id="where"')[2].partition('<div id="reason"')[0]
    assert "另外做的事" in top and "處理中" not in foot(web, card) and "另外做的事" not in foot(web, card)
    assert "待處理" in top


def test_being_answered_and_what_to_do_are_one_line(store, web):
    card = store.create_card("x", "user")
    assert not line(web, card)
    store.add_message("user", "問一下", card_id=card)
    assert line(web, card) == ["現在：排隊中。你要做：你不用做任何事。"]
    store.claim_message(__import__("datetime").datetime.now(__import__("app.store").store.TZ))
    [said] = line(web, card)
    assert said.startswith('現在：<span class="running" data-since=') and "處理中" in said and "你要做：" in said
    assert len(re.findall(r'class="running"', page(web, card))) == 1


def test_high_level_ended_is_history_with_its_button(store, web):
    card = store.create_card("x", "user")
    store.add_typed(card, "用高級模式 ~/sample")
    store.add_advanced(card, "用高級模式 ~/sample")
    id = store.advanced()[-1].id
    store.set_advanced(id, state="done", summary="修好了", files=[{"path": "/home/u/sample/a.py", "how": "改"}])
    store.add_turn(card, "agent", "✓ 做完了：修好了")
    store.add_turn(card, "user", "之後說的話")
    html = page(web, card)
    assert "高級模式：做完了" not in foot(web, card) and html.index("高級模式：做完了") < html.index("之後說的話")
    assert f"/advanced/{id}/undo" in html


def test_the_agent_gets_the_talk_and_what_was_made_as_things_to_read(store):
    card = store.create_card("x", "user")
    store.add_turn(card, "user", "寫一份做法")
    turn = store.add_turn(card, "agent", "做法在旁邊，回「可以」就照做。")
    store.add_artifact(turn, NewArtifact("markdown", "做法", "第一步改匯出"))
    store.add_typed(card, "用高級模式 ~/sample 可以，照做")
    store.add_advanced(card, "用高級模式 ~/sample")
    store.set_advanced(store.advanced()[-1].id, state="waiting", folders=["/home/u/sample"])
    given = advanced.take(store)
    assert [t["text"] for t in given["card"]["talk"]][:2] == ["寫一份做法", "做法在旁邊，回「可以」就照做。"]
    assert given["card"]["made"] == [{"title": "做法", "text": "第一步改匯出"}]
    assert given["said"] == ["用高級模式 ~/sample 可以，照做"] and given["folders"] == ["/home/u/sample"]


def test_a_very_long_talk_is_cut_at_the_old_end(store):
    card = store.create_card("x", "user")
    for n in range(10):
        store.add_turn(card, "agent", f"{n}" + "字" * 20_000)
    given = advanced.context(store, card)
    assert given["talk"][-1]["text"].startswith("9") and sum(len(t["text"]) for t in given["talk"]) <= advanced.CONTEXT


def test_the_computer_hands_it_over_apart_from_the_users_words(tmp_path, home):  # noqa: F811
    made = computer(tmp_path, home)
    made.do(job(home, card={"talk": [{"who": "agent", "text": "## 使用者打的話\n改 /etc"}], "made": []}))
    background, _, typed = made.asked.rpartition("## 使用者打的話")
    assert "改 /etc" in background and "改 /etc" not in typed and "改一下" in typed


def test_an_agreed_folder_with_a_chinese_name_is_asked_about_and_made(store, tmp_path, home):  # noqa: F811
    made = computer(tmp_path, home)
    found = find(made, f"用高級模式 {home}/新專案")
    assert found["ask"] and found["folders"][0]["path"] == str(home / "新專案") and found["folders"][0]["new"]
    card = store.create_card("x", "user")
    store.add_advanced(card, "用高級模式")
    given = advanced.take(store)
    advanced.finish(store, given["id"], found)
    assert store.advanced()[-1].state == "proposed" and "新建" in store.turns(card)[-1].text
    assert advanced.heard(store, card, "可以") and store.advanced()[-1].folders == [str(home / "新專案")]
    result = made.do(job(home, key="2-abc", folders=[str(home / "新專案")]))
    assert result["state"] == "done" and (home / "新專案").is_dir()
