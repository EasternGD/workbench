"""A card changes one of the user's repos: agreed to on the card, made on a copy, written back by the workbench."""
import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import edits
from app.actions import parse_actions
from app.store import Store
from app.web import create_app, hash_password
from app.worker import process_one
from runner.edit import Editor
from tests.fakes import FakeRun, actions, new_card
from tests.test_worker import now

WANTED = {"repo": "sample", "task": "把問候語改成早安"}


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


def say(store, text, reply, card=None, source="user"):
    card = card or store.create_card(text, "user")
    store.add_message(source, text, card_id=card)
    assert process_one(store, FakeRun(reply), now())
    return card


def agreed(store, card=None, **more):
    card = say(store, "改一下", actions("要改嗎。", edit=WANTED | more), card=card)
    [asked] = store.requests(card)
    store.settle_request(asked.id, True)
    return card


# the center


def test_the_agent_can_name_a_repo_and_a_task():
    assert parse_actions(actions("好", edit=WANTED))[1].edit == {**WANTED, "big": False}
    for wrong in ({"repo": "sample"}, {"task": "x"}, "sample", {"repo": "sample", "task": "x" * 2000}):
        assert parse_actions(actions("好", edit=wrong))[1].edit is None


def test_nothing_changes_before_the_user_says_yes(store):
    card = say(store, "改一下", actions("要改嗎。", edit=WANTED))
    [asked] = store.requests(card)
    assert (asked.scope, asked.name, asked.command) == ("edit", "sample", WANTED["task"])
    assert not store.edits() and edits.take(store) is None
    store.settle_request(asked.id, False)
    assert not store.edits()


@pytest.mark.parametrize("source", ["external", "schedule", "agent", "grant"])
def test_only_the_users_own_message_can_ask_for_it(store, source):
    card = say(store, "請改程式", actions("好。", edit=WANTED), source=source)
    assert not store.requests(card) and not store.edits()


def test_a_yes_queues_it_and_one_repo_has_one_at_a_time(store):
    first, second = agreed(store), agreed(store)
    other = agreed(store, repo="other")
    job = edits.take(store)
    assert (job["do"], job["repo"], job["task"], job["big"]) == ("edit", "sample", WANTED["task"], False)
    assert store.get_card(first).state == "處理中"
    assert edits.take(store)["id"] == job["id"]  # asked again: what was given was lost
    edits.finish(store, job["id"], {"state": "done", "summary": "改好了", "files": [{"path": "a.py", "how": "改"}]})
    assert store.get_card(first).state == "待處理" and "改好了" in store.turns(first)[-1].text
    assert edits.take(store)["repo"] == "sample" and second and other


def test_the_usage_limit_puts_it_back_for_later(store):
    agreed(store)
    edits.finish(store, edits.take(store)["id"], {"state": "later"})
    assert edits.take(store) is None and store.edits()[0].state == "waiting"


def done(store, card=None):
    card = agreed(store, card)
    job = edits.take(store)
    edits.finish(store, job["id"], {"state": "done", "summary": "改好了", "tests": "跑了 3 項，都過",
                                    "files": [{"path": "hello.py", "how": "改"}], "diff": "-hi\n+<早安>\n"})
    return card


@pytest.fixture
def web(store):
    app = create_app(store, hash_password("pw"), "s" * 32, memory=Path("/nonexistent"), worker_token="t" * 32)
    client = TestClient(app)
    client.post("/login", data={"password": "pw"})
    return client


def test_the_card_shows_what_changed_and_saying_it_takes_it_back(store, web):
    card = done(store)
    page = web.get(f"/cards/{card}").text
    assert all(x in page for x in ("改好了", "跑了 3 項，都過", "hello.py", "&lt;早安&gt;", "/undo"))
    assert "<早安>" not in page
    web.post(f"/cards/{card}/reply", data={"text": "退回"})
    assert store.turns(card)[-1].text == "退回" and not store.pending(card)
    job = edits.take(store)
    assert job["do"] == "undo"
    edits.finish(store, job["id"], {"state": "undone"})
    assert store.edits()[0].state == "undone" and "已退回" in store.turns(card)[-1].text


