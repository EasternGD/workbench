"""Connecting a source from the page or a conversation: filled in there, written and tried on the user's computer."""
import json
from pathlib import Path

import pytest

from app import events
from app.sources.calendar import adapter as calendar
from app.worker import process_one
from fakes import FakeRun, actions, new_card
from runner import accept
from runner import sources as computer
from test_sources import AUTH, NOW, PASSWORD, USER, client, store, three  # noqa: F401


def repo(root: Path, name: str, about: str, scripts: str = "") -> Path:
    folder = root / name
    folder.mkdir()
    (folder / "pyproject.toml").write_text(f'[project]\nname = "{name}"\ndescription = "{about}"\n{scripts}', encoding="utf-8")
    return folder


@pytest.fixture
def repos(tmp_path):
    return {"my-calendar": repo(tmp_path, "my-calendar", "a calendar", '[project.scripts]\nmy-calendar = "m:main"\n'),
            "sample": repo(tmp_path, "sample", "something else", '[project.scripts]\nsample = "s:main"\n')}


@pytest.fixture
def pc(tmp_path, client, repos, monkeypatch):
    reads = []

    def read(config, now=None):
        reads.append(config)
        return {"from": NOW.date().isoformat(), "label": config["label"] or config["tool"], "items": []}

    monkeypatch.setattr(calendar, "read", read)

    def post(path, body):
        response = client.post(path, json=body, headers=AUTH)
        assert response.status_code == 200, response.text
        return response.json()

    made = computer.Poller(tmp_path / "secrets", tmp_path / "state", Path("/opt/bench"), post, lambda t: t, lambda: repos)
    made.reads, made.clock = reads, 0.0

    def tick():
        made.clock += 10_000
        made.tick(made.clock)

    made.go = tick
    return made


def test_only_tools_that_look_like_calendars_are_offered(repos, tmp_path):
    repos["notes"] = repo(tmp_path, "notes", "calendar notes")  # nothing to run
    assert calendar.candidates(repos) == [{"repo": "my-calendar", "tool": "my-calendar"}]


def test_a_calendar_is_connected_from_the_page(store, client, pc, repos):
    pc.go()
    page = client.get("/settings").text
    assert 'action="/sources/calendar/connect"' in page and "my-calendar my-calendar" in page
    assert "runner.sources connect calendar" not in page
    client.post("/sources/calendar/connect", data={"pick": "my-calendar my-calendar", "label": "範例行事曆"})
    assert "正在你的電腦上測試" in client.get("/settings").text
    pc.go()
    assert pc.reads[0] == {"dir": str(repos["my-calendar"]), "tool": "my-calendar", "label": "範例行事曆"}
    saved = computer.config_file(pc.secrets, "calendar")
    assert json.loads(saved.read_text()) == pc.reads[0] and saved.stat().st_mode & 0o777 == 0o600
    assert store.source("calendar")["state"] == "preview" and "正在你的電腦上測試" not in client.get("/settings").text


def test_the_page_cannot_name_a_folder_of_its_own(store, client, pc):
    pc.go()
    assert client.post("/sources/calendar/connect", data={"pick": "sample sample"}).status_code == 400
    assert client.post("/sources/calendar/connect", data={"dir": "/tmp", "tool": "x"}).status_code == 400
    events.ask_connect(store, "calendar", {"repo": "sample", "tool": "sample", "label": ""})  # a center gone wrong
    pc.go()
    assert not pc.reads and events.asked(store, "calendar")["state"] == "failed"


def test_what_fails_is_said_and_nothing_is_written(store, client, pc, monkeypatch):
    def broken(config, now=None):
        raise computer.Problem("行事曆工具的輸出不是 JSON")

    monkeypatch.setattr(calendar, "read", broken)
    pc.go()
    client.post("/sources/calendar/connect", data={"pick": "my-calendar my-calendar"})
    pc.go()
    assert "不是 JSON" in client.get("/settings").text
    assert not computer.config_file(pc.secrets, "calendar").exists()


def test_the_password_is_only_typed_on_the_computer(store, client, pc, three):
    pc.go()
    page = client.get("/settings").text
    assert 'name="url"' in page and 'name="password"' not in page and "runner.sources connect airflow" not in page
    client.post("/sources/airflow/connect", data={"url": three.url, "user": USER, "password": "typed-on-the-page"})
    pc.go()
    assert "runner.sources connect airflow" in client.get("/settings").text
    assert "typed-on-the-page" not in json.dumps(events.asked(store, "airflow"))
    asked = []
    assert computer.connect("airflow", pc.secrets, pc.post, ask=lambda q: pytest.fail(q), secret=lambda q: asked.append(q) or PASSWORD,
                            say=lambda _: None, again=False)
    assert len(asked) == 1 and store.source("airflow")["state"] == "preview" and not events.asked(store, "airflow")
    # the same address and account again: the password there is does
    client.post("/sources/airflow/connect", data={"url": three.url, "user": USER})
    pc.go()
    assert not events.asked(store, "airflow")


def test_another_address_never_gets_the_old_password(store, client, pc, monkeypatch):
    path = computer.config_file(pc.secrets, "airflow")
    computer._write(path, {"url": "http://airflow.example", "user": "u", "password": "p"})
    real = computer.adapter
    monkeypatch.setattr(computer, "adapter", lambda name: pytest.fail("nothing is to be reached") if name == "airflow" else real(name))
    client.post("/sources/airflow/connect", data={"url": "http://elsewhere.example", "user": "u"})
    pc.go()
    assert events.asked(store, "airflow")["state"] == "password"
    assert json.loads(path.read_text())["url"] == "http://airflow.example"


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://u:p@airflow.example", ""])
def test_an_address_that_will_not_do(client, pc, url):
    assert client.post("/sources/airflow/connect", data={"url": url, "user": "u"}).status_code == 400


def say(store, text, reply):
    store.add_message("user", text, typed=text)
    run = FakeRun('{"title": "接行事曆"}', reply)
    process_one(store, run, NOW)
    return run


WANTED = dict(connect={"source": "calendar", "repo": "my-calendar", "tool": "my-calendar", "label": "範例行事曆"})


def test_saying_it_and_one_yes_connects(store, client, pc):
    pc.go()
    run = say(store, "接上我的行事曆", actions("要接上的內容在下面。", **WANTED))
    assert "my-calendar" in run.calls[-1][0]
    [card] = store.open_cards()
    [request] = store.requests(card.id)
    page = client.get(f"/cards/{card.id}").text
    assert "要接上這個來源嗎" in page and "範例行事曆" in page
    pc.go()
    assert not pc.reads  # not before the yes
    client.post(f"/requests/{request.id}/approve")
    pc.go()
    assert pc.reads and store.source("calendar")["state"] == "on" and not store.requests(card.id)
    assert "接好了" in store.turns(card.id)[-1].text


def test_only_what_the_user_typed_may_ask_to_connect(store, client, pc):
    pc.go()
    store.add_message("agent", "接上行事曆")
    process_one(store, FakeRun('{"title": "接行事曆"}', actions("好。", **WANTED)), NOW)
    assert not any(store.requests(c.id) for c in store.open_cards())


def test_the_explanation_asks_for_no_commands():
    assert "不要叫使用者跑指令" in accept.TELL
