"""What runs for the agent goes by the user's own Claude Code settings; the rest it asks for on the card."""
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.broker import Broker
from app.runclient import RunResult
from app.schedule import tick
from app.store import TZ, Store
from app.web import create_app, hash_password
from app.lookups import MAX_ROUNDS
from app.worker import process_one
from runner import worker
from tests.fakes import FakeRun, actions

NOW = datetime(2026, 12, 27, 15, 0, tzinfo=TZ)
STATUS = {"name": "backup-status", "about": "備份狀態與時間", "command": "host.py ro status"}
LOGS = {"name": "backup-logs", "about": "備份的 log 檔名", "command": "host.py ro log-names"}
RULES = {"allow": ["Bash(tools/host.py ro *)"], "ask": ["Bash(tools/host.py rw:*)"], "deny": ["Bash(rm *)"]}
RESTART = "tools/host.py rw restart"
WANTS = actions("我讀不到主機。", lookups=[{"run": RESTART, "in": "sample", "why": "備份停住了"}])
READS = actions("先查。", lookups=[{"run": "tools/host.py ro status", "in": "sample", "why": "看時間"}])
STATUS_RUN, RESTART_RUN = "sample$ tools/host.py ro status", "sample$ " + RESTART


@pytest.fixture
def store(tmp_path):
    store = Store(str(tmp_path / "w.db"))
    store.set_lookups([STATUS, LOGS])
    store.set_rules(RULES)
    return store


@pytest.fixture
def client(store, tmp_path):
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32, memory=tmp_path), follow_redirects=False)
    client.post("/login", data={"password": "pw"})
    return client


def say(store, *replies, card=None, source="user"):
    card = card or store.create_card("備份上次何時執行", "user")
    store.add_message(source, "備份上次何時執行", card_id=card)
    run = FakeRun(*replies)
    process_one(store, run, NOW)
    return card, run


def grant(store, wanted=WANTS):
    card, _ = say(store, wanted)
    for request in store.requests(card):
        store.settle_request(request.id, True)
    return card


def test_the_agent_is_told_what_may_run(store):
    _, run = say(store, "好")
    prompt = run.calls[0][0]
    assert "- backup-status：備份狀態與時間" in prompt and "不要叫使用者自己跑指令" in prompt
    assert "允許：Bash(tools/host.py ro *)" in prompt and "要問：Bash(tools/host.py rw:*)" in prompt and "禁止：Bash(rm *)" in prompt


def test_a_missing_right_is_asked_for_on_the_card(store, client):
    card, run = say(store, WANTS)
    assert len(run.calls) == 1 and run.lookups == [[]]  # nothing ran
    [request] = store.requests(card)
    assert (request.about, request.command, request.why) == (
        "在 sample 跑這個指令", RESTART, "備份停住了")
    assert store.get_card(card).state == "待處理"
    html = client.get(f"/cards/{card}").text
    assert f"/requests/{request.id}/approve" in html and RESTART in html and "備份停住了" in html and "只算這一次" in html


def test_yes_lets_the_agent_finish_the_question(store, client):
    card, _ = say(store, WANTS)
    [request] = store.requests(card)
    assert client.post(f"/requests/{request.id}/approve").headers["location"] == f"/cards/{card}"
    assert store.get_card(card).state == "處理中" and store.requests(card) == []
    run = FakeRun("上次是 12/25")
    process_one(store, run, NOW)
    assert run.lookups == [[RESTART_RUN]]
    assert store.turns(card)[-1].text == "上次是 12/25"
    assert client.post(f"/requests/{request.id}/approve").status_code == 303  # a second click does nothing
    assert process_one(store, FakeRun(), NOW) is False


def test_no_is_remembered_and_starts_nothing(store, client):
    card, _ = say(store, WANTS)
    client.post(f"/requests/{store.requests(card)[0].id}/reject")
    assert process_one(store, FakeRun(), NOW) is False
    assert store.get_card(card).state == "待處理"
    _, run = say(store, "好", card=card)
    assert run.lookups == [[]]


def test_goes_on_once_after_the_last_answer(store):
    both = actions("缺兩項", lookups=[{"run": RESTART, "in": "sample"}, {"run": "uptime", "in": "sample"}])
    card, _ = say(store, both)
    first, second = store.requests(card)
    store.settle_request(first.id, True)
    assert store.get_card(card).state == "待處理"
    store.settle_request(second.id, False)
    run = FakeRun("好")
    assert process_one(store, run, NOW) and run.lookups == [[RESTART_RUN]]
    assert process_one(store, FakeRun(), NOW) is False


def test_a_yes_is_for_one_time_and_one_card(store):
    a, _ = say(store, WANTS)
    b, _ = say(store, WANTS)
    store.settle_request(store.requests(a)[0].id, True)
    process_one(store, FakeRun("好"), NOW)
    assert store.agreed_runs(a) == [] and len(store.requests(b)) == 1
    say(store, WANTS, card=a)
    assert len(store.requests(a)) == 1  # asked again