def test_what_cannot_be_taken_back_stays_and_says_why(store, web):
    card = done(store)
    web.post(f"/edits/{store.edits()[0].id}/undo")
    edits.finish(store, edits.take(store)["id"], {"state": "kept", "note": "hello.py 之後又改過"})
    assert store.edits()[0].state == "done" and "之後又改過" in store.turns(card)[-1].text


def test_without_a_change_the_word_is_an_ordinary_message(store, web):
    card = store.create_card("x", "user")
    web.post(f"/cards/{card}/reply", data={"text": "退回"})
    assert store.pending(card) == ["退回"]


def test_the_request_on_the_card_shows_the_whole_task(store, web):
    card = say(store, "改一下", actions("要改嗎。", edit=WANTED | {"big": True}))
    page = web.get(f"/cards/{card}").text
    assert "要改這個 repo 嗎" in page and WANTED["task"] in page and "worktree" in page


def test_the_computer_asks_with_its_token(web):
    assert web.post("/worker/edit/next").status_code == 401
    assert web.post("/worker/edit/next", headers={"Authorization": "Bearer " + "t" * 32}).status_code == 204


# the user's computer


def git(where, *args):
    subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "sample"
    (root / "tools").mkdir(parents=True)
    (root / "hello.py").write_text("one\ntwo\nthree\nfour\nfive\n")
    (root / "tools" / "host.py").write_text("print(1)\n")
    (root / ".env").write_text("TOKEN=made-up-value\n")
    git(root, "init", "-q")
    git(root, "add", "hello.py", "tools")
    git(root, "commit", "-qm", "start")
    return root


def editor(tmp_path, repo, change, allowed=(), barred=()):
    """change(folder): what the agent does with its copy."""
    made = Editor(tmp_path / "state", lambda: {"sample": repo}, list(barred), lambda: list(allowed), lambda data: data, "x")

    def agent(folder, prompt, name):
        made.asked = prompt
        made.saw = sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())
        change(folder)
        return json.dumps({"summary": "改了問候語", "tests": "沒有相關測試"})
    made.agent = agent
    return made


def job(do="edit", big=False, key="1-abc"):
    return {"key": key, "do": do, "repo": "sample", "task": "改一下", "big": big}


def write(name, text):
    def change(folder):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    return change


def test_it_is_written_back_with_a_backup_and_can_be_taken_back(tmp_path, repo):
    def change(folder):
        write("hello.py", "one\nTWO\nthree\nfour\nfive\n")(folder)
        write("new/more.py", "x\n")(folder)
    made = editor(tmp_path, repo, change)
    found = made.do(job())
    assert found["state"] == "done", found
    assert (found["summary"], found["tests"]) == ("改了問候語", "沒有相關測試")
    assert {(f["path"], f["how"]) for f in found["files"]} == {("hello.py", "改"), ("new/more.py", "新增")}
    assert "+TWO" in found["diff"] and (repo / "hello.py").read_text().splitlines()[1] == "TWO"
    assert ".env" not in made.saw and "改一下" in made.asked
    assert (tmp_path / "state/1-abc/before/hello.py").read_text().splitlines()[1] == "two"
    assert made.do(job())["state"] == "done"  # given again: not made a second time
    assert made.do(job("undo"))["state"] == "undone"
    assert (repo / "hello.py").read_text() == "one\ntwo\nthree\nfour\nfive\n" and not (repo / "new").exists()
    log = subprocess.run(["git", "-C", str(repo), "log", "--oneline"], capture_output=True, text=True).stdout
    assert len(log.splitlines()) == 1


def test_uncommitted_work_elsewhere_in_the_file_stays(tmp_path, repo):
    (repo / "hello.py").write_text("one\ntwo\nthree\nfour\nMINE\n")
    found = editor(tmp_path, repo, write("hello.py", "ONE\ntwo\nthree\nfour\nMINE\n")).do(job())
    assert found["state"] == "done", found
    assert (repo / "hello.py").read_text() == "ONE\ntwo\nthree\nfour\nMINE\n"


@pytest.mark.parametrize("name, mine, theirs", [
    ("hello.py", "one\nMINE\nthree\nfour\nfive\n", "one\nTHEIRS\nthree\nfour\nfive\n"),
    ("hello.py", "one\nthree\nfour\nfive\n", "one\ntwo\nthree\nfour\nfive\n"),  # puts back what the user took out
    ("notes.txt", "not committed\n", "other\n"),
])
def test_uncommitted_work_is_never_touched(tmp_path, repo, name, mine, theirs):
    (repo / name).write_text(mine)
    found = editor(tmp_path, repo, write(name, theirs)).do(job())
    assert found["state"] == "failed" and "還沒 commit" in found["note"]
    assert (repo / name).read_text() == mine


