from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.store import TZ, Store
from app.memory import approve
from app.web import create_app, hash_password


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


@pytest.fixture
def anon(store):
    return TestClient(create_app(store, hash_password("pw"), "secret"), follow_redirects=False)


@pytest.fixture
def client(anon):
    assert anon.post("/login", data={"password": "pw"}).status_code == 303
    return anon


def claim(store):
    return store.claim_message(datetime.now(TZ))


@pytest.mark.parametrize("method,path", [("get", "/"), ("get", "/cards/1"), ("post", "/messages"),
                                         ("post", "/cards/1/close")])
def test_requires_login(anon, method, path):
    resp = getattr(anon, method)(path)
    assert resp.status_code == 303 and resp.headers["location"] == "/login"


def test_wrong_password_and_forged_cookie(anon):
    assert anon.post("/login", data={"password": "no"}).status_code == 401
    anon.cookies.set("wb", "9999999999.deadbeef")
    assert anon.get("/").status_code == 303


def test_no_external_fetch(client, store):
    card = store.create_card("<script>evil()</script>", "user")
    store.add_turn(card, "agent", "<script>evil()</script>\n![x](http://evil.example/?q=1)\n[y](http://evil.example)\n```\n<img src=http://evil.example>\n```")
    resp = client.get(f"/cards/{card}")
    assert resp.status_code == 200
    assert "<script>evil" not in resp.text and "<img" not in resp.text
    assert "y（http://evil.example）" in resp.text  # a link shows where it goes
    assert "default-src 'self'" in resp.headers["content-security-policy"]


def test_renders_headings_lists_code(client, store):
    card = store.create_card("t", "user")
    store.add_turn(card, "agent", "## 標題\n- 一\n- 二\n```\n- 不是清單\n```")
    text = client.get(f"/cards/{card}").text
    assert "<h4>標題</h4>" in text and "<li>一</li>" in text and "<pre><code>- 不是清單" in text


def test_new_message_is_queued_and_visible(client, store):
    assert client.post("/messages", data={"text": "查今天訂單"}).status_code == 303
    assert "查今天訂單" in client.get("/").text
    assert claim(store).card_id is None


def test_reply_queues_on_the_card(client, store):
    card = store.create_card("t", "user")
    client.post(f"/cards/{card}/reply", data={"text": "補充"})
    assert "補充" in client.get(f"/cards/{card}").text
    assert claim(store).card_id == card


def test_no_form_to_send_a_card_back_and_no_empty_menu(client, store):
    talk, improve = store.create_card("t", "user"), store.create_card("i", "user", kind="improve")
    assert client.post(f"/cards/{talk}/reject", data={"reason": "查錯表"}).status_code in (404, 405)
    page = client.get(f"/cards/{talk}").text
    assert "退回理由" not in page and "併入" in page and "拆卡" in page
    assert 'aria-label="更多"' in page and 'aria-label="更多"' not in client.get(f"/cards/{improve}").text


def test_close_and_reopen(client, store):
    card = store.create_card("t", "user")
    client.post(f"/cards/{card}/close")
    assert store.get_card(card).status == "closed"
    assert f"/cards/{card}" in client.get("/").text  # still reachable
    client.post(f"/cards/{card}/reopen")
    assert store.get_card(card).status == "waiting"


def test_suggest_close_badge(client, store):
    card = store.create_card("t", "user")
    store.set_status(card, "suggest_close", actor="agent", reason="MR 已合併")
    text = client.get("/").text
    assert "可關閉" in text and "MR 已合併" in text


def test_merge_and_split(client, store):
    a, b = store.create_card("a", "user"), store.create_card("b", "user")
    turn = store.add_turn(a, "user", "x")
    store.add_turn(a, "user", "y")
    resp = client.post(f"/cards/{a}/split", data={"turn_ids": [turn], "title": "新卡"})
    assert resp.status_code == 303 and len(store.open_cards()) == 3
    assert client.post(f"/cards/{a}/merge", data={"into": b}).headers["location"] == f"/cards/{b}"
    assert store.get_card(a).status == "closed"


def test_bad_requests_are_400_or_404(client, store):
    card = store.create_card("t", "user")
    assert client.get("/cards/999").status_code == 404
    assert client.post(f"/cards/{card}/merge", data={"into": card}).status_code == 400
    assert client.post(f"/cards/{card}/split", data={"title": "n"}).status_code == 400
    assert client.post("/messages", data={"text": " "}).status_code == 400


def test_cancel_a_schedule(client, store):
    id = store.add_schedule("track", "有新消息嗎", cron="0 9 * * 1-5")
    assert "有新消息嗎" in client.get("/").text and "每週一到週五 09:00" in client.get("/").text
    client.post(f"/schedules/{id}/disable")
    assert store.schedules() == []


def test_a_new_conversation_needs_words(client, store):
    assert client.post("/cards", data={"text": " "}).status_code == 400 and store.open_cards() == []


def test_remembered_is_said_under_the_reply_and_can_be_forgotten(store, tmp_path):
    memory = tmp_path / "memory"
    memory.mkdir()
    client = TestClient(create_app(store, hash_password("pw"), "secret", memory=memory), follow_redirects=False)
    client.post("/login", data={"password": "pw"})
    card = store.create_card("t", "user")
    turn = store.add_turn(card, "agent", "好")
    approve(store, store.add_proposal(card, "<b>記住這個</b>", turn), memory)
    assert "已記住：&lt;b&gt;記住這個" in client.get(f"/cards/{card}").text
    forgot = client.post("/memory/forget", data={"text": "<b>記住這個</b>", "turn": turn})
    assert forgot.headers["location"] == f"/cards/{card}"
    assert "已記住" not in client.get(f"/cards/{card}").text


@pytest.mark.parametrize("given,to", [
    ("/cards/3", "/cards/3"), ("", "/"), ("//evil.example", "/"), ("/\\evil.example", "/"),
    ("https://evil.example", "/"), ("/a//b", "/"), ("/x\r\nSet-Cookie: a=b", "/"),
])
def test_login_only_returns_to_this_site(anon, given, to):
    assert anon.post("/login", data={"password": "pw", "next": given}).headers["location"] == to


def test_title_counts_what_waits(client, store):
    assert "<title>工作台</title>" in client.get("/").text
    for status in ("waiting", "failed", "new"):
        store.set_status(store.create_card("t", "user"), status, actor="user")
        if status == "new":
            store.add_message("user", "x", card_id=3)
    assert "<title>(2) 工作台</title>" in client.get("/").text


def test_a_new_version_is_not_mixed_with_old_files(client):
    assert client.get("/login").text.count("?v=") == 3  # both scripts and the style
