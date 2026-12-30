"""個人設定: the agent lists the lines, the user says yes, the user's computer writes them."""
import json

import pytest
from fastapi.testclient import TestClient

from app import configrules, userconfig
from app.store import Store
from app.web import create_app, hash_password
from app.worker import process_one
from runner.userconfig import Config
from tests.fakes import FakeRun, actions
from tests.test_worker import now

TOKEN = {"Authorization": "Bearer " + "t" * 32}
WORDS = {"file": "personal-words.txt", "add": ["小綠=範例專案"]}
QUERY = {"file": "lookups.json", "add": ['"disk": {"about": "my-host 的硬碟", "argv": ["ssh", "my-host", "df"]}']}


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


@pytest.fixture
def web(store, tmp_path):
    client = TestClient(create_app(store, hash_password("pw"), "secret", worker_token="t" * 32,
                                   memory=tmp_path / "memory"), follow_redirects=False)
    client.post("/login", data={"password": "pw"})
    return client


@pytest.fixture
def home(tmp_path):
    for folder in ("home/.config/workbench", "home/.config/secrets", "home/.ssh", "home/sample", "home/other", "state"):
        (tmp_path / folder).mkdir(parents=True)
    cfg = tmp_path / "home/.config/workbench"
    (cfg / "repos.txt").write_text("# mine\nsample ~/sample\n")
    (cfg / "settings.env").write_text('# mine\nTZ="UTC"\n')
    return tmp_path / "home"


@pytest.fixture
def computer(home, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(home))
    well = {"ok": True}
    made = Config(home / ".config/workbench", tmp_path / "state", home, home / ".config/secrets",
                  leaks=lambda text: "hunter2" in text, healthy=lambda changed: "" if well["ok"] else "中心連不上")
    made.well = well
    return made


def job(changes, yes=True, key="1-ab", do="write"):
    return {"id": 1, "key": key, "do": do, "changes": changes, "yes": yes}


def said(store, text, *replies, source="user", card=None):
    card = card or store.create_card(text, "user")
    store.add_message(source, text, card_id=card)
    run = FakeRun(*replies)
    assert process_one(store, run, now())
    return card, run


def read(home, name):
    return (home / ".config/workbench" / name).read_text()


# what may be changed, and what needs a yes


@pytest.mark.parametrize("change,more", [
    (WORDS, False),
    ({"file": "repo-map.md", "add": ["| 範例 | `sample` |"]}, False),
    ({"file": "repos.txt", "add": ["other ~/other"]}, True),
    ({"file": "repos.txt", "remove": ["sample"]}, False),
    (QUERY, True),
    ({"file": "lookups.json", "remove": ["disk"]}, False),
    ({"file": "settings.env", "add": ["IMAGE_DAYS=10"]}, False),
    ({"file": "settings.env", "add": ['DB_SCHEMAS="extra"']}, True),
    ({"file": "settings.env", "remove": ["SERVER_SSH"]}, True),
])
def test_what_lets_the_agent_see_or_do_more(change, more):
    changes = configrules.normalize([change])
    assert not configrules.wrong(changes) and configrules.more(changes) is more


@pytest.mark.parametrize("change", [
    {"file": "../secrets/x", "add": ["a"]},
    {"file": "app.env", "add": ["a"]},
    {"file": "settings.env", "add": ["WORKER_TOKEN=abc"]},
    {"file": "settings.env", "add": ["SECRETS_DIR=/tmp/x"]},
    {"file": "settings.env", "add": ["TZ=$(id)"]},
    {"file": "settings.env", "add": ['SERVER_DOCKER="rm -rf /"']},
    {"file": "settings.env", "add": ['SERVER_SSH="-oProxyCommand=x"']},
    {"file": "repo-map.md", "add": ["password: abc123"]},
    {"file": "repo-map.md", "add": ["兩行\n第二行"]},
    {"file": "lookups.json", "add": ['"x": {"about": "y"}']},
    {"file": "lookups.json", "add": ['"x": {"about": "y", "argv": ["ssh", "my-host"], "search": "~"}']},
])
def test_what_is_never_written(change):
    assert configrules.wrong(configrules.normalize([change]))