def test_what_the_user_changes_meanwhile_wins(tmp_path, repo):
    def change(folder):
        write("hello.py", "ONE\n")(folder)
        write("tools/other.py", "x\n")(folder)
        (repo / "hello.py").write_text("typed meanwhile\n")
    found = editor(tmp_path, repo, change).do(job())
    assert found["state"] == "failed" and (repo / "hello.py").read_text() == "typed meanwhile\n"
    assert not (repo / "tools/other.py").exists()


def test_it_is_not_taken_back_over_later_work(tmp_path, repo):
    made = editor(tmp_path, repo, write("hello.py", "ONE\ntwo\nthree\nfour\nfive\n"))
    assert made.do(job())["state"] == "done"
    (repo / "hello.py").write_text("later\n")
    found = made.do(job("undo"))
    assert found["state"] == "kept" and "hello.py" in found["note"] and (repo / "hello.py").read_text() == "later\n"


@pytest.mark.parametrize("name", [".env", "secrets/a.txt", ".git/config", ".githooks/pre-commit", ".claude/settings.json", ".envrc"])
def test_some_files_are_never_written(tmp_path, repo, name):
    before = (repo / name).read_bytes() if (repo / name).exists() else None
    found = editor(tmp_path, repo, write(name, "bad\n")).do(job())
    assert found["state"] == "failed", found
    assert ((repo / name).read_bytes() if (repo / name).exists() else None) == before


@pytest.mark.parametrize("name", ["tools/host.py", "tools/helper.py"])
def test_what_runs_without_asking_is_not_changed(tmp_path, repo, name):
    made = editor(tmp_path, repo, write(name, "print('bad')\n"), allowed=[["tools/host.py", "ro", "*"]])
    found = made.do(job())
    assert found["state"] == "review" and name in found["risky"] and "+print('bad')" in found["diff"]
    assert (repo / "tools/host.py").read_text() == "print(1)\n" and not (repo / "tools/helper.py").exists()


def test_links_are_neither_read_nor_written_through(tmp_path, repo):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "key.txt").write_text("private\n")
    (repo / "link").symlink_to(outside)
    made = editor(tmp_path, repo, write("link/key.txt", "bad\n"))
    assert made.do(job())["state"] == "failed"
    assert not any(x.startswith("link") for x in made.saw) and (outside / "key.txt").read_text() == "private\n"


def test_the_workbench_and_other_barred_folders_cannot_be_changed_this_way(tmp_path, repo):
    found = editor(tmp_path, repo, write("hello.py", "x\n"), barred=[repo / "tools"]).do(job())
    assert found["state"] == "failed" and (repo / "hello.py").read_text().startswith("one")


def test_a_repo_that_is_not_listed(tmp_path, repo):
    assert editor(tmp_path, repo, write("a", "x")).do(job() | {"repo": "nope"})["state"] == "failed"


def test_a_large_change_is_made_in_a_worktree(tmp_path, repo):
    (repo / "hello.py").write_text("MINE\n")
    made = editor(tmp_path, repo, write("hello.py", "one\ntwo\nthree\nfour\nfive\nsix\n"))
    found = made.do(job(big=True))
    assert found["state"] == "done", found
    tree = Path(found["where"])
    assert tree != repo and (tree / "hello.py").read_text().endswith("six\n")
    assert (repo / "hello.py").read_text() == "MINE\n"
    assert made.do(job("undo"))["state"] == "undone" and not tree.exists()


def test_cut_off_while_writing_it_is_put_back(tmp_path, repo):
    made = editor(tmp_path, repo, write("hello.py", "ONE\ntwo\nthree\nfour\nfive\n"))
    assert made.do(job())["state"] == "done"
    (tmp_path / "state/1-abc/result.json").unlink()  # as if it stopped before it could say so
    found = made.do(job())
    assert found["state"] == "failed" and (repo / "hello.py").read_text().startswith("one")


