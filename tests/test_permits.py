"""The rules of the Claude Code settings, and what the user's computer makes of them whatever it is told."""
import json

import pytest

from app.permits import decide, rules_of
from runner import worker
from tests.test_grants import NoLeaks

RULES = {"allow": ["Bash(tool ro *)", "Bash(ls:*)", "Bash(date)", "Bash(tool * --dry-run)"],
         "ask": ["Bash(ssh prod:*)", "Bash(tool ro fetch *)"], "deny": ["Bash(tool ro wipe*)"]}


@pytest.mark.parametrize("command,said", [
    ("tool ro status", "allow"), ("tool ro", "allow"), ("tool  ro   status", "allow"), ("ls", "allow"), ("ls -l", "allow"),
    ("date", "allow"), ("tool rw x --dry-run", "allow"), ("tool ro 'a b'", "allow"),
    ("lsof", "ask"), ("date -s 1", "ask"), ("tool rox", "ask"), ("tool rw x", "ask"), ("ssh prod uptime", "ask"), ("ssh -4 prod x", "ask"),
    ("tool ro fetch a b", "ask"), ("tool ro 'fetch' a", "ask"), ("'tool ro' x", "ask"),
    ("tool ro wipe", "deny"), ("tool ro wipe-all x", "deny"), ("tool ro 'wipe' x", "deny"), ('tool ro w"ip"e x', "deny"),
    ("tool ro a; rm b", "bad"), ("tool ro a && b", "bad"), ("tool ro a | b", "bad"), ("tool ro > a", "bad"), ("tool ro $(b)", "bad"),
    ("tool ro `b`", "bad"), ("tool ro a\nb", "bad"), ("tool ro '; rm b'", "bad"), ("tool ro 'x", "bad"), ("A=1 tool ro x", "bad"),
    ("", "bad"), ("tool ro " + "a" * 1000, "bad")])
def test_what_may_run(command, said):
    assert decide(command, RULES) == said


def test_only_rules_about_commands_count():
    found = rules_of({"permissions": {"defaultMode": "bypassPermissions", "allow": ["Read(//**)", "Bash(ls)", "WebSearch", 1], "deny": "x"}})
    assert found == {"allow": ["Bash(ls)"], "ask": [], "deny": []}
    assert rules_of([]) == rules_of({}) == {"allow": [], "ask": [], "deny": []} and decide("ls", rules_of({})) == "ask"
    assert decide("ls", {"allow": ["Bash"]}) == decide("ls", {"allow": ["Bash(*)"]}) == "allow" and decide("ls", {"deny": ["Bash"], "allow": ["Bash"]}) == "deny"


@pytest.fixture
def computer(tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "CONFIG", tmp_path)
    monkeypatch.setattr(worker, "STATE", tmp_path / "state")
    monkeypatch.setattr(worker, "SETTINGS", tmp_path / "settings.json")
    repo = tmp_path / "sample"
    (repo / "tools").mkdir(parents=True)
    (repo / "tools/host.sh").write_text("#!/bin/sh\necho \"$@\" >> done; echo ran \"$@\"\n")
    (repo / "tools/host.sh").chmod(0o755)
    (tmp_path / "settings.json").write_text(json.dumps({"permissions": {
        "allow": ["Bash(tools/host.sh ro *)", "Bash(cat *)"], "ask": ["Bash(tools/host.sh rw *)"], "deny": ["Bash(tools/host.sh ro no*)"]}}))

    def run(command, repo="sample", **more):
        return worker.look_up({"x": {"run": command, "in": repo, **more}}, NoLeaks(), {"sample": tmp_path / "sample"})
    run.done = lambda: (repo / "done").read_text().splitlines() if (repo / "done").exists() else []
    run.settings = tmp_path / "settings.json"
    return run


def test_what_is_allowed_runs_in_that_repo(computer):
    assert "ran ro a b" in computer("tools/host.sh ro 'a b'") and computer.done() == ["ro a b"]


def test_what_is_not_allowed_does_not_run_whatever_the_center_says(computer):
    for command in ("tools/host.sh ro now", "tools/host.sh rw x", "touch done", "tools/host.sh ro x; touch y", "cat ~/.config/secrets/x"):
        assert "沒有執行" in computer(command), command
    assert "沒有執行" in computer("tools/host.sh ro x", repo="other") and "沒有執行" in computer("tools/host.sh ro x", repo="../sample")
    assert "沒有執行" in computer("tools/host.sh ro now", yes=1) and "沒有執行" in computer("tools/host.sh rw x", yes=True)
    assert computer.done() == []


def test_the_folder_of_the_passwords_is_out_of_reach_however_it_is_written(computer, tmp_path, monkeypatch):
    kept = tmp_path / "home/kept"
    kept.mkdir(parents=True)
    (kept / "key").write_text("private")
    (tmp_path / "sample/link").symlink_to(kept)
    (tmp_path / "sample/note").write_text("fine")
    monkeypatch.setattr(worker, "SECRETS", kept)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    for path in (kept / "key", "../home/kept/key", "../home/./kept//key", "../sample/../home/kept/key", "link/key", "~/kept/key",
                 f"--file={kept}/key", f"-f{kept}/key", "-r x ../home", "-r x /"):
        for more in ({}, {"yes": 1}):
            assert "密碼的資料夾" in computer(f"cat {path}", **more), path
    assert "fine" in computer("cat note") and "fine" in computer("cat ../sample/note")


def test_a_yes_runs_it_once_also_when_the_job_comes_again(computer):
    first = computer("tools/host.sh rw restart", yes=7)
    assert "ran rw restart" in first and computer("tools/host.sh rw restart", yes=7) == first and computer.done() == ["rw restart"]
    computer("tools/host.sh rw restart", yes=8)
    assert len(computer.done()) == 2


def test_cut_off_halfway_it_is_not_started_again(computer, monkeypatch):
    monkeypatch.setattr(worker, "_answer", lambda *_: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        computer("tools/host.sh rw restart", yes=7)
    monkeypatch.undo()


def test_a_marker_without_a_result_says_so(computer, tmp_path):
    computer("tools/host.sh rw restart", yes=7)
    [kept] = (tmp_path / "state/ran").iterdir()
    kept.write_text("")
    assert "沒有再跑一次" in computer("tools/host.sh rw restart", yes=7) and len(computer.done()) == 1


def test_a_change_of_the_settings_holds_at_once_and_a_broken_file_allows_nothing(computer):
    assert "ran" in computer("tools/host.sh ro x")
    for text in ("{broken", "[]", '{"permissions": {}}'):
        computer.settings.write_text(text)
        assert "沒有執行" in computer("tools/host.sh ro x")
    computer.settings.unlink()
    assert "沒有執行" in computer("tools/host.sh ro x")


def test_passwords_in_what_it_prints_are_covered(computer):
    assert "hunter22" not in computer("tools/host.sh ro pw=hunter22")
