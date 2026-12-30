"""Findings of the review of the page, each reproduced first."""
import http.client
import json
import threading
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.actions import parse_actions
from app.artifacts import take_artifacts, to_html
from app.files import FileError, Files
from app.render import render
from app.store import TZ, Store
from app.web import create_app, hash_password
from app.worker import process_one
from tests.fakes import FakeRun, new_card
from tests.test_shown_files import code, notebook, shown


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


@pytest.mark.parametrize("link", ['<a title="t" href="http://e/x">k</a>', '<a lang="x" href="http://e/x">k</a>',
                                  '<A\nHREF="http://e/x" title=t>k</A>', '<svg><a title="t" href="http://e/x">k</a></svg>'])
def test_no_link_keeps_its_target(link):
    for html in (to_html("html", "t", link.encode())[0],
                 to_html("file", "a.ipynb", notebook(code("", shown(text_html=link))))[0]):
        assert " href=" not in html.split("</style>")[1] and "http://e/x" in html


def test_no_waiting_card_is_left_out(store):
    old = store.create_card("舊的", "user")
    store.set_status(old, "waiting", actor="user")
    for i in range(55):
        store.add_message("user", "x", card_id=store.create_card(f"c{i}", "user"))
    for _ in range(25):
        store.set_status(store.create_card("done", "user"), "closed", actor="user")
    groups = dict(store.grouped_cards())
    assert [c.id for c in groups["待處理"]] == [old] and len(groups["處理中"]) == 55
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32))
    client.post("/login", data={"password": "pw"})
    page = client.get("/").text
    assert "今天關閉（25）" in page and "(1) 工作台" in page


def test_half_an_emoji_does_not_lose_the_reply(store):
    reply = ('結論\n```artifact {"title": "a\\ud83d", "kind": "text"}\nx\n```\n\n```actions\n'
             '{"show": [{"repo": "r\\ud83d", "path": "p\\ud83d", "title": "t\\ud83d"}]}\n```')
    store.add_message("user", "x")
    process_one(store, FakeRun(new_card(), reply), datetime.now(TZ))
    [card] = store.open_cards()
    assert store.turns(card.id)[-1].text.startswith("結論") and len(store.artifacts(card.id)) == 2
    to_html("file", "a.ipynb", json.dumps({"cells": [code("x\ud83d")]}).encode())[0].encode()


@pytest.mark.parametrize("gap", ["\n", "\n\n"])
def test_actions_count_when_an_artifact_follows(store, gap):
    reply = f'結論\n\n```actions\n{{"memory": ["m"]}}\n```{gap}```artifact {{"title": "表", "kind": "csv"}}\na\n```\n'
    store.add_message("user", "x")
    process_one(store, FakeRun(new_card(), reply), datetime.now(TZ))
    [card] = store.open_cards()
    text = store.turns(card.id)[-1].text
    assert len(store.proposals()) == 1 and "actions" not in text and "〔成品：表〕" in text


def test_actions_inside_an_artifact_are_only_content(store):
    reply = '結論\n````artifact {"title": "表", "kind": "text"}\n```actions\n{"memory": ["m"]}\n```\n````'
    store.add_message("user", "x")
    process_one(store, FakeRun(new_card(), reply), datetime.now(TZ))
    assert store.proposals() == []


def test_nothing_vanishes_without_a_word():
    assert "https://e.example/a" in render("看 [1]\n\n[1]: https://e.example/a")
    assert "小字" in render('[站](https://e.example "小字")')
    assert "需要腳本" in to_html("file", "a.ipynb", notebook(
        code("", shown(text_html="<div></div><script>Plotly.newPlot()</script>"))))[0]


def test_a_long_csv_field_stays_a_table():
    html, _ = to_html("csv", "", b"a\n" + b"x" * 200_000 + b"\n" + b"1\n" * 3000)
    assert "<table" in html and html.count("<tr>") == 1001


def test_a_busy_computer_is_not_called_offline():
    files = Files(wait=0.1, poll=0.05)
    files.take()
    threading.Thread(target=lambda: _reason(files)).start()
    job = files.take() or files.take()
    assert job
    files._seen -= 60  # the scan has been running for a minute
    assert _reason(files) == "busy"
    files.finish(job["id"], {"data": ""})
    files._seen -= 60
    assert _reason(files) == "offline"


def _reason(files):
    try:
        files.get("r", "a")
    except FileError as exc:
        return exc.reason


def test_a_cut_off_answer_does_not_end_the_worker(monkeypatch):
    from runner import worker

    class Cut:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            raise http.client.IncompleteRead(b"")
    monkeypatch.setenv("WORKBENCH_URL", "http://x")
    monkeypatch.setenv("WORKER_TOKEN", "t")
    monkeypatch.setattr(worker.urllib.request, "urlopen", lambda *a, **k: Cut())
    with pytest.raises(OSError):
        worker._post("/worker/file/next")
    naps = []

    def nap(seconds):
        naps.append(seconds)
        if len(naps) == 2:
            raise SystemExit
    monkeypatch.setattr(time, "sleep", nap)
    with pytest.raises(SystemExit):
        worker.serve_files()


def test_parts_still_parse_alone():
    assert parse_actions("x")[0] == "x" and take_artifacts("x") == ("x", [])