def test_the_yes_goes_along_with_its_number_until_it_was_answered(store):
    card = grant(store)
    given = []

    def failing(prompt, **more):
        given.append(more.get("lookups"))
        return RunResult(False, error="boom")
    process_one(store, failing, NOW)
    [held] = store.agreed_runs(card)
    process_one(store, lambda prompt, **more: given.append(more.get("lookups")) or RunResult(True, "好", "s"), NOW + timedelta(minutes=2))
    assert given == [{RESTART_RUN: {"run": RESTART, "in": "sample", "yes": held.id}}] * 2 and store.agreed_runs(card) == []


def test_what_is_allowed_runs_at_once_and_in_the_same_session(store):
    card, run = say(store, READS, "答案")
    assert run.lookups == [[], [STATUS_RUN]] and run.calls[1][1] == "sess-1"
    assert store.turns(card)[-1].text == "答案" and store.requests(card) == []


def test_does_not_go_round_for_ever(store):
    _, run = say(store, *[READS] * 10)
    assert len(run.calls) == MAX_ROUNDS


def test_a_failure_in_the_second_round_is_tried_again(store):
    card, _ = say(store, READS, RunResult(False, error="boom"))
    assert store.get_card(card).state == "處理中" and store.turns(card)[-1].role == "user"


def test_what_the_user_changes_in_the_settings_holds_at_once(store, client):
    assert "Bash(tools/host.py ro *)" in client.get("/settings").text
    store.set_rules({})
    card, run = say(store, READS)
    assert run.lookups == [[]] and len(store.requests(card)) == 1
    store.set_rules({"allow": ["Bash(tools/host.py ro *)"], "deny": ["Bash(tools/host.py ro status)"]})
    card, run = say(store, READS, "好")
    assert store.requests(card) == [] and run.lookups == [[], [STATUS_RUN]]  # the computer says why it does not run


def test_a_command_is_never_cut_short(store):
    long = "tools/host.py rw x " + "a" * 1200
    card, _ = say(store, actions("缺", lookups=[{"run": long, "in": "sample"}]), "好")
    assert store.requests(card) == []


def own(store, parent):
    return [c.id for c in store.children(parent)]


def test_something_not_on_the_list_runs_nothing(store):
    card, _ = say(store, actions("缺", lookups=[{"want": "看 相簿主機 的狀態", "why": "上傳可能停了"},
                                                {"name": "rm -rf", "why": "x"}, "x", {"want": " "}]))
    [request] = store.requests(own(store, card)[0])
    assert (request.about, request.command) == ("看 相簿主機 的狀態", "")
    store.settle_request(request.id, True)
    run = FakeRun("寫法")
    assert process_one(store, run, NOW) and run.lookups == [[]]  # it only says what to change


def test_closing_drops_the_question_and_merging_takes_it_along(store):
    a, _ = say(store, WANTS)
    b = store.create_card("另一張", "user")
    store.merge(a, b)
    assert len(store.requests(b)) == 1
    store.set_status(b, "closed", actor="user")
    assert store.requests(b) == []


def test_tracking_runs_only_what_is_allowed_and_never_asks(store):
    store.add_schedule("track", "備份有沒有在跑", at=NOW)
    run = FakeRun(WANTS)
    tick(store, run, NOW)
    assert run.lookups == [[]]  # would have to be asked: no second round
    store.add_schedule("track", "備份有沒有在跑", at=NOW)
    run = FakeRun(READS, actions("在跑", news=False))
    tick(store, run, NOW)
    assert run.lookups == [[], [STATUS_RUN]]
    card, _ = say(store, WANTS, source="schedule")
    assert store.requests(card) == []


def test_the_computer_says_what_it_offers(store, tmp_path):
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32, memory=tmp_path,
                                   broker=Broker(tmp_path, poll=0.01), worker_token="t" * 32))
    headers = {"Authorization": "Bearer " + "t" * 32}
    client.post("/worker/next", headers=headers, json={"lookups": [LOGS], "rules": {"allow": ["Bash(ls)", "Read(//x)", 3]}})
    assert store.rules() == {"allow": ["Bash(ls)"], "ask": [], "deny": []}
    assert [x.name for x in store.lookups()] == ["backup-logs"]
    client.post("/worker/next", headers=headers, json={})  # an older worker
    assert [x.name for x in store.lookups()] == ["backup-logs"]


def test_says_whether_it_changes_your_settings_or_the_framework(store, client):
    card, _ = say(store, actions("缺", lookups=[
        {"want": "加一項查詢", "scope": "personal"}, {"want": "改畫面", "scope": "framework"}, {"want": "沒說", "scope": "所有"},
        ]))
    cards = [card, *own(store, card)]
    assert {r.about: r.scope for c in cards for r in store.requests(c)} == {
        "加一項查詢": "personal", "改畫面": "framework", "沒說": "personal"}
    html = "".join(client.get(f"/cards/{c}").text for c in cards)
    assert html.count(">改個人設定<") == 2 and html.count(">改框架<") == 1 and "由系統寫入" in html
    for request in [r for c in cards for r in store.requests(c)]:
        store.settle_request(request.id, True)
    assert "正在改" in client.get(f"/cards/{card}").text