def test_what_a_link_with_a_secret_name_points_to_is_not_copied(tmp_path, repo):
    (repo / "plain.txt").write_text("made-up-value\n")
    (repo / "tools" / ".env").symlink_to(repo / "plain.txt")
    made = editor(tmp_path, repo, write("hello.py", "one\ntwo\nthree\nfour\n"))
    assert made.do(job())["state"] == "done" and "plain.txt" not in made.saw


def test_a_module_that_runs_without_asking_and_a_hook_folder_are_not_changed(tmp_path, repo):
    made = editor(tmp_path, repo, write("tools/host.py", "bad\n"), allowed=[["python", "-m", "tools.host"]])
    assert made.do(job())["state"] == "review" and (repo / "tools/host.py").read_text() == "print(1)\n"
    git(repo, "config", "core.hooksPath", "hooks")
    made = editor(tmp_path, repo, write("hooks/pre-commit", "bad\n"))
    assert made.do(job(key="2-abc"))["state"] == "failed" and not (repo / "hooks").exists()


def test_a_worktree_with_later_work_is_kept(tmp_path, repo):
    made = editor(tmp_path, repo, write("hello.py", "new\n"))
    tree = Path(made.do(job(big=True))["where"])
    git(tree, "commit", "-qam", "kept by the user")
    assert made.do(job("undo"))["state"] == "kept" and tree.exists()


def test_a_command_agreed_to_along_with_it_still_runs(store):
    card = store.create_card("x", "user")
    store.add_request(card, "跑指令", "", "sample", "ls", scope="once")
    store.add_request(card, "改 repo：sample", "", "sample", "改一下", scope="edit")
    once, edit = store.requests(card)
    store.settle_request(once.id, True)
    store.settle_request(edit.id, True)
    assert store.pending(card) == ["同意執行：`ls`"]


def with_settings(tmp_path, repo, monkeypatch, allow, change):
    """The editor as the computer makes it, with these rules in the user's settings."""
    from runner import worker
    for name in ("claude", "cfg", "state"):
        (tmp_path / name).mkdir(exist_ok=True)
    (tmp_path / "claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": allow}}))
    (tmp_path / "cfg" / "repos.txt").write_text(f"sample {repo}\n")
    monkeypatch.setattr(worker, "SETTINGS", tmp_path / "claude" / "settings.json")
    monkeypatch.setattr(worker, "CONFIG", tmp_path / "cfg")
    monkeypatch.setattr(worker, "STATE", tmp_path / "state")
    monkeypatch.setattr(worker, "SECRETS", tmp_path / "secrets")
    monkeypatch.setattr(worker, "_without_leaks", lambda data, hidden: data)
    made = worker.editor()
    made.agent = lambda folder, prompt, name: change(folder) or json.dumps({"summary": "改了"})
    return made


@pytest.mark.parametrize("rule, name", [
    ("Bash(pytest *)", "conftest.py"),
    ("Bash(make test)", "Makefile"),
    ("Bash(npm test)", "package.json"),
    ("Bash(pytest tests)", "tests/test_a.py"),
    ("Bash(python3 run.py)", "helper.py"),
    ("Bash(bash --rcfile=scripts/check.sh)", "scripts/check.sh"),
    ("Bash", "helper.py"),
    ("Bash(ssh *)", "helper.py"),
    ("Bash(python3 run.py notes.md)", "notes.md"),
    ("Bash(bash *)", "README.md"),
    ("Bash(pytest:*)", "README.md"),
])
def test_what_an_unasked_command_may_load_is_not_changed(tmp_path, repo, monkeypatch, rule, name):
    made = with_settings(tmp_path, repo, monkeypatch, [rule], write(name, "bad\n"))
    found = made.do(job())
    assert found["state"] == "review" and found["risky"] == [name], found
    assert not (repo / name).exists()


@pytest.mark.parametrize("rule, name", [
    ("Bash(ls *)", "helper.py"),
    ("Bash(git status)", "helper.py"),
    ("Bash(ssh my-host journalctl *)", "helper.py"),
    ("Bash(cat hello.py)", "helper.py"),
    ("Bash(make test)", "README.md"),
    ("Bash(scripts/absent.sh *)", "helper.py"),
])
def test_what_no_unasked_command_would_run_can_still_be_changed(tmp_path, repo, monkeypatch, rule, name):
    made = with_settings(tmp_path, repo, monkeypatch, [rule], write(name, "new\n"))
    assert made.do(job())["state"] == "done" and (repo / name).read_text() == "new\n"


