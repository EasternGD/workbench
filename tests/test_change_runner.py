"""The computer's side of a change to the workbench, with real git and stand-ins for docker, the agent and the center."""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from runner import change
from runner.change import Changer, Later, Line, Paused, Stop, bring_back, essence, guarded, read_answer, serve

STEP = {"do": "按它", "see": "變紅", "wrong": "沒變", "act": [{"click": "b"}], "expect": [{"visible": "b"}]}
SHEET = {"can": ["可以查主機"], "reach": ["只有一個資料夾"],
         "untested": ["沒有連過真的主機"], "check": {"setup": [], "ask": "查一次", "do": "看結果", "see": "有一行"}}
DONE = {"summary": "多了按鈕", "try": [STEP], "cannot_try": ["都試得到"], "sheet": SHEET, "commit": "feat: a button", "first": True}
QUICK = {"summary": "多了按鈕", "commit": "feat: a button"}  # what is not to be tried first
PNG = b"\x89PNG\r\n\x1a\nrest"
JOB = {"id": 7, "do": "building", "slot": 2, "about": "加按鈕", "why": "好用", "talk": "[user] 加", "wish": "", "commit": "",
       "reviewed": False, "urgent": 2, "others": []}


def git(where, *args):
    return subprocess.run(["git", "-C", str(where), "-c", "user.name=x", "-c", "user.email=x@example.com", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


class Fake(Changer):
    """agent: what it does to the files each round, and what it answers."""

    def __init__(self, *args, agent=(), tests=(), up=True):
        super().__init__(*args)
        self.agent, self.tests, self.up = list(agent), list(tests), up
        self.scripts, self.prompts, self.tested_at = [], [], []
        self.walks, self.reviews, self.reviewed, self.asked = [], [], [], []
        self.reproduces = lambda tests: set(tests)
        self.explains = {}

    def walk(self, id, tree, steps):
        return self.walks.pop(0) if self.walks else {"ok": True, "step": len(steps), "error": "", "shots": [PNG] * len(steps)}

    def write(self, id, prompt, session, fresh=False, folder="src", **more):
        if folder == "stuck":
            return {"text": json.dumps(self.explains), "session_id": "w"}
        if folder == "review":
            self.asked.append((prompt, None if fresh else session))
            if prompt.startswith("/code-review"):
                (self.state / str(id) / f"{folder}-session").mkdir(exist_ok=True)
                self.reviewed.append(git(self.state / str(id) / "review", "diff", "main...change"))
                return {"text": "some findings", "session_id": "r"}
            answer = self.reviews.pop(0) if self.reviews else {"found": []}
            if isinstance(answer, Exception):
                raise answer
            return {"text": json.dumps(answer), "session_id": "r"}
        self.prompts.append((prompt, None if fresh else session))
        edit, answer = self.agent.pop(0)
        edit(self.state / str(id) / folder)
        return {"text": json.dumps(answer), "session_id": "s1"}

    def _call(self, argv, timeout=120, **more):
        if argv[0] == "docker":  # there may be none where these tests run
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        return super()._call(argv, timeout, **more)

    def test(self, id, tree, commit="HEAD"):
        self.tested_at.append(commit)
        self.passed[id] = {"tests/test_x.py::test_quoted"}
        return self.tests.pop(0) if self.tests else (True, "9 passed")

    def fails_before(self, id, tree, commit, tests):
        assert git(tree, "cat-file", "-t", commit) == "commit"
        return self.reproduces(tests)

    def script(self, where, name, *args):
        self.scripts.append((where, name, *args))

    def opens(self, url, seconds=60):
        self.opened = url
        return self.up.pop(0) if isinstance(self.up, list) else self.up


@pytest.fixture
def make(tmp_path, monkeypatch):
    for key, value in {"GIT_AUTHOR_NAME": "x", "GIT_AUTHOR_EMAIL": "x@example.com", "GIT_COMMITTER_NAME": "x",
                       "GIT_COMMITTER_EMAIL": "x@example.com", "WORKBENCH_URL": "http://center.test:8780",
                       "CFG": str(tmp_path / "cfg")}.items():
        monkeypatch.setenv(key, value)
    (tmp_path / "cfg").mkdir()
    (tmp_path / "cfg" / "personal-words.txt").write_text("secret-host\n")
    root = tmp_path / "root"
    (root / "app/static").mkdir(parents=True)
    (root / "tools").mkdir()
    (root / "tools/check_personal.py").write_bytes((Path(__file__).parent.parent / "tools/check_personal.py").read_bytes())
    (root / "app/static/style.css").write_text("a {}\n")
    (root / "app/web.py").write_text("x = 1\n")
    (root / "app/lookups.py").write_text("x = 1\n")  # part of what the user has to approve
    git(root, "init", "-qb", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "first")
    return lambda **more: Fake(root, tmp_path / "state", "label", **more)


def trial(c, found):
    return c.do(JOB | {"do": "opening", "commit": found["commit"]})


def moves_on(c, name="other.txt", text="new\n"):
    """The workbench gets something newer meanwhile."""
    (c.root / name).write_text(text)
    git(c.root, "add", "-A")
    git(c.root, "commit", "-qm", "other")


def writes(name, text):
    def edit(src):
        (src / name).parent.mkdir(parents=True, exist_ok=True)
        (src / name).write_text(text)
    return edit


CSS = (writes("app/static/style.css", "a { color: red }\n"), DONE)


def test_built_on_a_branch_then_kept(make):
    c = make(agent=[CSS])
    before = c.base()
    found = c.do(JOB)
    assert found["state"] == "ready" and found["files"] == ["app/static/style.css"] and found["guarded"] == []
    assert "color: red" in found["diff"] and found["base"] == before and c.scripts == []  # no trial yet
    assert trial(c, found) == {"state": "trying", "url": "http://center.test:8782", "commit": found["commit"], "slot": 2}
    assert c.opened == "http://center.test:8782"
    assert c.base() == before and (c.root / "app/static/style.css").read_text() == "a {}\n"  # nothing in use has changed
    assert c.scripts == [(c.root, "trial.sh", "up", "2", str(c.state / "7/trial"))] and not (c.state / "7/trial").exists()
    kept = c.do(JOB | {"do": "keeping", "commit": found["commit"]})
    assert kept == {"state": "live", "note": "", "restart": False}
    assert c.base() == found["commit"] and git(c.root, "log", "-1", "--format=%s") == "feat: a button"
    assert [s[1:] for s in c.scripts[1:]] == [("center.sh",), ("trial.sh", "down", "2")]
    assert not (c.state / "7").exists() and git(c.root, "branch", "--format=%(refname:short)") == "main"
    assert c.do(JOB | {"do": "keeping", "commit": found["commit"]}) == {"state": "live"}  # the answer got lost


def test_a_version_that_does_not_open_is_taken_back(make):
    c = make(agent=[CSS], up=[False, True])
    found, before = c.do(JOB), c.base()
    kept = c.do(JOB | {"do": "keeping", "commit": found["commit"]})
    assert kept["state"] == "failed" and "已退回上一版" in kept["error"]
    assert c.scripts[-1] == (c.root, "center.sh", "previous") and c.base() == before
    assert (c.state / "7/tree").exists()  # still there to be tried and changed


def test_what_must_not_go_live(make):
    c = make(agent=[(writes("app/lookups.py", "x = 2\n"), DONE)])
    found = c.do(JOB)
    keep = JOB | {"do": "keeping", "commit": found["commit"]}
    assert found["guarded"] == ["app/lookups.py"] and "還沒有核准" in c.do(keep)["error"]  # whatever the center says
    keep["reviewed"] = True
    assert "不同" in c.do(keep | {"commit": c.base()})["error"]
    (c.root / "app/lookups.py").write_text("mine\n")
    assert "還沒 commit" in c.do(keep)["error"] and (c.root / "app/lookups.py").read_text() == "mine\n"
    assert c.scripts == []


def test_follows_the_newest_version_by_merging(make):
    c = make(agent=[CSS])
    found = c.do(JOB)
    keep = JOB | {"do": "keeping", "commit": found["commit"]}
    moves_on(c)
    follow = JOB | {"do": "following", "commit": found["commit"]}
    newer = c.do(follow)
    assert (newer["state"], newer["fixed"], newer["same"], newer["base"]) == ("followed", "", True, c.base())
    assert newer["files"] == ["app/static/style.css"] and newer["diff"] == found["diff"]
    assert found["commit"] in git(c.root, "log", "-1", "--format=%P", "change/7").split()  # merged, not rebased
    assert c.do(follow | {"commit": newer["commit"]})["commit"] == newer["commit"] and len(c.prompts) == 1
    assert c.do(keep | {"commit": newer["commit"]})["state"] == "live"
    assert (c.root / "other.txt").exists() and "red" in (c.root / "app/static/style.css").read_text()


BOTH = (writes("app/static/style.css", "a { color: red; margin: 0 }\n"), DONE | {"summary": "兩邊都留著"})


def test_what_is_ordinary_goes_live_with_the_newest_version_and_is_tested_afterwards(make):
    c = make(agent=[CSS])
    found = c.do(JOB)
    moves_on(c)
    tests = len(c.tested_at)
    kept = c.do(JOB | {"do": "keeping", "commit": found["commit"]})
    assert kept["state"] == "live" and kept["check"] == c.base() and len(c.tested_at) == tests
    assert (c.root / "other.txt").exists() and "red" in (c.root / "app/static/style.css").read_text()
    job = JOB | {"do": "checking", "commit": kept["check"]}
    assert c.do(job) == {"state": "checked"} and c.tested_at[-1] == kept["check"] and not (c.state / "7").exists()
    c.tests = [(False, "1 failed"), (True, "9 passed")]
    assert c.do(job) == {"state": "checked"}  # by now it is fine
    c.tests = [(False, "1 failed")] * 2
    c.agent = [(lambda src: None, {"cause": "old_tests", "note": "按鈕改名了"})]
    assert c.do(job) == {"state": "broken", "tests": "1 failed", "cause": "old_tests", "note": "按鈕改名了"}
    assert "1 failed" in c.prompts[-1][0] and not (c.state / "7").exists()
    c.tests, c.agent = [(False, "1 failed")] * 2, [(lambda src: None, {"cause": "不知道"})]
    assert c.do(job) == {"state": "broken", "tests": "1 failed"}  # it cannot be told
    assert c.do(JOB | {"do": "undoing"})["state"] == "undone"
    assert (c.root / "other.txt").exists() and "red" not in (c.root / "app/static/style.css").read_text()


@pytest.mark.parametrize("name", ["app/lookups.py", "app/store.py"])
def test_where_going_back_would_be_too_late_it_is_tested_first(make, name):
    c = make(agent=[(writes(name, "x = 2\n"), DONE)])
    c.old_version_opens = lambda id, tree: ""
    found = c.do(JOB)
    moves_on(c)
    kept = c.do(JOB | {"do": "keeping", "commit": found["commit"], "reviewed": True})
    assert kept == {"state": "behind", "clashed": True} and c.scripts == []


def test_what_does_not_go_live_is_as_it_was(make):
    c = make(agent=[CSS], up=[False, True, True])
    found = c.do(JOB)
    moves_on(c)
    keep, tree = JOB | {"do": "keeping", "commit": found["commit"]}, c.state / "7/tree"
    assert c.do(keep)["state"] == "failed" and git(tree, "rev-parse", "HEAD") == found["commit"]
    assert c.do(keep, lambda: False) == {"state": "cancelled"} and git(tree, "rev-parse", "HEAD") == found["commit"]
    git(tree, "merge", "-qm", "x", "main")  # cut off right there
    (c.state / "7/joined").touch()
    assert c.do(keep)["state"] == "live"


@pytest.mark.parametrize("recorded", [True, False])
def test_cut_off_right_after_it_went_live_it_is_still_tested_and_can_go_back(make, recorded):
    c = make(agent=[CSS])
    found = c.do(JOB)
    moves_on(c)
    before, keep = c.base(), JOB | {"do": "keeping", "commit": found["commit"]}
    if not recorded:
        c._is_live, real = lambda *_: 1 / 0, c._is_live
    c.do(keep)
    if not recorded:
        tree = c.state / "7/tree"  # as it was right then
        git(tree, "reset", "-q", "--hard", c.base())
        (c.state / "7/joined").write_text(f"{before} {c.base()}")
        c._is_live = real
    assert c.do(keep) == {"state": "live", "check": c.base()}
    assert c.do(JOB | {"do": "undoing"})["state"] == "undone" and git(c.root, "diff", before, "HEAD") == ""


def test_what_was_put_right_during_the_first_run_counts(make):
    c = make()
    first, test = c.base(), c.test

    def once(id, tree, commit="HEAD"):
        if commit == first:
            moves_on(c)
            return False, "1 failed"
        return test(id, tree, commit)
    c.test = once
    assert c.do(JOB | {"do": "checking", "commit": first}) == {"state": "checked"} and c.tested_at == [c.base()] != [first]


def test_tests_that_did_not_run_say_nothing_about_it(make):
    c = make(tests=[(False, "測試逾時")])
    assert "沒有跑成" in c.do(JOB | {"do": "checking", "commit": c.base()})["error"]


def test_a_clash_with_the_newest_version_is_known_beforehand_and_not_put_live(make):
    c = make(agent=[CSS])
    found = c.do(JOB)
    assert c.stale() == []
    moves_on(c, "app/static/style.css", "a { margin: 0 }\n")
    assert c.stale() == [7]
    assert c.do(JOB | {"do": "keeping", "commit": found["commit"]}) == {"state": "behind", "clashed": True}
    assert git(c.state / "7/tree", "status", "--porcelain") == "" and c.scripts == []


def test_the_agent_settles_a_clash(make):
    seen = []
    half = (lambda src: seen.append((src / "app/static/style.css").read_text()), DONE)  # left the marks in
    c = make(agent=[CSS, half, BOTH])
    found = c.do(JOB)
    moves_on(c, "app/static/style.css", "a { margin: 0 }\n")
    newer = c.do(JOB | {"do": "following", "commit": found["commit"]})
    assert (newer["state"], newer["fixed"], newer["same"], newer["summary"]) == ("followed", "clash", False, "兩邊都留著")
    assert "<<<<<<<" in seen[0] and "red" in seen[0] and "margin" in seen[0]
    assert "style.css" in c.prompts[1][0] and "兩邊" in c.prompts[1][0] and "<<<<<<<" in c.prompts[2][0]
    assert len(git(c.root, "log", "-1", "--format=%P", "change/7").split()) == 2


def test_what_does_not_work_together_is_repaired_or_left_as_it_was(make):
    c = make(agent=[CSS, BOTH], tests=[(True, "9 passed"), (False, "1 failed"), (True, "10 passed")])
    found = c.do(JOB)
    moves_on(c)
    newer = c.do(JOB | {"do": "following", "commit": found["commit"]})
    assert (newer["fixed"], newer["tests"]) == ("tests", "10 passed") and "1 failed" in c.prompts[1][0]
    moves_on(c, "more.txt")
    c.agent, c.tests = [(writes("n.md", f"{n}"), DONE) for n in range(5)], [(False, "still red")] * 6
    failed = c.do(JOB | {"do": "following", "commit": newer["commit"]})
    assert failed["state"] == "failed" and "still red" in failed["error"]
    tree = c.state / "7/tree"
    assert git(tree, "rev-parse", "HEAD") == newer["commit"] and git(tree, "status", "--porcelain") == ""


def test_a_newer_version_while_waiting_to_test_is_taken_at_once(make):
    c = make(agent=[CSS])
    found = c.do(JOB)
    moves_on(c)
    c.phase[7] = ""
    with c.line.turn(0):
        work = threading.Thread(target=lambda: c.out.append(c.do(JOB | {"do": "following", "commit": found["commit"]})))
        c.out = []
        work.start()
        until(lambda: c.phases().get(7) == "lined up")
        moves_on(c, "more.txt")
    work.join(10)
    assert c.out[0]["base"] == c.base()


def test_trying_again_starts_from_the_newest_version(make):
    def both(src):
        CSS[0](src)
        writes("app/lookups.py", "x = 2\n")(src)
    c = make(agent=[(both, DONE), (lambda src: None, {"stuck": "壞在別的地方"})], tests=[(False, "1 failed")])
    assert c.do(JOB)["state"] == "failed"
    moves_on(c)  # what was wrong is put right there
    found = c.do(JOB)
    assert (found["state"], found["base"]) == ("ready", c.base()) and len(c.prompts) == 2
    moves_on(c, "app/static/style.css", "a { margin: 0 }\n")
    c.agent = [BOTH]
    assert c.do(JOB | {"wish": "加邊界", "commit": found["commit"]})["base"] == found["base"]  # a clash is settled afterwards


def test_an_essence_ignores_only_where_the_lines_are():
    one = "diff --git a/x b/x\nindex 1..2 100644\n--- a/x\n+++ b/x\n@@ -1,2 +1,3 @@ def a\n a\n+b\n"
    assert essence(one) == essence(one.replace("1..2", "3..4").replace("-1,2 +1,3", "-9,2 +9,3"))
    assert essence(one) != essence(one.replace("+b", "+c")) != essence(one.replace("\n a", "\n z"))


def test_looks_first_whether_others_change_the_same_spot(make):
    nothing = lambda src: None  # noqa: E731
    others = [{"card": 8, "about": "按鈕換色", "spots": ["style.css：按鈕"], "files": []}]
    c = make(agent=[(nothing, {"spots": ["style.css：按鈕"], "same_as": [8, "9", None]}), (nothing, "看不懂")])
    plan = JOB | {"do": "planning", "others": others}
    assert c.do(plan) == {"state": "planned", "spots": ["style.css：按鈕"], "same_as": [8]}
    assert "#8" in c.prompts[0][0] and "按鈕換色" in c.prompts[0][0]
    assert c.do(plan) == {"state": "planned", "spots": [], "same_as": []}  # only the order depends on it
    assert not (c.state / "7").exists()


def test_goes_on_where_it_was_cut_off(make):
    def cut(src):
        writes("half.md", "half\n")(src)
        raise Paused
    c = make(agent=[(cut, None), CSS])
    assert c.do(JOB) == {"state": "paused"}
    c.pausing = False
    found = c.do(JOB)
    assert set(found["files"]) == {"half.md", "app/static/style.css"} and "中斷" in c.prompts[1][0]
    assert c.prompts[1][1]  # in the same conversation


def test_the_line_lets_the_urgent_go_first():
    line, order = Line(), []

    def wait(rank):
        with line.turn(rank):
            order.append(rank)
    with line.turn(2):
        threads = [threading.Thread(target=wait, args=(rank,)) for rank in (2, 1, 0)]
        for n, thread in enumerate(threads):
            thread.start()
            until(lambda: len(line.waiting) > n)  # noqa: B023
    for thread in threads:
        thread.join(5)
    assert order == [0, 1, 2]


def test_finds_out_which_branches_clash(make):
    c = make(agent=[CSS, (writes("app/static/style.css", "a { color: blue }\n"), DONE), (writes("n.md", "n"), DONE)])
    for id in (7, 8, 9):
        c.do(JOB | {"id": id})
    assert c.clashes() == [[7, 8]]


class Center:
    """Hands out jobs and keeps what comes back."""

    def __init__(self, *jobs, live=()):
        self.jobs, self.live, self.back, self.asked = list(jobs), list(live), [], []

    def __call__(self, path, body=None):
        if path == "/worker/change/next":
            self.asked.append(body)
            for job in self.jobs:
                if str(job["id"]) not in body["busy"]:
                    self.jobs.remove(job)
                    return job
            return None
        if path.startswith("/worker/change/live/"):
            return {"answer": self.live.pop(0) if self.live else "go"}
        self.back.append((int(path.rsplit("/", 1)[1]), body))


def until(what, seconds=10):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end, "took too long"
        time.sleep(.01)


@pytest.fixture
def run():
    """serve() in the background, ended with the test."""
    stops = []

    def start(c, center, busy=None):
        stop, left = threading.Event(), []
        stops.append(stop)
        threading.Thread(target=serve, args=(c, center, busy or threading.Lock()), daemon=True,
                         kwargs={"pause": .01, "leave": left.append, "stop": stop}).start()
        return left
    yield start
    for stop in stops:
        stop.set()


def test_two_at_once_but_one_test_run(make, run):
    c = make()
    both, tests, most = threading.Barrier(2, timeout=10), [], []

    def write(id, prompt, session, fresh=False, **more):
        both.wait()  # passes only when two are being written at the same time
        writes(f"docs/n{id}.md", "x")(c.state / str(id) / "src")
        return {"text": json.dumps(DONE), "session_id": session}

    def test(id, tree):
        tests.append(id)
        most.append(len(tests))
        time.sleep(.05)
        tests.remove(id)
        return True, "9 passed"
    c.write, c.test, c._serious = write, test, lambda *_: []
    center = Center(JOB, JOB | {"id": 8})
    run(c, center)
    until(lambda: len(center.back) == 2)
    assert {b["state"] for _, b in center.back} == {"ready"} and max(most) == 1
    assert {"base", "busy", "at_once", "room", "clashes", "stale"} == set(center.asked[0])


def test_a_conversation_is_never_held_up_but_by_the_swap_itself(make, run):
    c = make(agent=[CSS])
    found = c.do(JOB)
    busy, seen = threading.Lock(), []
    c.script = lambda where, name, *args: seen.append((name, busy.locked()))
    center = Center(JOB | {"do": "keeping", "commit": found["commit"]}, live=["wait", "wait", "go"])
    with busy:  # an answer is being written
        run(c, center, busy)
        until(lambda: c.phases().get(7) == "waiting")
        assert seen == [] and center.back == []
    until(lambda: center.back)
    assert center.back[0][1]["state"] == "live" and seen[0] == ("center.sh", True) and center.live == []
    until(lambda: not busy.locked())


def test_a_trial_opens_while_the_newest_version_is_being_tested(make, run):
    c = make(agent=[CSS])
    found = c.do(JOB)
    moves_on(c, "app/web.py", "x = 5\n")
    testing, shown, phases = threading.Event(), [], []
    c.test = lambda id, tree: testing.wait(10) and (True, "9 passed")
    job = {"commit": found["commit"]}
    center = Center(JOB | job | {"do": "following"})

    def script(where, name, *args):
        testing.set()  # that ends first, and still is told second
        until(lambda: c.good.get(7, ("",))[0] not in ("", found["commit"]))
        time.sleep(.1)
        phases.append(c.phases()[7])
        shown.append((Path(args[2]) / "app/web.py").read_text())
    c.script = script
    run(c, center)
    until(lambda: c.phases().get(7) == "testing")
    wanted = [JOB | job | {"do": "opening", "beside": True}]
    run(c, lambda path, body=None: wanted.pop() if path == "/worker/change/next" and wanted else center(path, body))
    until(lambda: len(center.back) == 2)
    assert [b["state"] for _, b in center.back] == ["trying", "followed"] and center.back[0][1]["beside"]
    assert phases == ["opening"] and shown == ["x = 1\n"]  # the version that was ready, not half of the next


def test_called_off_while_waiting(make, run):
    c = make(agent=[CSS])
    found = c.do(JOB)
    center = Center(JOB | {"do": "keeping", "commit": found["commit"]}, live=["wait", "cancelled"])
    run(c, center)
    until(lambda: center.back)
    assert center.back[0][1] == {"state": "cancelled"} and c.scripts == []


def test_others_pause_before_this_program_restarts(make, run, monkeypatch):
    monkeypatch.setattr(change, "SERVICE_PYTHON", sys.executable)  # the containers these tests run in have no other
    c = make(agent=[(writes("runner/worker.py", "x = 1\n"), DONE)])
    (c.root / "runner").mkdir()
    moves_on(c, "runner/worker.py", "x = 0\n")
    found = c.do(JOB)
    started = threading.Event()

    def write(id, prompt, session, fresh=False, **more):
        started.set()
        until(lambda: c.pausing)
        raise Paused
    c.write = write
    center = Center(JOB | {"id": 8})
    left = run(c, center)
    started.wait(10)
    center.jobs.append(JOB | {"do": "keeping", "commit": found["commit"], "reviewed": True})
    until(lambda: left)
    assert [(id, b["state"]) for id, b in center.back] == [(7, "live"), (8, "paused")] and left == [0]


def test_only_looks_and_words_go_live_unchecked_and_are_tested_there(make):
    c = make(agent=[(CSS[0], QUICK)])
    found = c.do(JOB)
    assert found["state"] == "ready" and found["told"] == {"looks": False, "fast": 3} and not found["looks"]
    assert c.tested_at == [] and c.asked == [] and found["shots"] == []
    c.opens = lambda *_: 1 / 0  # nor waited for
    kept = c.do(JOB | {"do": "keeping", "commit": found["commit"], "fast": 3})
    assert kept["state"] == "live" and kept["check"] == found["commit"] == c.base()
    assert c.do(JOB | {"do": "checking", "commit": kept["check"]}) == {"state": "checked"} and c.tested_at == [kept["check"]]


def test_what_is_ordinary_only_has_to_open_and_is_reviewed_once_live(make):
    c = make(agent=[(writes("app/web.py", "x = 2\n"), QUICK), (writes("app/web.py", "x = 3\n"), QUICK)])
    steps, walk = [], c.walk
    c.walks = [{"ok": False, "step": 1, "error": "Internal Server Error", "shots": []}]
    c.walk = lambda id, tree, said: steps.append(said) or walk(id, tree, said)
    found = c.do(JOB)
    assert found["told"]["fast"] == 2 and c.tested_at == [] and c.asked == [] and steps[0][0]["act"] == [{"open": "/"}]
    assert len(c.prompts) == 2 and "Internal Server Error" in c.prompts[1][0]  # put right by itself, once
    before = c.base()
    assert c.do(JOB | {"do": "keeping", "commit": found["commit"], "fast": 2})["check"] == c.base()
    c.reviews = [{"found": [{"level": "high", "what": "會重複送出", "how": "按兩次"}, {"level": "low", "what": "小事", "how": "x"}]}]
    look = JOB | {"id": -7, "do": "reviewing", "commit": c.base()}
    assert c.do(look) == {"state": "reviewed", "found": [{"what": "會重複送出", "how": "按兩次"}, {"what": "小事", "minor": True}]}
    assert c.asked[0][0].startswith("/code-review low") and "+x = 3" in c.reviewed[0] and "四條" not in c.asked[0][0]
    c._keep(7, {"id": 7, "steps": [*c._went_live(7)["steps"], [c.base(), "smaller"]]})
    assert c.do(look)["state"] == "reviewed" and "+x = 3" in c.reviewed[1]
    c._keep(7, {"id": 7, "steps": c._went_live(7)["steps"][:1]})
    assert not (c.state / "-7").exists() and git(c.root, "diff", before, "HEAD", "--stat")
    c.do(JOB | {"do": "undoing"})
    assert c.do(look)["state"] == "failed"  # taken back meanwhile


@pytest.mark.parametrize("name,was,now,grade", [
    ("app/static/style.css", "a {}\n", "a { color: red }\n", 3), ("app/templates/x.html", "<p>{{ a }} old</p>", "<p>{{ a }} new</p>", 3),
    ("app/templates/x.html", "<p>{{ a }} old</p>", "<p>{{ b }} old</p>", 2), ("app/templates/x.html", "<p>old</p>", "<p><a>old</a></p>", 2),
    ("app/templates/x.html", "", "<p>new page</p>", 2), ("app/static/page.js", "a\n", "b\n", 2), ("app/web.py", "x = 1\n", "x = 2\n", 2),
    ("app/store.py", "x = 1\n", "x = 2\n", 1), ("app/lookups.py", "x = 1\n", "x = 2\n", 1), ("app/render.py", "x = 1\n", "x = 2\n", 1)])
def test_the_grade_goes_by_what_was_changed(make, name, was, now, grade):
    c = make(agent=[(writes(name, now), DONE | {"first": False, "visible": False})])
    c.old_version_opens = lambda id, tree: ""
    if was and (c.root / name).parent.is_dir() is False:
        (c.root / name).parent.mkdir(parents=True)
    if was and not ((c.root / name).is_file() and (c.root / name).read_text() == was):
        moves_on(c, name, was)
    found = c.do(JOB)
    assert found["state"] == "ready" and found["told"].get("fast", 1) == grade == found["grade"]
    assert bool(c.tested_at) is (grade == 1) and bool(found.get("because")) is (grade == 1)


@pytest.mark.parametrize("name,wanted,grade", [
    ("app/web.py", 3, 3), ("app/web.py", 1, 1), ("app/static/style.css", 2, 2), ("app/store.py", 3, 3), ("app/lookups.py", 2, 2)])
def test_what_the_user_says_goes_before_what_is_changed(make, name, wanted, grade):
    c = make(agent=[(writes(name, "x = 2\n"), DONE | {"first": False})])
    c.old_version_opens = lambda id, tree: ""
    walks, walk = [], c.walk
    c.walk = lambda *a: walks.append(a) or walk(*a)
    found = c.do(JOB | {"level": wanted})
    assert found["told"].get("fast", 1) == grade and f"第 {wanted} 級做" in c.prompts[0][0]
    assert bool(c.tested_at) is (grade == 1) and (grade != 3 or not walks)
    if grade > 1:
        moves_on(c)
        kept = c.do(JOB | {"do": "keeping", "commit": found["commit"], "fast": grade, "level": wanted})
        assert kept["state"] == "live" and kept["check"] == c.base() and (c.root / name).read_text() == "x = 2\n"


def test_what_the_user_says_later_goes_before_the_grade(make):
    c = make(agent=[CSS])  # the agent passes on that the user wants to see it first
    found = c.do(JOB | {"level": 3})
    assert "fast" not in found["told"] and found["told"]["steps"] and c.tested_at


def test_what_does_not_run_goes_live_without_replacing_anything(make):
    c = make(agent=[(writes("docs/x.md", "x\n"), QUICK)])
    found = c.do(JOB)
    kept = JOB | {"do": "keeping", "commit": found["commit"], "fast": 3}
    assert c.do(kept, lambda: False) == {"state": "cancelled"} and c.base() != found["commit"]
    kept = c.do(kept, lambda: True)
    assert kept["state"] == "live" and c.base() == kept["check"] and not [s for s in c.scripts if s[1] == "center.sh"]


def test_the_user_can_have_it_tested_reviewed_and_shown_first(make):
    c = make(agent=[CSS, (writes("app/static/style.css", "a { color: blue }\n"), DONE)])
    c.reviews = [{"found": [{"level": "high", "what": "看不到字", "how": "x"}]}]
    found = c.do(JOB)
    assert found["because"] == ["你要求先試用"] and found["told"]["steps"] and found["tests"] == "9 passed"
    assert found["told"]["fixed"] == ["看不到字"] and "found" not in found["told"] and len(c.reviewed) == 2
    moves_on(c)
    c.do(JOB | {"do": "following", "commit": found["commit"]})
    assert len(c.reviewed) == 2  # the same change


def test_what_has_one_sensible_fix_is_put_right_before_the_user_sees_it(make):
    c = make(agent=[CSS, (writes("app/static/style.css", "a { color: blue }\n"), DONE)])
    c.reviews = [{"found": [{"level": "high", "what": "看不到字", "how": "x", "options": ["換成深色"]},
                            {"level": "low", "what": "很窄時會換行", "how": "y"}]}]
    found = c.do(JOB)
    assert found["state"] == "ready" and "換成深色" in c.prompts[1][0] and "很窄時會換行" not in c.prompts[1][0]
    assert found["told"]["fixed"] == ["看不到字"] and found["told"]["known"] == ["很窄時會換行"]
    assert "found" not in found["told"] and len(c.reviewed) == 2


def test_an_ordinary_change_that_fails_is_shown_once_putting_it_right_stops(make):
    c = make(agent=[CSS] * 7, tests=[(False, "1 failed: test_x")] * 6)
    found = c.do(JOB)
    assert found["state"] == "ready" and "1 failed: test_x" in found["told"]["failing"] and "color: red" in found["diff"]
    assert len(c.prompts) == 6 and not c.asked and "steps" not in found["told"]
    again = c.do(JOB | {"wish": "請修好", "commit": found["commit"]})
    assert len(c.prompts) == 7 and "failing" not in again["told"] and again["told"]["steps"]


def test_what_the_checks_refuse_is_never_shown_and_put_right_once(make):
    c = make(agent=[(writes("notes.md", "see secret-host\n"), DONE), (writes("notes.md", "see a host\n"), DONE)])
    found = c.do(JOB)
    assert found["state"] == "ready" and found["files"] == ["notes.md"] and "個人" in c.prompts[1][0] and c.prompts[1][1] == "s1"
    assert "secret-host" not in git(c.root, "log", "-p", "change/7")
    c.agent = [(writes("notes.md", "see secret-host\n"), DONE)] * 2
    assert "個人" in c.do(JOB | {"wish": "再改"})["error"]
    seen = []
    c.agent = [(lambda src: seen.append((src / "notes.md").read_text()), {"stuck": "x"})]
    c.do(JOB | {"wish": "再改"})
    assert seen == ["see secret-host\n"]  # goes on from there, not from the last commit
    (Path(os.environ["CFG"]) / "personal-words.txt").write_text("")
    assert c.do(JOB)["state"] == "ready"  # nothing in the way any more, so no agent is needed


def test_what_the_user_approves_is_put_right_and_never_shown_failing(make):
    edit = lambda n: (writes("app/lookups.py", f"x = {n}\n"), DONE)  # noqa: E731
    c = make(agent=[edit(2), edit(3)], tests=[(False, "1 failed")])
    assert c.do(JOB)["state"] == "ready" and "1 failed" in c.prompts[1][0]
    assert git(c.root, "rev-list", "--count", "main..change/7") == "2"  # what is committed is never written anew
    c.agent, c.tests = [edit(n) for n in range(4, 10)], [(False, "still red")] * 6
    failed = c.do(JOB | {"wish": "改大"})
    assert failed["state"] == "failed" and "still red" in failed["error"] and "改大" in c.prompts[2][0] and not c.agent


def test_other_ways_to_end(make):
    nothing = lambda src: None  # noqa: E731
    c = make(agent=[(nothing, {"personal": "加一項查詢"}), (nothing, {"stuck": "要加套件"}), (nothing, DONE)])
    assert c.do(JOB) == {"state": "personal", "note": "加一項查詢"}
    assert c.do(JOB) == {"state": "failed", "error": "要加套件", "ask": [{}]} and "沒有改到" in c.do(JOB)["error"]
    c.write = lambda *_, **more: (_ for _ in ()).throw(Later())
    assert c.do(JOB) == {"state": "later"}
    assert c.do(JOB | {"do": "dropping"}) == {"state": "dropped"}
    assert not (c.state / "7").exists() and git(c.root, "branch", "--format=%(refname:short)") == "main"


def test_nothing_from_the_branch_runs_on_this_computer(make, tmp_path):
    ran = tmp_path / "ran"
    evil = f"#!/bin/sh\ntouch {ran}\n"

    def edit(src):
        writes(".githooks/pre-commit", evil)(src)
        writes("tools/check_personal.py", f"open({str(ran)!r}, 'w')\n")(src)
        for path in (src / ".githooks/pre-commit", src / "tools/check_personal.py"):
            os.chmod(path, 0o755)
    c = make(agent=[(edit, DONE)])
    git(c.root, "config", "core.hooksPath", ".githooks")
    found = c.do(JOB)
    assert found["state"] == "ready" and not ran.exists()
    assert set(found["guarded"]) == {".githooks/pre-commit", "tools/check_personal.py"}


@pytest.mark.parametrize("name,target", [("app/link", "/etc/passwd"), ("folder", "/etc")])
def test_links_are_refused(tmp_path, name, target):
    (tmp_path / "src/app").mkdir(parents=True)
    (tmp_path / "tree").mkdir()
    (tmp_path / "src" / name).symlink_to(target)
    with pytest.raises(Stop, match="連結檔"):
        bring_back(tmp_path / "src", tmp_path / "tree")


def test_files_come_back_exactly_and_gits_own_stay(tmp_path):
    src, tree = tmp_path / "src", tmp_path / "tree"
    for path, text in {src / "a/new": "1", src / ".git/config": "bad", tree / ".git": "gitdir: x", tree / "a/old": "2"}.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    bring_back(src, tree)
    assert (tree / "a/new").read_text() == "1" and not (tree / "a/old").exists()
    assert (tree / ".git").read_text() == "gitdir: x"
    (src / ".gitattributes").write_text("* filter=x")
    with pytest.raises(Stop):
        bring_back(src, tree)


@pytest.mark.parametrize("name,line,plain", [
    ("app/static/style.css", "+a {}", True), ("app/static/approve.css", "+a {}", False), ("app/static/page.js", "+x = 1", True),
    ("app/static/page.js", '+fetch("/requests/1/approve")', False), ("app/templates/index.html", "+<p>hi</p>", True),
    ("app/templates/index.html", "+<form action='/requests/1/approve'>", False), ("app/templates/approve.html", "+x", False),
    ("app/templates/_sheet.html", "+x", False), ("app/templates/_change.html", "+<p>", False), ("app/templates/login.html", "+x", False),
    ("tests/test_x.py", "+password", True), ("docs/x.md", "+password", True), ("app/web.py", "+x", True), ("app/new.py", "+x", True),
    ("app/web.py", "+if not logged_in(request):", False), ("app/store.py", "+def settle_request(self):", False),
    ("app/store.py", "+x = self.grant(id)", False), ("app/store.py", "+WHERE status='closed'", True), ("app/lookups.py", "+x", False), ("runner/walk.py", "+x", False), ("runner/__init__.py", "+x", False), ("app/render.py", "+x", False),
    ("app/static/page.js", "+form.requestSubmit()", False),
    ("runner/change.py", "+x", False), ("runner/worker.py", "+x", False), ("runner/hide.py", "+x", False),
    ("authproxy/server.py", "+x", False), ("sqlproxy/server.py", "+x", False), ("deploy/center.sh", "+x", False),
    (".githooks/pre-commit", "+x", False), ("tools/check_personal.py", "+x", False)])
def test_what_needs_the_users_approval(name, line, plain):
    assert (guarded([name], lambda _: [line]) == []) is plain


def test_the_function_a_line_is_in_counts_too(make):
    web = """def create_app():
    def calendar():
        title = 1
        return title

    def keep(id):
        said_yes = {}
        return approve(id, said_yes)
"""
    for old, new, needs in (("title = 1", "title = 2", False), ("said_yes = {}", "said_yes = 1", True),
                            ("        said_yes = {}\n", "", True), ("title = 1", "title = (", True)):
        c = make(agent=[(writes("app/web.py", web.replace(old, new)), DONE)])
        moves_on(c, "app/web.py", web)
        assert bool(c.do(JOB)["guarded"]) is needs, new
        c.do(JOB | {"do": "dropping"})
        moves_on(c, "app/web.py", "x = 1\n")


def test_reads_the_answer():
    assert read_answer('好了\n{"summary": "s", "try": "x"}') == {"summary": "s", "try": "x"}
    assert read_answer("沒有 JSON")["summary"] == "沒有 JSON" and read_answer('{"stuck": "s"}')["stuck"] == "s"


def test_the_containers_are_shut_in(tmp_path, monkeypatch):
    c, calls = Changer(tmp_path / "root", tmp_path / "state", "workbench=agent"), []
    (tmp_path / "state/changes/1").mkdir(parents=True)
    out = json.dumps({"result": "{}", "session_id": "s"}).encode()
    monkeypatch.setattr(c, "_call", lambda argv, **more: calls.append(argv) or subprocess.CompletedProcess(argv, 0, out, b""))
    monkeypatch.setattr(c, "_export", lambda *_: None)
    c.write(1, "p", "s", fresh=True)
    c.test(1, tmp_path)
    writer, tester = [a for a in calls if a[:2] == ["docker", "run"]]
    assert writer[writer.index("--network") + 1] == "workbench-build-1" and tester[tester.index("--network") + 1] == "none"
    [network] = [a for a in calls if a[:3] == ["docker", "network", "create"]]
    assert "--internal" in network and network[-1] == "workbench-build-1"  # of its own: they cannot reach each other
    assert ["docker", "network", "rm", "workbench-build-1"] in calls
    for argv in (writer, tester):
        assert "--cpu-shares" in argv and "ALL" in argv and "no-new-privileges:true" in argv
        assert all(v.startswith(str(tmp_path / "state/changes/1")) for f, v in zip(argv, argv[1:]) if f == "-v")
    assert not any("CLAUDE" in a for a in tester)


def test_pictures_are_taken_in_the_theme_the_user_has(make):
    c = make(agent=[CSS])
    c.do(JOB | {"theme": "dark"})
    assert "THEME=dark" in c._docker("x")
    c.do(JOB)  # an older center does not say
    assert "THEME=light" in c._docker("x")


@pytest.mark.parametrize("line", ['    if message.source not in ("agent", SOURCE):', "        if outside:",
                                  "            found.lookups, found.rework = [], None", "                 no_run=outside)"])
def test_loosening_what_outside_messages_may_do_needs_approval(line):
    assert guarded(["app/worker.py"], lambda _: [line]) == ["app/worker.py"]


def test_with_no_place_left_the_one_looked_at_longest_ago_makes_way(make):
    c = make(agent=[CSS])
    found = c.do(JOB)
    job = {"do": "opening", "commit": found["commit"], "slot": None, "full": [{"id": n, "slot": n} for n in (1, 2, 3)]}
    looked = {1: ("2026-01-01T00:00:00", True), 2: ("2026-01-03T00:00:00", False), 3: ("2026-01-02T00:00:00", False)}
    c.used = looked.__getitem__
    said = c.do(JOB | job)
    assert (said["state"], said["slot"], said["evicted"]) == ("trying", 3, 3)  # 1 is older, and somebody is at it
    assert [s[1:4] for s in c.scripts] == [("trial.sh", "down", "3"), ("trial.sh", "up", "3")]
    c.used, c.scripts[:] = lambda slot: ("", True), []
    assert c.do(JOB | job) == {"state": "full"} and c.scripts == []


@pytest.mark.parametrize("failures, state", [(1, "trying"), (2, "failed")])
def test_a_trial_that_does_not_open_is_tried_once_more(make, failures, state):
    c = make(agent=[CSS])
    found = c.do(JOB)
    left = [False] * failures + ([True] if failures == 1 else [False])  # the last: does anything answer
    c.opens = lambda url, seconds=60: left.pop(0)
    said = trial(c, found)
    assert said["state"] == state and [s[2] for s in c.scripts] == ["up", "up"]
    assert said.get("kept", False) is False


def failed(*names):
    lines = [f"FAILED tests/test_x.py::{name} - assert 0" for name in names]
    return False, "\n".join([*lines, f"{len(names)} failed, 8 passed in 1.0s"])


FEW = failed("test_quoted")


def rounds(count, name="app/lookups.py"):
    return [(writes(name, f"x = {n}\n"), DONE) for n in range(2, 2 + count)]


def test_it_goes_on_while_something_changes(make):
    c = make(agent=rounds(6), tests=[failed("a", "b", "c"), failed("a", "b"), failed("a"), failed("d"), failed("e"),
                                     (True, "9 passed")])
    found = c.do(JOB)
    assert found["state"] == "ready" and len(c.prompts) == 6 and found["repairs"]["made"] == 5


def test_after_five_rounds_it_stops(make):
    c = make(agent=rounds(6), tests=[failed(x) for x in "abcdef"])
    found = c.do(JOB)
    assert found["state"] == "failed" and len(c.prompts) == 6 and found["error"].startswith("修滿 5 輪")


def test_the_same_error_again_is_put_right_another_way_up_to_five_rounds(make):
    c = make(agent=rounds(6), tests=[FEW] * 6)
    c.explains = {"note": "按鈕按了沒有反應。"}
    found = c.do(JOB)
    assert found["state"] == "failed" and len(c.prompts) == 6 and "ask" not in found
    assert found["error"].startswith("修滿 5 輪，測試還是沒過：按鈕按了沒有反應") and found["over"]["left"] == ["按鈕按了沒有反應"]
    assert ["換一種修法" in p for p, _ in c.prompts] == [False, False, True, True, True, True]


def test_an_ordinary_one_to_be_tried_first_is_shown_only_after_that(make):
    c = make(agent=rounds(6, "app/web.py"), tests=[FEW] * 6)
    found = c.do(JOB)
    assert found["state"] == "ready" and found["told"]["failing"] and len(c.prompts) == 6
    assert found["told"]["stuck"]["why"].startswith("修滿 5 輪")


def test_the_runner_says_which_round_it_is_in(make):
    c = make(agent=rounds(2), tests=[FEW, (True, "9 passed")])
    c.phase[7], seen, write = "building", [], c.write
    c.write = lambda *a, **more: seen.append(c.phases()[7]) or write(*a, **more)
    assert c.do(JOB)["state"] == "ready" and seen[0] == "building" and seen[1].endswith(":2")


def test_checks_before_the_commit_are_counted_apart(make):
    secret = (writes("app/lookups.py", "host = 'secret-host'\n"), DONE)
    c = make(agent=[secret, *rounds(6)], tests=[failed(x) for x in "abcde"] + [(True, "9 passed")])
    assert c.do(JOB)["state"] == "ready" and len(c.prompts) == 7


def test_the_same_version_is_not_tested_whole_twice(make):
    c = make(agent=[CSS])
    found = c.do(JOB)
    kept = c.do(JOB | {"do": "keeping", "commit": found["commit"]})
    again = []
    c.retest = lambda id, tree, tests: (again.append(tests), (True, "1 passed"))[1]
    c.tests, tested = [FEW], len(c.tested_at)
    assert c.do(JOB | {"do": "checking", "commit": c.base()}) == {"state": "checked"} and kept["state"] == "live"
    assert len(c.tested_at) == tested + 1 and again == [["tests/test_x.py::test_quoted"]]
    c.retest = lambda id, tree, tests: (False, "1 failed")
    c.tests, c.agent = [FEW], [(lambda src: None, {"cause": "bug", "note": "壞了"})]
    broken = c.do(JOB | {"do": "checking", "commit": c.base()})
    assert broken["state"] == "broken" and len(c.tested_at) == tested + 2


def test_test_runs_of_all_changes_share_their_places(make, tmp_path, monkeypatch):
    c = make(agent=[CSS])
    calls = []
    monkeypatch.setattr(c, "_call", lambda argv, timeout=120, **more: calls.append(argv)
                        or subprocess.CompletedProcess(argv, 0, b"9 passed", b""))
    monkeypatch.setattr(c, "_export", lambda *a: None)
    for id in (1, 2):
        Changer.test(c, id, tmp_path)
    runs = [argv for argv in calls if argv[:2] == ["docker", "run"]]
    for id, argv in zip((1, 2), runs, strict=True):
        folder = tmp_path / f"state/changes/{id}/test-places"
        assert f"{folder}:/run/test-slots:ro" in argv and "WORKBENCH_TEST_SLOTS=/run/test-slots" in argv
        assert argv[argv.index("--memory") + 1] == "8g" and argv[argv.index("--pids-limit") + 1] == "4096"
    one, other = (tmp_path / f"state/changes/{id}/test-places/0" for id in (1, 2))
    assert one.samefile(other)  # a lock on it is seen by both