def test_yes_to_your_settings_is_not_yes_to_the_framework(store):
    a, _ = say(store, actions("缺", lookups=[{"want": "通知", "scope": "personal"}]))
    b, _ = say(store, actions("缺", lookups=[{"want": "通知", "scope": "framework"}]))
    [a], [b] = own(store, a), own(store, b)
    store.settle_request(store.requests(a)[0].id, True)
    assert [r.scope for r in store.requests(b)] == ["framework"]


def test_an_older_database_gets_the_column(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    Store(path)
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE grants DROP COLUMN scope")
        db.execute("INSERT INTO grants (card_id, name, about, command, why, state, created_at) VALUES (1,'x','x','x','','approved','')")
    assert Store(path).grant(1).scope == "personal"


# on the user's computer

@pytest.fixture
def offered(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "CONFIG", tmp_path)

    def write(**argv):
        (tmp_path / "lookups.json").write_text(json.dumps(
            {name: {"about": name, "argv": a} for name, a in argv.items()}))
    return write


class NoLeaks:
    def __init__(self, bad=b"hunter22"):
        self.bad = bad

    def find(self, repos):
        pass

    def leaky(self, contents):
        return {k for k, v in contents.items() if self.bad in v}

    def obvious(self):
        return lambda data: self.bad in data


def test_runs_only_what_is_in_the_users_own_file(offered):
    offered(hello=["echo", "hi", "there"])
    [offer] = worker.offers()
    assert offer == {"name": "hello", "about": "hello", "command": "echo hi there"}
    out = worker.look_up({"hello": "echo hi there"}, NoLeaks())
    assert "### hello" in out and "hi there" in out
    for wanted in ({"hello": "echo something else"}, {"other": "id"}):
        out = worker.look_up(wanted, NoLeaks())
        assert "沒有執行" in out and "uid=" not in out


def test_lines_with_credentials_are_left_out(offered):
    offered(log=["printf", "start\\npw=hunter22\\nend\\n"])
    [command] = [o["command"] for o in worker.offers()]
    out = worker.look_up({"log": command}, NoLeaks())
    assert "start" in out and "end" in out and "hunter22" not in out and "已遮住" in out


def test_a_credential_across_lines_hides_everything(offered):
    offered(log=["printf", "hunter\\n22 rest"])
    [command] = [o["command"] for o in worker.offers()]
    assert "rest" not in worker.look_up({"log": command}, NoLeaks(b"hunter\n22"))


def test_failures_and_long_output_are_told(offered, monkeypatch):
    offered(bad=["sh", "-c", "echo no route >&2; exit 5"], long=["seq", "1", "20000"], slow=["sleep", "9"],
            gone=["/no/such/program"])
    monkeypatch.setattr(worker, "LOOKUP_TIMEOUT", 0.3)
    commands = {o["name"]: o["command"] for o in worker.offers()}
    out = {n: worker.look_up({n: c}, NoLeaks()) for n, c in commands.items()}
    assert "失敗" in out["bad"] and "no route" in out["bad"]
    assert "\n\n" not in out["long"].partition("省略")[2] and out["long"].rstrip().endswith("20000") and len(out["long"]) < worker.LOOKUP_MAX + 500 and "前面省略" in out["long"]
    assert "逾時" in out["slow"] and "失敗" in out["gone"]


def test_no_file_or_a_broken_one_offers_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "CONFIG", tmp_path)
    assert worker.offers() == []
    (tmp_path / "lookups.json").write_text("{nope")
    assert worker.offers() == []


def test_results_reach_the_agent_with_the_question(offered, monkeypatch, tmp_path):
    offered(hello=["echo", "hi"])
    seen = []
    monkeypatch.setattr(worker, "cover", lambda: ({}, [], []))
    monkeypatch.setattr(worker, "_sources", lambda: ({}, NoLeaks()))
    monkeypatch.setattr(worker, "_run", lambda argv, name, prompt, files, cancel: seen.append(prompt.decode())
                        or subprocess.CompletedProcess(argv, 0, b'{"result": "ok"}', b""))
    import threading
    worker.execute({"id": "x" * 12, "prompt": "問題", "lookups": {"hello": "echo hi"}}, threading.Event())
    assert "問題" in seen[0] and "### hello" in seen[0] and "hi" in seen[0]


# searching a folder of logs: the agent says what to find and in which files

def test_what_to_find_goes_along_with_a_granted_search(store):
    wants = actions("找", lookups=[{"name": "backup-logs", "find": "disk  full", "files": "*.log"},
                                  {"name": "backup-logs", "find": "-x"}, {"name": "backup-status"}])
    given = []
    run = FakeRun(wants, "答案")

    def spy(prompt, **more):
        given.append(more.get("lookups"))
        return run(prompt, **more)
    card = store.create_card("找錯誤", "user")
    store.add_message("user", "找錯誤", card_id=card)
    process_one(store, spy, NOW)
    assert given[-1] == {"backup-status": STATUS["command"], "backup-logs": {
        "command": LOGS["command"], "queries": [{"find": "disk  full", "files": "*.log"}, {"find": "-x"}]}}
    assert "find" in run.calls[0][0]  # the agent is told how