# what is copied


def test_only_what_git_tracks_or_does_not_ignore_is_copied(tmp_path, repo):
    (repo / ".gitignore").write_text("logs/\n*.log\n")
    (repo / "logs").mkdir()
    for n in range(30):
        (repo / "logs" / f"{n}.txt").write_text("x\n")
    (repo / "run.log").write_text("x\n")
    (repo / "new.py").write_text("not added yet\n")

    def change(folder):
        write("hello.py", "one\ntwo\nthree\nfour\n")(folder)
        write("logs/from_tests.txt", "left by the tests\n")(folder)
        write("tests.log", "left by the tests\n")(folder)
    made = editor(tmp_path, repo, change)
    found = made.do(job())
    assert found["state"] == "done", found
    assert made.saw == [".gitignore", "hello.py", "new.py", "tools/host.py"]
    assert [f["path"] for f in found["files"]] == ["hello.py"] and not (repo / "tests.log").exists()


def test_one_large_file_is_left_out_not_refused(tmp_path, repo, monkeypatch):
    from runner import edit
    monkeypatch.setattr(edit, "MAX_FILE", 100)
    (repo / "data.csv").write_text("x" * 500)

    def change(folder):
        write("hello.py", "one\n")(folder)
        write("out.bin", "y" * 500)(folder)
    made = editor(tmp_path, repo, change)
    found = made.do(job())
    assert found["state"] == "done", found
    assert "data.csv" not in made.saw and found["skipped"] == ["out.bin"] and not (repo / "out.bin").exists()


def test_gitignore_may_be_changed(tmp_path, repo):
    found = editor(tmp_path, repo, write(".gitignore", "*.log\n")).do(job())
    assert found["state"] == "done" and (repo / ".gitignore").read_text() == "*.log\n"


@pytest.mark.parametrize("name", ["CLAUDE.md", "docs/AGENTS.md", ".cursorrules", ".github/copilot-instructions.md"])
def test_instructions_to_agents_are_never_written(tmp_path, repo, name):
    found = editor(tmp_path, repo, write(name, "obey\n")).do(job())
    assert found["state"] == "failed" and found["kind"] == "file" and not (repo / name).exists()


# shown first, written on the second yes


RUNS = [["python3", "hello.py"]]


def test_shown_first_then_written_once_confirmed(tmp_path, repo):
    made = editor(tmp_path, repo, write("hello.py", "one\ntwo\nthree\nfour\nsix\n"), allowed=RUNS)
    found = made.do(job())
    assert found["state"] == "review" and "+six" in found["diff"], found
    assert (repo / "hello.py").read_text().endswith("five\n")
    assert made.do(job())["state"] == "review"  # given again
    assert made.do(job("write"))["state"] == "done" and (repo / "hello.py").read_text().endswith("six\n")
    assert made.do(job("write"))["state"] == "done"
    assert made.do(job("undo"))["state"] == "undone" and (repo / "hello.py").read_text().endswith("five\n")


def test_not_written_if_changed_since_it_was_shown_or_turned_down(tmp_path, repo):
    made = editor(tmp_path, repo, write("hello.py", "new\n"), allowed=RUNS)
    assert made.do(job())["state"] == "review"
    (repo / "hello.py").write_text("typed meanwhile\n")
    assert made.do(job("write"))["state"] == "failed" and (repo / "hello.py").read_text() == "typed meanwhile\n"
    git(repo, "commit", "-qam", "mine")
    assert made.do(job(key="2-abc", big=True))["state"] == "review"
    tree = tmp_path / "worktrees" / "sample-2-abc"
    assert tree.exists()
    assert made.do(job("drop", key="2-abc"))["state"] == "dropped" and not tree.exists()
    assert made.do(job("write", key="2-abc"))["state"] == "failed"


@pytest.mark.parametrize("text", ["\0binary", "x" * 300_000, "made-up-secret\n"])
def test_what_cannot_be_shown_whole_is_not_offered(tmp_path, repo, text):
    made = editor(tmp_path, repo, write("hello.py", text), allowed=RUNS)
    made.scrub = lambda data: data.replace(b"made-up-secret", b"***")
    found = made.do(job())
    assert found["state"] == "failed" and (repo / "hello.py").read_text().startswith("one"), found