# the computer


def test_writes_keeps_a_backup_and_can_take_it_back(computer, home, tmp_path):
    changes = [{"file": "repos.txt", "add": ["other ~/other"]}, {"file": "settings.env", "add": ["TZ=Asia/Taipei"]}, WORDS]
    result = computer.do(job(changes))
    assert result["state"] == "done", result
    assert read(home, "repos.txt") == "# mine\nsample ~/sample\nother ~/other\n"
    assert read(home, "settings.env") == '# mine\nTZ="Asia/Taipei"\n'
    assert read(home, "personal-words.txt") == "小綠=範例專案\n"
    assert (tmp_path / "state/1-ab/before/repos.txt").read_text() == "# mine\nsample ~/sample\n"
    assert computer.do(job(changes)) == result  # the answer got lost
    assert computer.do(job(changes, do="undo"))["state"] == "undone"
    assert read(home, "repos.txt") == "# mine\nsample ~/sample\n"
    assert not (home / ".config/workbench/personal-words.txt").exists()


def test_lookups_and_the_map(computer, home):
    result = computer.do(job([QUERY, {"file": "repo-map.md", "add": ["新的一行"]}]))
    assert result["state"] == "done", result
    assert json.loads(read(home, "lookups.json"))["disk"]["argv"] == ["ssh", "my-host", "df"]
    assert result["map"] == "新的一行\n"
    assert computer.do(job([{"file": "lookups.json", "remove": ["disk"]}], key="2-ab"))["state"] == "done"
    assert json.loads(read(home, "lookups.json")) == {}


@pytest.mark.parametrize("line", ["all ~", "up /", "keys ~/.config/secrets", "cfg ~/.config/workbench",
                                  "ssh ~/.ssh", "conf ~/.config", "gone ~/nothing"])
def test_folders_that_cannot_be_listed(computer, home, line):
    before = read(home, "repos.txt")
    result = computer.do(job([{"file": "repos.txt", "add": [line]}]))
    assert result["state"] == "failed" and read(home, "repos.txt") == before


def test_nothing_that_needs_a_yes_is_written_without_one(computer, home):
    assert computer.do(job([QUERY], yes=False))["state"] == "failed"
    assert not (home / ".config/workbench/lookups.json").exists()


def test_a_password_is_not_written(computer, home):
    assert computer.do(job([{"file": "repo-map.md", "add": ["用 hunter2 登入"]}]))["state"] == "failed"
    assert computer.do(job([{"file": "lookups.json", "add": [
        '"x": {"about": "y", "argv": ["cat", "~/.config/secrets/a"]}']}], key="2-ab"))["state"] == "failed"


def test_put_back_when_the_workbench_is_not_well_after_it(computer, home):
    computer.well["ok"] = False
    result = computer.do(job([{"file": "repos.txt", "add": ["other ~/other"]}]))
    assert result["state"] == "failed" and "還原" in result["note"] and "中心連不上" in result["note"]
    assert read(home, "repos.txt") == "# mine\nsample ~/sample\n"


def test_not_taken_back_over_a_later_edit(computer, home):
    computer.do(job([WORDS]))
    (home / ".config/workbench/personal-words.txt").write_text("改過了\n")
    assert computer.do(job([WORDS], do="undo"))["state"] == "kept"
    assert read(home, "personal-words.txt") == "改過了\n"


def test_taken_back_once_what_was_in_the_way_is_gone(computer, home):
    computer.do(job([{"file": "personal-words.txt", "add": ["甲"]}]))
    computer.do(job([{"file": "personal-words.txt", "add": ["乙"]}], key="2-ab"))
    assert computer.do(job([], do="undo"))["state"] == "kept"
    assert computer.do(job([], key="2-ab", do="undo"))["state"] == "undone"
    assert computer.do(job([], do="undo"))["state"] == "undone"
    assert not (home / ".config/workbench/personal-words.txt").exists()