@pytest.fixture
def logs(tmp_path, monkeypatch):
    folder = tmp_path / "app logs"
    (folder / "backup").mkdir(parents=True)
    (folder / "job_1.log").write_text("start\nDisk full\npw=hunter22 disk\nend\n")
    (folder / "backup" / "job_0.log").write_text("disk ok\n")
    (folder / "other.txt").write_text("disk other\n")
    (tmp_path / "outside.log").write_text("disk outside\n")
    (folder / "link.log").symlink_to(tmp_path / "outside.log")
    monkeypatch.setattr(worker, "CONFIG", tmp_path)

    def write(search=str(folder), argv=("sh", "-c"), types=None):
        entry = {"about": "工作的 log", "argv": list(argv), "search": search, **({"types": types} if types else {})}
        (tmp_path / "lookups.json").write_text(json.dumps({"logs": entry}))
        [offer] = worker.offers()
        return offer

    def search(*queries, types=None):
        command = write(types=types)["command"]
        return worker.look_up({"logs": {"command": command, "queries": list(queries)}}, NoLeaks())
    search.write, search.folder = write, folder
    return search


def test_the_user_sees_which_folder_may_be_searched(logs):
    offer = logs.write("~/app/logs", ["ssh", "my-host"])
    assert "~/app/logs" in offer["command"] and "ssh my-host" in offer["command"]
    assert "find" in offer["about"]


def test_searches_the_folder_and_below_and_nothing_else(logs):
    out = logs({"find": "disk"})
    assert "job_1.log:2:Disk full" in out and "backup/job_0.log:1:disk ok" in out and "other.txt" not in out
    assert "outside" not in out
    out = logs({"find": "disk", "files": "job_*"})
    assert "job_0" in out and "job_1" in out


def test_a_line_with_a_credential_cannot_be_told_from_no_match(logs):
    assert "hunter22" not in logs({"find": "disk"})
    hit, miss = logs({"find": "pw=h"}), logs({"find": "pw=z"})
    assert "沒有符合" in hit and hit.replace("pw=h", "pw=z") == miss


def test_what_the_agent_says_is_never_run(logs):
    mark = logs.folder / "made"
    for text in (f"'; touch '{mark}' #", f"$(touch '{mark}')", "-f/etc/passwd"):
        logs({"find": text, "files": text})
        logs({"find": text})
    assert not mark.exists()


def test_a_search_says_what_is_wrong(logs):
    assert "find" in logs()  # agreed to, but nothing to find yet
    assert "find" in logs({"files": "*"})
    assert "沒有符合" in logs({"find": "disk.*full"})  # plain words, not a pattern
    assert "Disk full" in logs({"find": "nowhere|disk full"})
    command = logs.write()["command"]
    logs.write("/no/such/folder")
    assert "沒有執行" in worker.look_up({"logs": {"command": command, "queries": [{"find": "a"}]}}, NoLeaks())
    command = logs.write("/no/such/folder")["command"]
    assert "失敗" in worker.look_up({"logs": {"command": command, "queries": [{"find": "a"}]}}, NoLeaks())


def test_a_search_is_not_held_to_a_number_of_lines(logs):
    (logs.folder / "job_1.log").write_text("".join(f"row {i}\n" for i in range(1000)))
    out = logs({"find": "row"})
    assert ":row 0\n" in out and ":row 999" in out and "省略" not in out
    (logs.folder / "job_1.log").write_text("".join(f"row {i} {'x' * 100}\n" for i in range(3000)))
    out = logs({"find": "row"})
    assert "省略" in out and len(out.encode()) < worker.SEARCH_EACH + 1000


def test_a_search_skips_credential_files_and_folders(logs):
    kept_out = [".env", "app.ENV", ".git/config", "backup/.git/config", "secrets/db.txt", ".ssh/id", "ID_RSA", "api.token"]
    for name in kept_out:
        (logs.folder / name).parent.mkdir(parents=True, exist_ok=True)
        (logs.folder / name).write_text("DB_PASSWORD=Summer2026x\n")
    for files in ("*", ".env", "config", "*.ENV"):
        assert "Summer2026x" not in logs({"find": "Summer", "files": files}, types=["*"]).partition("\n完成")[2]
    assert "Summer2026x" not in logs({"find": "DB_", "files": "*"}, types=["*"])


def test_a_long_result_says_nothing_about_the_lines_left_out(logs):
    (logs.folder / "job_1.log").write_text(
        "".join(f"row {i}\n" for i in range(9000)) + "password = 'hunter22' " + "y" * 3000 + "\n")

    def shown(guess):
        return logs({"find": f"= '{guess}|row", "files": "job_1*"}).replace(f"= '{guess}|", "")
    assert shown("h") == shown("q")


