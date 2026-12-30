"""Pictures pasted into a conversation: checked, shown, handed to the agent, and deleted after a while."""
import http.server
import threading
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.artifacts import take_artifacts
from app.images import DAYS, MAX_BYTES
from app.main import remind
from app.store import TZ, Store
from app.web import create_app, hash_password
from app.worker import process_one
from runner import worker
from tests.fakes import FakeRun, actions, into, new_card

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 50
NOW = datetime.now(TZ)


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


@pytest.fixture
def client(store, tmp_path):
    from app.broker import Broker
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32, memory=tmp_path, broker=Broker(tmp_path),
                                   worker_token="t" * 32), follow_redirects=False)
    client.post("/login", data={"password": "pw"})
    return client


def send(client, path, *files, text=""):
    return client.post(path, data={"text": text}, files=[("images", ("a.png", f, "image/png")) for f in files])


def test_a_picture_reaches_the_agent_and_stays_in_the_talk(store, client):
    card = store.create_card("t", "user")
    assert send(client, f"/cards/{card}/reply", PNG, text="這是什麼").status_code == 303
    assert '/images/1"' in client.get(f"/cards/{card}").text  # also while it waits
    run = FakeRun("一張圖", "好")
    process_one(store, run, NOW)
    assert run.images == [["1.png"]] and "/images/1.png" in run.calls[0][0] and "Read" in run.calls[0][0]
    assert client.get(f"/cards/{card}").text.count('src="/images/1"') == 1
    shown = client.get("/images/1")
    assert shown.content == PNG and shown.headers["content-type"] == "image/png"
    store.add_message("user", "再看一次", card_id=card)
    process_one(store, run, NOW)
    assert run.images[1] == ["1.png"] and "## 附圖" not in run.calls[1][0]


def test_a_picture_without_words_gets_a_card_of_its_own(store, client):
    for path in ("/messages", "/cards"):
        assert send(client, path, PNG).headers["location"].startswith("/cards/")
    assert len(store.open_cards()) == 2 and client.post("/messages", data={"text": ""}).status_code == 400


@pytest.mark.parametrize("files,status", [
    ([b"<svg onload=alert(1)>"], 400), ([b"\x89PNG"], 400), ([PNG] * 6, 400), ([PNG + b"x" * MAX_BYTES], 413)])
def test_refuses_what_is_no_picture_or_too_much(store, client, files, status):
    card = store.create_card("t", "user")
    answer = send(client, f"/cards/{card}/reply", *files, text="x")
    assert answer.status_code == status and "圖片" in answer.json()["detail"]
    assert store.pending(card) == [] and store.images(card) == []


def test_old_pictures_are_deleted_and_the_talk_says_so(store, client, tmp_path):
    card = store.create_card("t", "user")
    send(client, f"/cards/{card}/reply", PNG, text="看圖")
    process_one(store, FakeRun("好"), NOW)
    assert store.get_card(card).session_id
    remind(store, NOW + timedelta(days=DAYS - 1), tmp_path / "b")
    assert (tmp_path / "images" / "1.png").exists()
    remind(store, NOW + timedelta(days=DAYS, hours=1), tmp_path / "b")
    assert list((tmp_path / "images").iterdir()) == [] and client.get("/images/1").status_code == 404
    assert "圖片已刪除" in client.get(f"/cards/{card}").text
    assert store.get_card(card).session_id is None  # that session still remembers the picture
    store.add_message("user", "再看一次", card_id=card)
    run = FakeRun("好")
    process_one(store, run, NOW)
    assert run.images == [[]] and "刪除了" in run.calls[0][0] and "/images/1.png" not in run.calls[0][0]


def test_pictures_need_the_login_or_the_token(store, client, tmp_path):
    card = store.create_card("t", "user")
    send(client, f"/cards/{card}/reply", PNG, text="x")
    client.cookies.clear()
    assert client.get("/images/1").status_code == 303
    assert client.get("/worker/image/1").status_code == 401
    headers = {"Authorization": "Bearer " + "t" * 32}
    assert client.get("/worker/image/1", headers=headers).content == PNG
    assert client.get("/worker/image/9", headers=headers).status_code == 404


def test_pictures_go_along_when_cards_are_merged_or_split(store):
    a, b = store.create_card("a", "user"), store.create_card("b", "user")
    store.add_message("user", "x", card_id=a, images=[("png", PNG)])
    store.merge(a, b)
    assert len(store.images(b)) == 1
    process_one(store, FakeRun("好"), NOW)
    new = store.split(b, [store.turns(b)[0].id], "c")
    assert len(store.images(new)) == 1 and store.images(b) == []


def test_the_computer_fetches_them_and_shows_them_read_only(tmp_path, monkeypatch):
    class Center(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            ok = self.path == "/worker/image/1" and self.headers["Authorization"] == "Bearer tok"
            self.send_response(200 if ok else 404)
            self.end_headers()
            self.wfile.write(PNG if ok else b"")

        def log_message(self, *args):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Center)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("WORKBENCH_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("WORKER_TOKEN", "tok")
    monkeypatch.setattr(worker, "STATE", tmp_path)
    monkeypatch.setattr(worker, "cover", lambda: ({}, [], []))
    seen = {}

    def run(argv, name, prompt, files, cancel):
        mount = next(a for a in argv if "target=/images" in a)
        folder = tmp_path / next(p.name for p in tmp_path.glob("images-*"))
        seen.update(mount=mount, files={p.name: p.read_bytes() for p in folder.iterdir()}, argv=argv)
        return "cancelled"
    monkeypatch.setattr(worker, "_run", run)
    worker.execute({"id": "x" * 12, "prompt": "p", "images": ["1.png", "2.jpg"]}, threading.Event())
    server.shutdown()
    assert seen["files"] == {"1.png": PNG} and seen["mount"].endswith("readonly") and "/images" in seen["argv"]
    assert list(tmp_path.glob("images-*")) == []
    with pytest.raises(ValueError):
        worker.fetch_images(["../1.png"], tmp_path)


def test_the_agent_does_not_answer_its_own_card_twice(store):
    card = store.create_card("貼圖", "user")
    store.add_message("user", "能貼圖嗎", card_id=card)
    reply = actions("可以", open=["做貼圖", "另一件事"])
    process_one(store, FakeRun(reply, into(card), new_card("另一件事")), NOW)
    assert len(store.children(card)) == 2  # sorted back to this card: a card of its own all the same
    run = FakeRun("好")
    assert process_one(store, run, NOW) and len(run.calls) == 1
    assert [t.role for t in store.turns(card)] == ["user", "agent"] and store.get_card(card).state == "待處理"
    process_one(store, FakeRun("好"), NOW)
    assert len(store.open_cards()) == 3 and store.inbox() == []


def test_code_inside_an_artifact_does_not_cut_it_short():
    body = "# 範例\n\n```js\na()\n```\n\n文字\n\n```python\nb()\n```"
    head = '```artifact {"title": "t", "kind": "markdown"}\n'
    text, [found] = take_artifacts(f"結論\n\n{head}{body}\n```\n\n後面")
    assert found.body == body and text == "結論\n\n〔成品：t〕\n\n後面"
    text, [found] = take_artifacts(f"{head}```js\n沒有關\n```")  # one closing line only
    assert found.body == "```js\n沒有關"
