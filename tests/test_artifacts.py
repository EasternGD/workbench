import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.artifacts import MAX_BYTES, NewArtifact, take_artifacts, to_html
from app.store import TZ, Store
from app.web import create_app, hash_password
from app.worker import process_one
from tests.fakes import FakeRun, actions, new_card


def block(title, body, kind="markdown", fence="```"):
    return f"{fence}artifact {json.dumps({'title': title, 'kind': kind}, ensure_ascii=False)}\n{body}\n{fence}"


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


@pytest.fixture
def client(store):
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32), follow_redirects=False)
    client.post("/login", data={"password": "pw"})
    return client


def test_takes_artifacts_out_of_the_reply():
    text, found = take_artifacts(f"結論\n\n{block('明細', 'a,b', 'csv')}\n\n後面\n{block('報告', '# x')}")
    assert text == "結論\n\n〔成品：明細〕\n\n後面\n〔成品：報告〕"
    assert found == [NewArtifact("csv", "明細", "a,b"), NewArtifact("markdown", "報告", "# x")]


def test_a_longer_fence_may_hold_code():
    text, found = take_artifacts(block("t", "```py\nx\n```", fence="````"))
    assert found[0].body == "```py\nx\n```" and text == "〔成品：t〕"


@pytest.mark.parametrize("reply", [
    "```artifact {oops\nx\n```", '```artifact {"title": "t", "kind": "exe"}\nx\n```',
    '```artifact {"kind": "csv"}\nx\n```', '```artifact {"title": "t", "kind": "csv"}\n沒有結尾',
    '````md\n```artifact {"title": "t", "kind": "csv"}\nx\n```\n````', '```artifact []\nx\n```',
    '```artifact {"title": 3, "kind": ["csv"]}\nx\n```', '```artifact {"title": "t", "kind": "file"}\nx\n```',
])
def test_what_is_not_an_artifact_stays_in_the_reply(reply):
    assert take_artifacts(reply) == (reply, [])


def test_limits_keep_the_text():
    big = block("t", "長" * (MAX_BYTES // 3 + 1))
    assert take_artifacts(big) == (big, [])
    text, found = take_artifacts("\n".join(block(f"t{i}", f"b{i}") for i in range(6)))
    assert len(found) == 5 and "b5" in text


def test_artifacts_follow_their_turn(store):
    a, b = store.create_card("a", "user"), store.create_card("b", "user")
    turn = store.add_turn(a, "agent", "x")
    store.add_turn(a, "agent", "y")
    store.add_artifact(turn, NewArtifact("text", "t", "body"))
    new = store.split(a, [turn], "c")
    assert store.artifacts(a) == [] and [x.title for x in store.artifacts(new)] == ["t"]
    store.merge(new, b)
    [artifact] = store.artifacts(b)
    assert artifact == store.artifact(artifact.id) and (artifact.turn_id, artifact.body) == (turn, "body")
    with pytest.raises(KeyError):
        store.artifact(999)


def test_the_worker_saves_artifacts_with_the_reply(store):
    store.add_message("user", "x")
    run = FakeRun(new_card(), actions(f"結論\n{block('明細', 'a,b', 'csv')}", memory=["m"]))
    process_one(store, run, datetime.now(TZ))
    [card] = store.open_cards()
    assert store.turns(card.id)[-1].text == "結論\n〔成品：明細〕"
    assert [a.title for a in store.artifacts(card.id)] == ["明細"] and len(store.proposals()) == 1


def test_csv():
    rows = "\ufeff名稱,值\n" + "\n".join(f"<b>r{i}</b>,{i}" for i in range(1500))
    html, isolated = to_html("csv", "t", rows.encode())
    assert not isolated and html.count("<tr>") == 1001 and "共 1,500 列" in html
    assert "<th>名稱</th>" in html and "<b>" not in html and "&lt;b&gt;r0" in html
    assert "沒有資料" in to_html("csv", "t", b"")[0]


def test_text_and_markdown():
    assert "&lt;i&gt;" in to_html("text", "t", b"<i>")[0]
    assert "<h1>x</h1>" in to_html("markdown", "t", b"# x")[0]
    assert "<h2>y</h2>" in to_html("markdown", "t", b"## y")[0]


def test_html_keeps_what_is_shown_and_drops_what_acts():
    html, isolated = to_html("html", "t", """<html><head><style>td{color:red}</style><meta http-equiv=refresh content="0;url=http://e">
        <base href="http://e"><link rel=stylesheet href="http://e"></head><body onload="x()"><h1 style="color:red">題</h1>
        <table><tr><td colspan="2">1</td></tr></table><svg viewBox="0 0 9 9"><path d="M0 0L9 9" stroke="red"/><image href="http://e"/></svg>
        <a href="http://e/x?q=1" onclick="x()">連結</a><iframe src="http://e"></iframe><form action="http://e"><input></form>
        <script>evil()</script></body></html>""".encode())
    assert isolated
    for gone in ("<script", "evil()", "<meta http", "<base", "<link", "<iframe", "<form", "<image", "onclick", "onload", " href="):
        assert gone not in html, gone
    for kept in ("td{color:red}", 'style="color:red"', 'colspan="2"', "viewBox", "<path", "http://e/x?q=1", "題"):
        assert kept in html, kept
    assert "這份內容需要腳本，無法顯示" in html
    assert "需要腳本" not in to_html("html", "t", b"<p>x</p>")[0]


def test_pages(client, store):
    card = store.create_card("c", "user")
    turn = store.add_turn(card, "agent", "結論\n〔成品：<明細>〕")
    store.add_artifact(turn, NewArtifact("csv", "<明細>", "a,b\n1,2"))
    store.add_artifact(turn, NewArtifact("html", "報告", "<p>內容</p>"))
    csv, page = [a.id for a in store.artifacts(card)]
    text = client.get(f"/cards/{card}").text
    assert text.count("&lt;明細&gt;") == 1 and "〔成品" not in text  # shown as a card, not twice
    assert ">2</td>" in client.get(f"/artifacts/{csv}/part").text
    part = client.get(f"/artifacts/{page}/part").text
    assert "<iframe sandbox" in part and "內容" not in part
    view = client.get(f"/artifacts/{page}/view")
    assert "內容" in view.text
    policy = view.headers["content-security-policy"]
    assert policy.startswith("sandbox;") and "default-src 'none'" in policy and "allow-" not in policy
    assert "frame-src 'self'" in client.get("/").headers["content-security-policy"]
    raw = client.get(f"/artifacts/{csv}/raw")
    assert raw.content == b"a,b\n1,2" and raw.headers["content-disposition"].startswith("attachment")
    assert raw.headers["x-content-type-options"] == "nosniff"
    assert client.get("/artifacts/99").status_code == 404
    client.cookies.clear()
    for path in ("", "/part", "/view", "/raw"):
        assert client.get(f"/artifacts/{page}{path}").status_code == 303