def test_a_search_that_did_not_finish_is_not_called_no_match(logs, monkeypatch):
    command = logs.write(argv=["/no/such/program"])["command"]
    out = worker.look_up({"logs": {"command": command, "queries": [{"find": "a"}]}}, NoLeaks())
    assert "失敗" in out and "沒有符合" not in out
    command = logs.write("/no/such/folder", ["bash", "-c"])["command"]
    out = worker.look_up({"logs": {"command": command, "queries": [{"find": "a"}]}}, NoLeaks())
    assert "失敗" in out and "沒有符合" not in out
    command = logs.write(argv=["sh", "-c", "exit 124"])["command"]
    out = worker.look_up({"logs": {"command": command, "queries": [{"find": "a"}]}}, NoLeaks())
    assert "逾時" in out and "沒有符合" not in out


def test_a_very_long_line_is_shown_cut_short(logs):
    (logs.folder / "job_1.log").write_text("ERROR " + "z" * 150_000 + "\n")
    out = logs({"find": "ERROR"})
    assert "job_1.log:1:ERROR" in out and "沒有符合" not in out and "太長" in out


def test_searches_beyond_the_limit_are_told_not_dropped(store):
    wants = actions("找", lookups=[{"name": "backup-logs", "find": f"word{i}"} for i in range(7)])
    given, run = [], FakeRun(wants, "答案")

    def spy(prompt, **more):
        given.append(more.get("lookups"))
        return run(prompt, **more)
    card = store.create_card("找錯誤", "user")
    store.add_message("user", "找錯誤", card_id=card)
    process_one(store, spy, NOW)
    asked = given[-1]["backup-logs"]
    assert len(asked["queries"]) == 5 and asked["skipped"] == 2
    assert "5 組" in run.calls[0][0]


def test_the_computer_says_which_searches_were_not_run(logs):
    command = logs.write()["command"]
    out = worker.look_up({"logs": {"command": command, "queries": [{"find": "disk"}], "skipped": 2}}, NoLeaks())
    assert "有 2 組沒有查" in out


def test_several_broad_searches_are_each_held_to_a_limit(logs):
    (logs.folder / "job_1.log").write_text("".join(f"row {i} {'x' * 100}\n" for i in range(3000)))
    out = logs(*[{"find": "row"}] * 5)
    assert out.count("太長") == 5 and len(out.encode()) < 5 * worker.SEARCH_EACH + 2000


def results(out):
    """A reply without the line that repeats what was asked."""
    return out.split("\n", 4)[-1].partition("\n")[2]


def test_only_log_files_unless_the_user_lists_more(logs):
    (logs.folder / "a.csv").write_text("disk csv\n")
    assert "other.txt" not in logs({"find": "disk"})
    for files in ("*.txt", "other*", "*"):
        assert "disk other" not in logs({"find": "disk", "files": files})  # the agent cannot widen
    out = logs({"find": "disk"}, types=["*.log", "*.txt"])
    assert "disk other" in out and "Disk full" in out and "disk csv" not in out
    out = logs({"find": "disk", "files": "other*"}, types=["*.log", "*.txt"])
    assert "disk other" in out and "Disk full" not in out


def test_the_file_types_are_agreed_to_and_a_change_asks_again(logs):
    before = logs.write()["command"]
    after = logs.write(types=["*.log", "*.txt"])["command"]
    assert "*.log" in before and "*.txt" not in before and "*.txt" in after
    out = worker.look_up({"logs": {"command": before, "queries": [{"find": "disk"}]}}, NoLeaks())
    assert "沒有執行" in out and "disk other" not in out


KEY = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEAfake0body\n-----END RSA PRIVATE KEY-----\n"


@pytest.mark.parametrize("key", [KEY, KEY.partition("\n")[2], KEY.rpartition("-----END")[0],
                                 KEY.replace("RSA", "OPENSSH"), "PuTTY-User-Key-File-2: ssh-rsa\nAAAAfake0body\n"])
def test_a_file_with_a_private_key_is_not_searched_at_all(logs, key):
    (logs.folder / "key.log").write_text("hello\n" + key + "bye\n")
    for find in ("hello", "fake0body", "PRIVATE|PuTTY", "a|e|o"):
        out = logs({"find": find, "files": "key*"})
        assert results(out) == results(logs({"find": "nowhere", "files": "key*"}))
        assert "key.log" not in results(out) and "1 個檔案" in out


def test_a_file_that_cannot_be_checked_counts_as_having_a_key(logs, monkeypatch, tmp_path):
    monkeypatch.setattr(worker, "SEARCH_FILE_MAX", 20, raising=False)
    (logs.folder / "big.log").write_text("hello " * 10)
    out = logs({"find": "hello", "files": "big*"})
    assert "big.log" not in results(out) and "1 個檔案" in out
    monkeypatch.undo()
    monkeypatch.setattr(worker, "CONFIG", tmp_path)
    fake(tmp_path, monkeypatch, "head", "exit 1")  # cannot be read to the end
    out = logs({"find": "hello", "files": "big*"})
    assert "big.log" not in results(out)