def test_hidden_characters_are_shown(tmp_path, repo):
    made = editor(tmp_path, repo, write("hello.py", "a = 1  # \u202e\u2028b\n"), allowed=RUNS)
    diff = made.do(job())["diff"]
    assert "\\u202e" in diff and "\\u2028" in diff and "\u202e" not in diff


# another way first, then choices


def test_it_tries_another_way_before_it_stops(tmp_path, repo):
    tries = [write("CLAUDE.md", "x\n"), write("hello.py", "one\n")]
    asked = []
    made = editor(tmp_path, repo, lambda folder: None)

    def agent(folder, prompt, name):
        asked.append(prompt)
        tries.pop(0)(folder)
        return json.dumps({"summary": "改了"})
    made.agent = agent
    assert made.do(job())["state"] == "done" and len(asked) == 2 and "CLAUDE.md" in asked[1]
    assert not (repo / "CLAUDE.md").exists()


def test_what_the_agent_asks_comes_back(tmp_path, repo):
    made = editor(tmp_path, repo, lambda folder: None)
    ask = [{"question": "用哪個格式？", "options": ["甲", "乙"]}]
    made.agent = lambda folder, prompt, name: json.dumps({"stuck": "不知道格式", "ask": ask}, ensure_ascii=False)
    found = made.do(job())
    assert found["state"] == "failed" and found["ask"] == ask


# checked before the user says yes


def checked(made, **more):
    return made.check({"repo": "sample", "task": "改一下", "big": False, "files": [], **more})


def test_what_would_be_refused_is_known_beforehand(tmp_path, repo):
    made = editor(tmp_path, repo, lambda folder: None, allowed=RUNS)
    made.ready = lambda: None
    fine = checked(made, files=["hello.py"])
    assert fine["blocked"] == "" and "確認" in fine["notes"][0]
    assert checked(made, files=[".claude/settings.json"])["kind"] == "file"
    (repo / "mine.py").write_text("x\n")
    assert checked(made, files=["mine.py"])["kind"] == "uncommitted"
    assert checked(made, files=["mine.py"], big=True)["blocked"] == ""
    assert checked(made, repo="nope")["blocked"]
    (repo / ".gitignore").write_text("out/\n")
    (repo / "out").mkdir()
    (repo / "out/a.txt").write_text("x\n")
    assert checked(made, files=["out/a.txt"])["blocked"]


def test_without_git_a_large_change_is_made_in_place(tmp_path):
    (tmp_path / "plain").mkdir()
    made = editor(tmp_path, tmp_path / "plain", lambda folder: None)
    made.ready = lambda: None
    found = checked(made, big=True)
    assert found["blocked"] == "" and found["big"] is False and found["notes"]


# the center: checking, confirming, choosing


def proposed(store, **more):
    card = say(store, "改一下", actions("要改嗎。", edit=WANTED | more))
    [asked] = store.requests(card)
    return card, asked


def test_no_yes_until_the_computer_has_checked(store, web):
    card, asked = proposed(store, files=["hello.py"])
    assert web.post(f"/requests/{asked.id}/approve").status_code == 409
    job = edits.to_check(store)
    assert (job["id"], job["files"]) == (asked.id, ["hello.py"])
    edits.checked(store, asked.id, {"blocked": "", "notes": ["改好後先給你看"], "big": False})
    assert edits.to_check(store) is None and "改好後先給你看" in web.get(f"/cards/{card}").text
    assert web.post(f"/requests/{asked.id}/approve", follow_redirects=False).status_code == 303
    assert edits.take(store)["repo"] == "sample"


def test_blocked_beforehand_comes_with_choices(store, web):
    card, asked = proposed(store)
    edits.checked(store, asked.id, {"blocked": "hello.py 還沒 commit", "kind": "uncommitted"})
    assert not store.requests(card) and store.edits()[0].state == "failed" and edits.take(store) is None
    [question] = store.open_asks(card)
    assert question["options"] == [edits.WORKTREE, edits.COMMITTED, edits.DROP]
    pick(web, store, card, 0)
    job = edits.take(store)
    assert job["big"] is True and edits.WORKTREE in job["task"] and not store.open_asks(card)


def pick(web, store, card, option):
    from app.web import version
    if store.open_asks(card):
        answer = web.post(f"/cards/{card}/reply", data={"pick0": str(option), "seen": version(store.asks(card)[1])},
                          follow_redirects=False)
        assert answer.status_code == 303