def test_a_failure_remembered_by_the_version_before_is_checked_again(computer, home, tmp_path):
    computer.do(job([WORDS]))
    (tmp_path / "state/1-ab/result-undo.json").write_text('{"state": "kept", "note": "之後又改過了"}')
    assert computer.do(job([], do="undo"))["state"] == "undone"


# the center


def test_one_yes_on_the_card_and_it_is_written(store, web, tmp_path):
    card, _ = said(store, "幫我加這個查詢", actions("要加下面這一行。", config=[QUERY]))
    [request] = store.requests(card)
    assert request.scope == "config" and userconfig.take(store) is None
    page = web.get(f"/cards/{card}").text
    assert "要改個人設定嗎" in page and "my-host 的硬碟" in page
    web.post(f"/requests/{request.id}/approve")
    found = web.post("/worker/config/next", headers=TOKEN).json()
    assert found["do"] == "write" and found["yes"] and found["changes"][0]["file"] == "lookups.json"
    (tmp_path / "memory").mkdir(exist_ok=True)
    web.post(f"/worker/config/result/{found['id']}", headers=TOKEN, json={
        "state": "done", "map": "新地圖\n", "lookups": [{"name": "disk", "about": "a", "command": "c"}]})
    assert "✓ 個人設定改好了" in store.turns(card)[-1].text
    assert [x.name for x in store.lookups()] == ["disk"]
    assert (tmp_path / "memory/repo-map.md").read_text() == "新地圖\n"
    web.post(f"/cards/{card}/reply", data={"text": "退回"})
    assert userconfig.take(store)["do"] == "undo"


@pytest.mark.parametrize("source", ["external", "schedule", "agent", "grant"])
def test_only_what_the_user_typed_asks_for_it(store, source):
    card, _ = said(store, "幫我加", actions("好", config=[QUERY]), source=source)
    assert not store.requests(card) and not store.config_changes()


def test_what_cannot_be_written_is_said_at_once(store):
    card, _ = said(store, "幫我加", actions("好", config=[{"file": "settings.env", "add": ["WORKER_TOKEN=x"]}]))
    assert not store.requests(card) and "個人設定沒有改" in store.turns(card)[-1].text


def armed(store, web, *changes):
    card = store.create_card("x", "user")
    web.post(f"/cards/{card}/advanced")
    web.post(f"/cards/{card}/reply", data={"text": "幫我加"})
    assert process_one(store, FakeRun(actions("好", config=list(changes))), now())
    return card


def test_in_high_mode_what_shows_no_more_is_written_without_a_yes(store, web):
    card = armed(store, web, WORDS)
    assert not store.requests(card) and userconfig.take(store)["yes"] is False
    assert store.advanced()[-1].state == "off"


def test_in_high_mode_what_shows_more_still_needs_a_yes(store, web):
    card = armed(store, web, QUERY)
    assert [r.scope for r in store.requests(card)] == ["config"] and userconfig.take(store) is None


def test_the_agent_that_works_in_high_mode_can_only_ask(store, web):
    from app import advanced
    card = store.create_card("x", "user")
    web.post(f"/cards/{card}/reply", data={"text": "用高級模式 ~/sample"})
    job_ = advanced.take(store)
    advanced.finish(store, job_["id"], {"folders": [{"path": "/home/u/sample"}]})
    job_ = advanced.take(store)
    advanced.finish(store, job_["id"], {"state": "done", "summary": "好了", "config": [WORDS]})
    assert [r.scope for r in store.requests(card)] == ["config"] and not store.config_changes()


def test_an_agreed_personal_card_is_written_by_the_system(store):
    card, _ = said(store, "幫我記這個詞", actions("缺", lookups=[{"want": "加個人用語", "scope": "personal", "here": True}]))
    store.settle_request(store.requests(card)[0].id, True)
    run = FakeRun(actions("寫入這一行。", config=[WORDS]))
    assert process_one(store, run, now())
    assert "由我自己改" not in run.calls[0][0] and userconfig.take(store)["yes"] is False