def fake(tmp_path, monkeypatch, name, script):
    (tmp_path / "bin").mkdir(exist_ok=True)
    (tmp_path / "bin" / name).write_text("#!/bin/sh\n" + script + "\n")
    (tmp_path / "bin" / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")


def test_the_search_runs_at_low_priority(logs, monkeypatch, tmp_path):
    seen = tmp_path / "seen"
    real = shutil.which("grep")
    fake(tmp_path, monkeypatch, "grep", f'echo "grep $(nice)" >> {seen}; exec {real} "$@"')
    fake(tmp_path, monkeypatch, "ionice", f'echo "ionice $1" >> {seen}; shift; exec "$@"')
    assert "Disk full" in logs({"find": "disk"})
    said = seen.read_text()
    assert "ionice -c3" in said and "grep 19" in said
    fake(tmp_path, monkeypatch, "ionice", "exit 1")  # there is none that works
    assert "Disk full" in logs({"find": "disk"})


COMMON_FORMS = [
    "password=V4lue", "password: V4lue", "PASSWORD = V4lue", "db_password=V4lue", "DB_Password: V4lue",
    "passwd=V4lue", "passwd: V4lue", "pwd=V4lue", "pwd: V4lue", "login pw ok pwd=V4lue",
    "secret=V4lue", "secret: V4lue", "client_secret=V4lue", "secret_key=V4lue",
    "token=V4lue", "token: V4lue", "access_token=V4lue", '{"token": "V4lue"}', "{'password': 'V4lue'}",
    'body {\\"api_key\\": \\"V4lue\\"}', "api_key=V4lue", "api_key: V4lue", "X_API_KEY=V4lue", "apikey=V4lue", "api-key: V4lue",
    "Authorization: Bearer V4lue", "authorization: bearer V4lue", "{'Authorization': 'Bearer V4lue'}",
    "https://someone:V4lue@host.example/x", "redis://:V4lue@host.example:6379", "postgres://u:V4l@ue@host.example/db",
]


@pytest.mark.parametrize("form", COMMON_FORMS)
def test_common_ways_of_writing_a_password_are_left_out(logs, form):
    (logs.folder / "job_1.log").write_text(f"before\n12:00 {form} end\nafter\n")
    out = logs({"find": "before|after|end", "files": "job_1*"})
    assert "before" in out and "after" in out and "V4l" not in out and "job_1.log:2:" not in out


def test_ordinary_lines_stay(logs):
    (logs.folder / "job_1.log").write_text("token expired\nsee https://host.example:8080/a@b\nprice: 12\n")
    out = logs({"find": "token|see|price", "files": "job_1*"})
    assert all(f"job_1.log:{n}:" in out for n in (1, 2, 3))


def test_around_the_limit_a_right_and_a_wrong_guess_read_the_same(logs, monkeypatch):
    monkeypatch.setattr(worker, "SEARCH_EACH", 1000, raising=False)
    monkeypatch.setattr(worker, "SEARCH_MAX", 1000, raising=False)
    seen = set()
    for count in range(25, 60):
        rows = [f"row {i:04}\n" for i in range(count)]
        rows.insert(count // 2, "password=hunter22\n")
        (logs.folder / "job_1.log").write_text("".join(rows))
        right, wrong = (results(logs({"find": f"password={c}|row", "files": "job_1*"})) for c in "hq")
        assert right == wrong
        seen.add("省略" in logs({"find": "row", "files": "job_1*"}))
    assert seen == {True, False}  # both sides of the limit were tried


def test_all_searches_of_one_answer_share_a_limit(store):
    wants = actions("找", lookups=[{"name": "backup-logs", "find": f"word{i}"} for i in range(5)])
    given, run = [], FakeRun(wants, wants, wants, "答案")

    def spy(prompt, **more):
        given.append(more.get("lookups"))
        return run(prompt, **more)
    card = store.create_card("找錯誤", "user")
    store.add_message("user", "找錯誤", card_id=card)
    process_one(store, spy, NOW)
    asked = [g["backup-logs"] for g in given if g]
    assert [len(a["queries"]) for a in asked] == [5, 5, 0] and asked[-1]["skipped"] == 5


def test_the_computer_says_how_many_were_left_for_lack_of_room(logs):
    command = logs.write()["command"]
    out = worker.look_up({"logs": {"command": command, "queries": [], "skipped": 4}}, NoLeaks())
    assert "有 4 組沒有查" in out and "要附 find" not in out


def test_how_long_a_search_takes_says_nothing_about_a_password(logs, monkeypatch):
    monkeypatch.setattr(worker, "SEARCH_TIMEOUT", 3)
    (logs.folder / "job_1.log").write_text("".join(f"password=hunter2{'qzjxkvbw' * 6}{i}\n" for i in range(20)))

    def said(guess):
        find = rf"^password={guess}(.*)(.*)(.*)(.*)\4\3\2\1[^0-z]?$"
        return results(logs({"find": find, "files": "job_1*"}))
    assert said("h") == said("z")


@pytest.mark.parametrize("code", [124, 137, 255, 1])
def test_a_search_cut_off_shows_no_half_line(logs, code):
    cut = f"printf './a.log:1:fine\\n./a.log:2:req postgres://admin:S3cretPw'; exit {code}"
    command = logs.write(argv=["sh", "-c", cut])["command"]
    out = worker.look_up({"logs": {"command": command, "queries": [{"find": "req"}]}}, NoLeaks())
    assert "S3cretPw" not in out and "沒有符合" not in out


def test_a_line_still_being_written_is_not_searched(logs):
    (logs.folder / "job_1.log").write_text("req ok\nreq postgres://admin:S3cretPw")
    out = logs({"find": "req", "files": "job_1*"})
    assert "req ok" in out and "S3cretPw" not in out


def test_nothing_the_agent_wrote_reaches_the_login_shell(logs, tmp_path):
    sent = tmp_path / "sent"
    command = logs.write(argv=["sh", "-c", f'printf %s "$0" > {sent}'])["command"]
    worker.look_up({"logs": {"command": command, "queries": [{"find": "x'; id #\\", "files": "*\\"}]}}, NoLeaks())
    # only what every shell, fish and csh too, reads the same way
    assert re.fullmatch(r"[A-Za-z0-9+/=| -]+", sent.read_text())


@pytest.mark.parametrize("content", [b"disk full\n\x00\n", b"disk full \xa4\xa4\n", "disk full\n".encode("utf-16")])
def test_a_log_with_odd_bytes_is_still_searched(logs, content):
    (logs.folder / "job_1.log").write_bytes(content)
    out = logs({"find": "disk", "files": "job_1*"})
    assert "job_1.log:1:" in out and "disk full" in out and "\x00" not in out


def test_a_key_in_utf_16_is_still_found(logs):
    (logs.folder / "key.log").write_bytes(("hello\n" + KEY).encode("utf-16"))
    assert "key.log" not in results(logs({"find": "hello", "files": "key*"}))


def test_many_password_lines_do_not_all_go_to_the_slow_check(logs):
    (logs.folder / "job_1.log").write_text("row first\n" + "row password=V4lue\n" * 50_000)
    command = logs.write()["command"]

    class Counting(NoLeaks):
        lines = 0

        def leaky(self, contents):
            self.lines += len(contents)
            return super().leaky(contents)
    hidden = Counting()
    out = worker.look_up({"logs": {"command": command, "queries": [{"find": "row", "files": "job_1*"}]}}, hidden)
    assert "row first" in out and "V4lue" not in out and hidden.lines < 100


def test_searches_do_not_crowd_out_what_has_to_be_asked(store):
    wants = actions("找", lookups=[{"name": "backup-logs", "find": f"word{i}"} for i in range(5)]
                    + [{"name": "backup-logs"}] * 5 + [{"run": RESTART, "in": "sample"}, {"want": "看相簿主機"}])
    card, _ = say(store, *[wants] * MAX_ROUNDS)  # to the last round
    assert [r.command for r in store.requests(card)] == [RESTART]
    assert [r.about for c in own(store, card) for r in store.requests(c)] == ["看相簿主機"]


def sent_back(logs, tmp_path, find):
    """What the other machine sends for a search: how much it is decides how long the search takes."""
    sent = tmp_path / "sent"
    command = logs.write(argv=["sh", "-c", f'eval "$0" > {sent}; code=$?; cat {sent}; exit $code'])["command"]
    worker.look_up({"logs": {"command": command, "queries": [{"find": find, "files": "job_1*"}]}}, NoLeaks())
    return sent.read_bytes()


def test_password_lines_are_gone_before_the_words_are_looked_for(logs, tmp_path):
    (logs.folder / "job_1.log").write_text("req ok\n" + "req password=hunter2secret\n" * 1000 + "req end\n")
    right, wrong = (sent_back(logs, tmp_path, f"password=h{c}|req ok") for c in "uz")
    assert right == wrong and b"hunter2" not in sent_back(logs, tmp_path, "req")
    assert b"job_1.log:1002:req end" in sent_back(logs, tmp_path, "req")  # numbered as in the file


@pytest.mark.parametrize("form", COMMON_FORMS)
def test_every_common_form_is_already_left_out_on_the_other_machine(logs, tmp_path, form):
    (logs.folder / "job_1.log").write_text(f"before\n12:00 {form} end\nafter\n")
    out = sent_back(logs, tmp_path, "before|after|end|12:00")
    assert b"before" in out and b"after" in out and b"V4l" not in out


def test_the_newest_file_comes_last_and_is_what_a_long_result_keeps(logs):
    for n, name in enumerate(["z.log", "m.log", "a b.log"]):
        (logs.folder / name).write_text(f"row {name}\n" + "row filler\n" * (1 if n else 9000))
        os.utime(logs.folder / name, (1_000_000 + n, 1_000_000 + n))
    out = logs({"find": "row"})
    assert "太長" in out and out.index("row m.log") < out.index("row a b.log") and "row z.log" not in out


def test_a_folder_that_cannot_be_read_is_still_not_called_complete(logs):
    (logs.folder / "closed").mkdir()
    (logs.folder / "closed").chmod(0)
    try:
        assert "失敗" in logs({"find": "disk"})
    finally:
        (logs.folder / "closed").chmod(0o700)


def answered(store, run, source="user", text="查錯誤", card=None, now=NOW):
    given = []
    card = card or store.create_card("查錯誤", "user")
    store.add_message(source, text, card_id=card)
    process_one(store, lambda prompt, **more: given.append(more.get("lookups")) or run(prompt, **more), now)
    return card, given


def test_the_same_question_again_searches_at_once(store):
    wants = actions("找", lookups=[{"name": "backup-logs", "find": "disk", "files": "a*"}])
    search = {"backup-logs": {"command": LOGS["command"], "queries": [{"find": "disk", "files": "a*"}]}}
    card, given = answered(store, FakeRun(wants, "答案"))
    assert given == [None, search]
    assert answered(store, FakeRun("答案"), card=card)[1] == [search]  # no asking what to look for
    assert answered(store, FakeRun("答案"), card=card, text="別的")[1] == [None]
    assert answered(store, FakeRun("答案"))[1] == [None]  # another card
    assert answered(store, FakeRun("答案"), card=card, now=NOW + timedelta(days=1))[1] == [None]  # words may hold a date
    store.set_lookups([])
    assert answered(store, FakeRun("答案"), card=card)[1] == [None]  # taken off the list
    card, given = answered(store, FakeRun(READS, "答案"), text="狀態")
    again = [{STATUS_RUN: {"run": "tools/host.py ro status", "in": "sample"}}]
    assert given == [None, *again] and answered(store, FakeRun("答案"), card=card, text="狀態")[1] == again
    store.set_rules({})
    assert answered(store, FakeRun("答案"), card=card, text="狀態")[1] == [None]


def test_what_was_found_is_sent_before_the_agent_starts(offered, monkeypatch):
    offered(hello=["echo", "hi"])
    order = []
    monkeypatch.setattr(worker, "cover", lambda: ({}, [], []))
    monkeypatch.setattr(worker, "_sources", lambda: ({}, NoLeaks()))

    def post(path, body=None, timeout=40):
        order.append((path, body["text"]))
        raise OSError("away")  # does not matter to the answer
    monkeypatch.setattr(worker, "_post", post)
    monkeypatch.setattr(worker, "_run", lambda argv, *_: order.append("agent")
                        or subprocess.CompletedProcess(argv, 0, b'{"result": "ok"}', b""))
    import threading
    assert worker.execute({"id": "x" * 12, "prompt": "問題", "lookups": {"hello": "echo hi"}}, threading.Event())["ok"]
    [(path, text)] = [x for x in order if x != "agent"]
    assert path == "/worker/found/" + "x" * 12 and "hi" in text


def test_what_was_found_is_shown_while_the_agent_writes(store, tmp_path):
    import threading
    import time
    broker = Broker(tmp_path)
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32, memory=tmp_path, broker=broker, worker_token="t"))
    client.post("/login", data={"password": "pw"})
    card, other = store.create_card("查錯誤", "user"), store.create_card("別的", "user")
    store.add_message("user", "查錯誤", card_id=card)
    work = threading.Thread(target=process_one, args=(store, broker.run, NOW))
    work.start()
    key = {"Authorization": "Bearer t"}
    job = client.post("/worker/next", json={}, headers=key).json()
    client.post(f"/worker/found/{job['id']}", json={"text": "### x\n1: <disk> full"}, headers=key)
    assert "1: &lt;disk&gt; full" in client.get(f"/cards/{card}").text
    assert "disk" not in client.get(f"/cards/{other}").text
    assert client.post(f"/worker/found/{job['id']}", json={"text": "x"}, headers={"Authorization": "Bearer no"}).status_code == 401
    client.post(f"/worker/result/{job['id']}", json={"ok": True, "text": "答案", "ran": "### x\n1: <disk> full"}, headers=key)
    work.join(5)
    page = client.get(f"/cards/{card}").text
    assert "答案" in page and "&lt;disk&gt;" not in page and "查到的原文" in page  # still there to open
    store.add_message("user", "再來", card_id=card)
    work = threading.Thread(target=process_one, args=(store, broker.run, NOW))
    work.start()
    while not (job := client.post("/worker/next", json={}, headers=key)).content:
        time.sleep(0.01)
    assert "&lt;disk&gt;" not in client.get(f"/cards/{card}").text  # nothing left over
    client.post(f"/worker/result/{job.json()['id']}", json={"ok": True, "text": "好"}, headers=key)
    work.join(5)