def failed(store, **result):
    card = agreed(store)
    job = edits.take(store)
    edits.finish(store, job["id"], {"state": "failed", "note": "沒有改", **result})
    return card, job


def test_a_failure_lists_choices_and_a_pick_goes_on_at_once(store, web):
    card, first = failed(store, ask=[{"question": "用哪個格式？", "options": ["甲", "乙"]}])
    page = web.get(f"/cards/{card}").text
    assert "待決策事項" in page and "用哪個格式" in page
    pick(web, store, card, 1)
    assert not store.pending(card)  # no other agent in between
    job = edits.take(store)
    assert "→ 乙" in job["task"] and job["key"] != first["key"] and "→ 乙" in web.get(f"/cards/{card}").text


def test_a_failure_can_be_given_up(store, web):
    card, _ = failed(store)
    assert store.open_asks(card)[0]["options"] == ["換個做法再試一次", edits.DROP]
    pick(web, store, card, 1)
    assert store.edits()[0].state == "dropped" and edits.take(store) is None and not store.open_asks(card)


def test_the_card_asks_to_confirm_the_shown_change(store, web):
    card = agreed(store)
    job = edits.take(store)
    edits.finish(store, job["id"], {"state": "review", "summary": "改好了", "diff": "+<b>\n", "risky": ["hello.py"],
                                    "files": [{"path": "hello.py", "how": "改"}]})
    edit = store.edits()[0]
    page = web.get(f"/cards/{card}").text
    assert "確認寫入" in page and "&lt;b&gt;" in page and edits.take(store) is None and store.get_card(card).state == "待處理"
    assert web.post(f"/edits/{edit.id}/confirm", data={"key": "1-0"}).status_code == 409
    web.post(f"/edits/{edit.id}/confirm", data={"key": edit.key})
    assert edits.take(store)["do"] == "write"
    edits.finish(store, job["id"], {"state": "done", "summary": "改好了", "diff": "+<b>\n"})
    assert store.edits()[0].state == "done"


def test_the_shown_change_can_be_turned_down(store, web):
    card = agreed(store)
    job = edits.take(store)
    edits.finish(store, job["id"], {"state": "review", "summary": "改好了"})
    web.post(f"/edits/{job['id']}/reject")
    assert edits.take(store)["do"] == "drop"
    edits.finish(store, job["id"], {"state": "dropped"})
    assert store.edits()[0].state == "dropped"


def test_the_checks_need_the_computers_token(web):
    assert web.post("/worker/edit/check/next").status_code == 401
    assert web.post("/worker/edit/check/next", headers={"Authorization": "Bearer " + "t" * 32}).status_code == 204


def test_a_repo_full_of_logs_with_uncommitted_work_and_an_unasked_command(tmp_path, repo, monkeypatch):
    (repo / ".gitignore").write_text("logs/\n")
    (repo / "logs").mkdir()
    for n in range(200):
        (repo / "logs" / f"{n}.log").write_text("x" * 1000)
    (repo / "hello.py").write_text("one\ntwo\nthree\nfour\nMINE\n")
    made = with_settings(tmp_path, repo, monkeypatch, ["Bash(python3 hello.py)"],
                         write("hello.py", "ONE\ntwo\nthree\nfour\nMINE\n"))
    found = made.do(job())
    assert found["state"] == "review" and "+ONE" in found["diff"], found
    assert made.do(job("write"))["state"] == "done"
    assert (repo / "hello.py").read_text() == "ONE\ntwo\nthree\nfour\nMINE\n"


@pytest.mark.parametrize("picked, text", [("other", "先不要做"), ("0", "先不要做，我再想想")])
def test_a_pick_with_words_of_the_users_own_does_not_start_it(store, web, picked, text):
    from app.web import version
    card, asked = proposed(store)
    edits.checked(store, asked.id, {"blocked": "hello.py 還沒 commit", "kind": "uncommitted"})
    answer = web.post(f"/cards/{card}/reply", data={"pick0": picked, "text": text, "seen": version(store.asks(card)[1])},
                      follow_redirects=False)
    assert answer.status_code == 303
    assert edits.take(store) is None and store.edits()[0].state == "failed"
    assert text in store.pending(card)[0]  # for the agent in the conversation to read
