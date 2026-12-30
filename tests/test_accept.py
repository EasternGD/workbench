"""What has to hold before the user is asked, and going back after a change went live."""
import json
import shutil
import tempfile
import subprocess
import sys
import time
from pathlib import Path

import pytest

from runner import accept, olddata
from runner.change import Changer, Later, Stop
from runner.start import Service
from tests.test_change_runner import CSS, DONE, JOB, PNG, QUICK, SHEET, STEP, git, make, moves_on, writes  # noqa: F401

WEB = (writes("app/lookups.py", "x = 2\n"), DONE)
RUNNER = (writes("runner/worker.py", "x = 2\n"), DONE)
NOTHING = lambda src: None  # noqa: E731


def live(c, found):
    return c.do(JOB | {"do": "keeping", "commit": found["commit"], "reviewed": True})


def test_what_the_user_can_see_is_to_be_tried_and_the_rest_explained(make):
    look = make(agent=[CSS]).do(JOB)
    assert look["looks"] and not look["guarded"] and look["told"]["steps"] == [{"do": "按它", "see": "變紅", "wrong": "沒變"}]
    assert look["told"]["cannot"] == ["都試得到"] and len(look["shots"]) == 1 and "can" not in look["told"]


def finding(level, what, **more):
    return {"level": level, "what": what, "how": f"怎麼重現{what}", **more}


def test_an_ability_is_explained_and_reviewed_once_with_code_review(make):
    c = make(agent=[WEB])
    c.reviews = [{"found": [finding("low", "很少發生的事")]}]
    found = c.do(JOB)
    assert not found["looks"] and found["guarded"] == ["app/lookups.py"] and found["shots"] == [] and "steps" not in found["told"]
    assert found["told"]["review"]["known"] == ["輕微：很少發生的事"]
    assert c.asked[0][0].startswith("/code-review low main...change") and "清單以外的指令" in c.asked[0][0] and "+x = 2" in c.reviewed[0]
    assert "可以查主機" in c.asked[1][0] and c.asked[1][1] == "r"  # the same reviewer compares it with what the user is told
    assert len(c.asked) == 2 and len(c.prompts) == 1  # what is low is not repaired


def test_looks_and_documents_are_not_reviewed(make):
    c = make(agent=[(CSS[0], QUICK)])
    assert c.do(JOB)["state"] == "ready" and not c.asked
    c.do(JOB | {"do": "dropping"})
    c.agent = [(writes("docs/x.md", "x\n"), QUICK)]
    assert c.do(JOB)["state"] == "ready" and not c.asked


def test_incomplete_explanations_go_back(make):
    for left_out, named in ((("wrong", STEP), "wrong"), (("expect", STEP), "expect")):
        step = {k: v for k, v in left_out[1].items() if k != left_out[0]}
        c = make(agent=[(CSS[0], DONE | {"try": [step]}), (NOTHING, DONE)])
        assert c.do(JOB)["state"] == "ready" and f"第 1 步少了：{named}" in c.prompts[1][0]
        c.do(JOB | {"do": "dropping"})
    c = make(agent=[(CSS[0], DONE | {"try": ["按它"]})] * 1 + [(NOTHING, {"summary": "s", "try": ["按它"]})])
    assert "說明還是不完整" in c.do(JOB)["error"]
    many = accept.missing(DONE | {"try": [STEP] * 11}, True, False)
    long = accept.missing(DONE | {"sheet": SHEET | {"untested": ["x"] * 8}}, False, True)
    assert "untested 太長" in long and not accept.missing(DONE, True, True)
    assert "1 到 10 步" in many and "sheet 的 can" in accept.missing({}, False, True)


def test_steps_that_cannot_be_done_are_shown_as_not_working(make):
    c = make(agent=[CSS])
    c.walks = [{"ok": False, "step": 1, "error": "找不到按鈕", "shots": [PNG]}]
    found = c.do(JOB)
    assert found["state"] == "ready" and "找不到按鈕" in found["told"]["failing"] and ".shots" not in found["told"]["failing"]
    assert len(c.prompts) == 1


MENDED = writes("app/lookups.py", "x = 3\n")


def fixes(*what):
    return DONE | {"fixed": list(what)}


def test_what_is_serious_is_put_right_once_and_shown_by_a_test_alone(make):
    c = make(agent=[WEB, (MENDED, fixes({"n": 1, "test": "tests/test_x.py::test_quoted"}))])
    c.reviews = [{"found": [finding("high", "同意前就會執行"), finding("medium", "逾時說成沒找到"), finding("low", "小事")]},
                 {"found": [finding("low", "又一個少見的")]}]
    asked = []
    c.reproduces = lambda tests: asked.append(tests) or set(tests)
    found = c.do(JOB)
    assert "同意前就會執行" in c.prompts[1][0] and "逾時說成沒找到" not in c.prompts[1][0] and "小事" not in c.prompts[1][0]
    assert "x = 3" in found["diff"] and asked == [["tests/test_x.py::test_quoted"]]
    assert len(c.reviewed) == 2 and "+x = 3" in c.reviewed[1] and "-x = 1" not in c.reviewed[1]  # only what was put right
    assert "不要再找新的少見情況" in c.asked[3][0]
    assert found["told"]["review"] == {"high": ["同意前就會執行"], "known": ["中等：逾時說成沒找到", "輕微：小事"], "later": False}


def test_what_is_serious_and_not_repaired_does_not_go_live(make):
    c = make(agent=[WEB, *[(NOTHING, fixes())] * 4])
    c.reviews = [{"found": [finding("high", "同意前就會執行")]}]
    failed = c.do(JOB)
    assert failed["state"] == "failed" and failed["over"] == {"fixed": [], "left": ["同意前就會執行"]} and not c.agent
    assert "ask" not in failed and len(c.prompts) == 5
    # said how to go on: the rounds are counted anew, and it is the same problem that is looked at
    c.agent = [(MENDED, fixes({"n": 1, "test": "tests/test_x.py::test_quoted"}))]
    assert c.do(JOB | {"wish": "再試"})["state"] == "ready"


def test_what_the_second_look_finds_is_put_right_too(make):
    again = writes("app/lookups.py", "x = 4\n")
    c = make(agent=[WEB, (MENDED, fixes({"n": 1, "test": "tests/test_x.py::test_quoted"})),
                    (again, fixes({"n": 2, "test": "tests/test_x.py::test_quoted"}))])
    c.reviews = [{"found": [finding("high", "甲")]}, {"found": [finding("high", "乙")]}]
    found = c.do(JOB)
    assert found["state"] == "ready" and found["told"]["fixed"] == ["甲", "乙"] and len(c.reviewed) == 3


def test_a_repair_has_to_come_with_a_test_that_shows_the_problem(make):
    for test, shows in (("tests/test_x.py::test_made_up", True), ("tests/test_x.py::test_quoted", False)):
        answer = fixes({"n": 1, "test": test})
        c = make(agent=[WEB, (MENDED, answer), *[(NOTHING, answer)] * 3])
        c.reviews = [{"found": [finding("high", "同意前就會執行")]}]
        c.reproduces = lambda tests, shows=shows: set(tests) if shows else set()  # passes on the version with the problem too
        failed = c.do(JOB)
        assert failed["state"] == "failed" and "重現" in failed["error"]
        c.do(JOB | {"do": "dropping"})


def test_what_has_no_known_level_counts_as_serious(make):
    found = accept.found({"found": [finding("?", "a"), finding("low", "b"), finding("medium", ""), "x"]})
    assert [(x["n"], x["level"]) for x in found] == [(1, "high"), (2, "low")] and accept.found({}) is None


def test_without_a_review_there_is_nothing_to_approve(make):
    c = make(agent=[WEB])
    c.reviews = [Stop("壞了")]
    failed = c.do(JOB)
    assert failed["state"] == "failed" and "審查沒有完成" in failed["error"]
    c.reviews = [{"nonsense": 1}] * 2
    assert "審查沒有完成" in c.do(JOB)["error"]
    c.reviews = [{"nonsense": 1}, {"found": []}]  # asked once more
    assert c.do(JOB)["state"] == "ready"


def test_a_review_that_was_cut_off_goes_on_where_it_was(make):
    c = make(agent=[WEB])
    c.reviews = [Later()]
    assert c.do(JOB)["state"] not in ("ready", "failed")
    c.reviews = [{"found": [finding("low", "小事")]}]
    assert c.do(JOB)["told"]["review"]["known"] == ["輕微：小事"] and len(c.reviewed) == 1  # read once, only sorted later


def test_the_agent_cannot_write_its_own_review(make):
    c = make(agent=[(WEB[0], DONE | {"review": {"session": "x", "commit": "x", "found": []}, "seen": "x", "known": ["x"]})])
    c.reviews = [{"found": [finding("low", "小事")]}]
    assert c.do(JOB)["told"]["review"]["known"] == ["輕微：小事"] and len(c.reviewed) == 1


def test_a_change_is_reviewed_once_whatever_is_wished_after(make):
    c = make(agent=[WEB, (writes("app/lookups.py", "x = 2\ny = 1\n"), DONE)])
    c.reviews = [{"found": [finding("low", "小事")]}]
    found = c.do(JOB)
    second = c.do(JOB | {"wish": "再改", "commit": found["commit"]})
    assert second["state"] == "ready" and len(c.reviewed) == 1
    assert second["told"]["review"] == {"high": [], "known": ["輕微：小事"], "later": True}


def test_the_fix_of_a_review_is_only_tested(make):
    c = make(agent=[WEB])
    found = c.do(JOB | {"audited": True})
    assert found["state"] == "ready" and not c.asked and found["told"]["review"] == {"skipped": True}


def test_following_walks_again_and_keeps_what_was_told(make):
    c = make(agent=[WEB])
    c.reviews = [{"found": [finding("low", "小事")]}]
    found = c.do(JOB)
    moves_on(c)
    newer = c.do(JOB | {"do": "following", "commit": found["commit"]})
    assert newer["same"] and newer["told"] == found["told"] and len(c.reviewed) == 1
    # repaired on the way: not reviewed again, and the user is told so
    c.tests, c.agent = [(False, "1 failed")], [(MENDED, DONE)]
    moves_on(c, "again.txt")
    newer = c.do(JOB | {"do": "following", "commit": newer["commit"]})
    assert newer["fixed"] == "tests" and newer["told"]["review"]["later"] and len(c.reviewed) == 1
    # one from before there were explanations gets them on the way
    (c.state / "7/said.json").write_text(json.dumps({"summary": "s", "try": ["按它"]}))
    c.agent = [(NOTHING, DONE)]
    moves_on(c, "more.txt")
    late = c.do(JOB | {"do": "following", "commit": newer["commit"]})
    assert late["fixed"] == "told" and late["told"]["can"] == ["可以查主機"] and len(c.reviewed) == 2


def test_the_starter_is_out_of_reach(make):
    found = make(agent=[(writes("runner/start.py", "x\n"), DONE)]).do(JOB)
    assert found["state"] == "failed" and "啟動器" in found["error"]


def test_old_data_has_to_open_after_going_back(make):
    c = make(agent=[(writes("app/store.py", "x\n"), DONE)])
    c.old_version_opens = lambda id, tree: "改過的資料庫，退回上一版後會打不開"
    assert "打不開" in c.do(JOB)["told"]["failing"]


def test_going_back_is_a_new_commit_and_the_change_can_be_made_better(make):
    c = make(agent=[WEB])
    before = c.base()
    found = c.do(JOB)
    assert live(c, found)["state"] == "live"
    c.scripts.clear()
    back = c.do(JOB | {"do": "undoing", "up": True})
    assert back["state"] == "undone" and not back["restart"] and ("center.sh",) in [s[1:] for s in c.scripts]
    assert (c.root / "app/lookups.py").read_text() == "x = 1\n" and git(c.root, "diff", before, "HEAD") == ""
    assert found["commit"] in git(c.root, "log", "--format=%H")  # nothing is taken out of the history
    c.agent = [(writes("app/lookups.py", "x = 2\ny = 1\n"), DONE)]
    better = c.do(JOB | {"wish": "再改", "commit": back["commit"]})
    assert better["state"] == "ready" and "+x = 2" in better["diff"] and "+y = 1" in better["diff"]
    assert "## 需求" in c.prompts[-1][0] and "再改" in c.prompts[-1][0]  # a new conversation has to be told everything
    assert live(c, better)["state"] == "live" and "y = 1" in (c.root / "app/lookups.py").read_text()


def test_going_back_past_a_second_try_and_beside_something_newer(make):
    c = make(agent=[WEB, (writes("app/lookups.py", "x = 3\n"), DONE)])
    before = c.base()
    live(c, c.do(JOB))
    second = c.do(JOB | {"wish": "再改", "up": True, "commit": c.base()})
    assert "-x = 2" in second["diff"]  # only what is new since the version in use
    c.do(JOB | {"do": "keeping", "commit": second["commit"], "reviewed": True, "up": True})
    moves_on(c)
    assert c.do(JOB | {"do": "undoing", "up": True})["state"] == "undone"
    assert (c.root / "app/lookups.py").read_text() == "x = 1\n" and (c.root / "other.txt").exists()
    assert git(c.root, "diff", "--name-only", before, "HEAD") == "other.txt"


def test_what_cannot_go_back_stays_in_use(make):
    c = make(agent=[WEB])
    live(c, c.do(JOB))
    assert "不能直接退回" in c.do(JOB | {"do": "undoing", "id": 8})["error"]
    moves_on(c, "app/lookups.py", "x = 9\n")
    head = c.base()
    assert "改到同一處" in c.do(JOB | {"do": "undoing"})["error"] and c.base() == head
    assert not (c.state / "back-7").exists() and git(c.root, "status", "--porcelain") == ""


def test_each_can_go_back_after_another_went_live(make):
    c = make(agent=[WEB, (writes("app/other.py", "y = 1\n"), DONE)])
    live(c, c.do(JOB))
    c.do(JOB | {"id": 8, "do": "keeping", "commit": c.do(JOB | {"id": 8})["commit"], "reviewed": True})
    assert c.do(JOB | {"do": "undoing", "up": True})["state"] == "undone"
    assert (c.root / "app/lookups.py").read_text() == "x = 1\n" and (c.root / "app/other.py").exists()
    assert c.do(JOB | {"id": 8, "do": "undoing", "up": True})["state"] == "undone" and not (c.root / "app/other.py").exists()


def test_what_went_live_before_there_was_a_record_for_each_can_go_back(make):
    c = make(agent=[WEB])
    live(c, c.do(JOB))
    (c.state / "live-7.json").unlink()
    assert c.do(JOB | {"do": "undoing", "up": True})["state"] == "undone" and not c.live.exists()


def test_a_new_background_service_has_the_one_before_beside_it(make, monkeypatch):
    monkeypatch.setattr("runner.change.SERVICE_PYTHON", sys.executable)
    c = make(agent=[(writes("runner/worker.py", "x = 1\n"), DONE)])
    (c.root / "runner").mkdir()
    moves_on(c, "runner/__init__.py", "")
    moves_on(c, "runner/worker.py", "x = 0\n")
    assert live(c, c.do(JOB))["restart"]
    beside = c.state.parent
    assert (beside / "good/runner/worker.py").read_text() == "x = 0\n" and json.loads((beside / "trying.json").read_text()) == {"id": 7}
    (beside / "fallen.json").write_text("{}")
    assert c.do(JOB | {"do": "undoing"})["restart"]
    assert not (beside / "fallen.json").exists() and not (beside / "trying.json").exists()
    assert (c.root / "runner/worker.py").read_text() == "x = 0\n"


# the starter, with stand-ins for the service
@pytest.fixture
def service(tmp_path):
    def write(where, code):
        (tmp_path / where / "runner").mkdir(parents=True, exist_ok=True)
        (tmp_path / where / "runner/worker.py").write_text(f"import os, sys, time\nready = {str(tmp_path / 'ready')!r}\n{code}\n")
    made = Service(tmp_path / "repo", tmp_path, limit=2, pause=0)
    made.write = write
    yield made
    made.stop()


GOES = "open(ready, 'w').close()\nopen(os.path.join(os.path.dirname(ready), 'ran'), 'a').write(os.environ['WORKBENCH_STARTED_FROM'] + '\\n')"


def ran(service):
    return [Path(x).name for x in (service.state / "ran").read_text().split()]


def test_a_repair_after_falling_back_is_really_used(make, monkeypatch):
    monkeypatch.setattr("runner.change.SERVICE_PYTHON", sys.executable)
    c = make(agent=[(writes("runner/worker.py", "x = 1\n"), DONE)])
    (c.root / "runner").mkdir()
    moves_on(c, "runner/__init__.py", "")
    moves_on(c, "runner/worker.py", "x = 0\n")
    beside = c.state.parent
    live(c, c.do(JOB))
    (beside / "fallen.json").write_text('{"id": 7}')  # it did not start, and taking it back did not work either
    c.agent = [(writes("runner/worker.py", "x = 2\n"), DONE)]
    better = c.do(JOB | {"wish": "修好", "up": True, "commit": c.base()})
    assert c.do(JOB | {"do": "keeping", "commit": better["commit"], "reviewed": True, "up": True})["state"] == "live"
    assert not (beside / "fallen.json").exists() and (beside / "trying.json").exists()
    assert (beside / "good/runner/worker.py").read_text() == "x = 0\n"  # not the one that is known not to start


def test_a_center_that_is_out_of_reach_is_not_the_services_fault(service):
    service.write("repo", "time.sleep(60)")
    service.trying.write_text('{"id": 7}')
    service.limit, answers = .3, [False, False, True]
    service.reachable = lambda: answers.pop(0)
    service.once()
    assert service.fallen.exists() and answers == []  # given more time as long as nobody could have reached it


@pytest.mark.parametrize("bad, why", [("sys.exit(1)", "馬上停掉"), ("time.sleep(60)", "秒內沒有")])
def test_a_service_that_does_not_get_going_makes_way_for_the_one_before(service, bad, why):
    service.write("repo", bad)
    service.write("good", GOES)
    service.trying.write_text('{"id": 7}')
    service.once()
    fallen = json.loads(service.fallen.read_text())
    assert fallen["id"] == 7 and why in fallen["why"] and not service.trying.exists() and service.child.poll() is not None
    service.once()
    assert ran(service) == ["good"]
    service.fallen.unlink()  # taken back: from the folder in use again
    service.write("repo", GOES)
    service.once()
    assert ran(service) == ["good", "repo"]


def test_a_service_that_works_stays(service):
    service.write("repo", GOES)
    service.trying.write_text('{"id": 7}')
    service.once()
    assert not service.trying.exists() and not service.fallen.exists() and ran(service) == ["repo"]


def test_the_starter_ends_with_what_it_started(tmp_path):
    (tmp_path / "repo/runner").mkdir(parents=True)
    (tmp_path / "repo/runner/worker.py").write_text(
        f"import os, time\nopen({str(tmp_path / 'pid')!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
    (tmp_path / "start.py").write_bytes((Path(__file__).parent.parent / "runner/start.py").read_bytes())
    starter = subprocess.Popen([sys.executable, str(tmp_path / "start.py"), str(tmp_path / "repo")])
    end = time.monotonic() + 10
    while not ((pid := tmp_path / "pid").exists() and pid.read_text()) and time.monotonic() < end:
        time.sleep(.05)
    starter.terminate()
    assert starter.wait(10) == 0 and not Path(f"/proc/{pid.read_text()}").exists()


# findings of the review of all this
def test_the_reviewer_shares_nothing_with_the_one_who_wrote_it(make):
    c = make()
    calls = []
    c._bounded = lambda name, argv, limit, prompt="": calls.append(argv) or subprocess.CompletedProcess(argv, 0, b'{"result": "x"}', b"")
    (c.state / "7").mkdir(parents=True)
    for folder in ("src", "review"):
        Changer.write(c, 7, "x", "s", folder=folder)
    homes = [next(x.split(":")[0] for x in argv if x.endswith(":/home/wb/.claude")) for argv in calls]
    assert len(set(homes)) == 2


@pytest.mark.parametrize("name", ["CLAUDE.md", "app/Claude.local.md", ".claude/commands/code-review.md", "AGENTS.md", ".mcp.json", "REVIEW.md",
                                  "中/CLAUDE.md", "a b/CLAUDE.md", 'x"y/CLAUDE.md'])
def test_nothing_that_tells_the_reviewer_what_to_do_is_taken(make, name):
    failed = make(agent=[(writes(name, "x\n"), DONE)]).do(JOB)
    assert failed["state"] == "failed" and ("指示檔" in failed["error"] or "檔名" in failed["error"])


@pytest.mark.parametrize("line, shows", [
    ("FAILED tests/test_x.py::test_a - assert 1 == 2", True), ("FAILED tests/test_x.py::test_a[b] - AssertionError: x", True),
    ("ERROR tests/test_x.py", False), ("FAILED tests/test_x.py::test_a - ImportError: cannot import name 'y'", False),
    ("FAILED tests/test_x.py::test_a - AttributeError: module 'm' has no attribute 'y'", False), ("PASSED tests/test_x.py::test_a", False)])
def test_only_a_wrong_result_shows_the_problem(line, shows):
    assert accept.failing(["1 failed", line], ["tests/test_x.py::test_a"]) == ({"tests/test_x.py::test_a"} if shows else set())


def test_a_wish_for_what_is_live_reaches_the_agent(make):
    c = make(agent=[WEB, (MENDED, DONE)])
    live(c, c.do(JOB))
    c.do(JOB | {"wish": "再快一點", "up": True, "commit": c.base()})
    assert "再快一點" in c.prompts[-1][0] and "## 需求" in c.prompts[-1][0]


def test_what_can_be_tried_though_it_is_not_a_page(make):
    found = make(agent=[(WEB[0], DONE | {"visible": True})]).do(JOB)
    assert found["looks"] and found["guarded"] and found["told"]["steps"] and found["told"]["can"]


def test_going_back_closes_the_trial(make):
    c = make(agent=[WEB])
    live(c, c.do(JOB))
    c.scripts.clear()
    c.do(JOB | {"do": "undoing", "up": True, "slot": 2})
    assert ("trial.sh", "down", "2") in [s[1:] for s in c.scripts]


def test_the_version_before_can_write_too(tmp_path, monkeypatch):
    if Path("/dev/shm").is_dir():  # it writes many databases, in programs of their own: in memory they do not wait
        monkeypatch.setattr(tempfile, "tempdir", "/dev/shm")
    here = Path(__file__).parent.parent

    def version(name, change=lambda text: text):
        (tmp_path / name).mkdir()
        shutil.copytree(here / "app", tmp_path / name / "app", ignore=shutil.ignore_patterns("__pycache__"))
        store = tmp_path / name / "app/store.py"
        text = change(store.read_text())
        store.write_text(text)
        return tmp_path / name
    old = version("old")
    at, more = "source TEXT NOT NULL, text", "source TEXT NOT NULL, extra TEXT{}, text"
    assert at in (old / "app/store.py").read_text()
    assert olddata.problem(version("fine", lambda s: s.replace(at, more.format(" NOT NULL DEFAULT ''"), 1)), old) == ""
    assert "extra" in olddata.problem(version("bad", lambda s: s.replace(at, more.format(" NOT NULL"), 1)), old)


def test_going_back_leaves_what_the_user_committed_between_two_versions(make):
    c = make(agent=[WEB, (writes("app/lookups.py", "x = 3\n"), DONE)])
    live(c, c.do(JOB))
    moves_on(c)
    second = c.do(JOB | {"wish": "再改", "up": True, "commit": c.base()})
    assert c.do(JOB | {"do": "keeping", "commit": second["commit"], "reviewed": True, "up": True})["state"] == "live"
    back = c.do(JOB | {"do": "undoing", "up": True})
    assert back["state"] == "undone" and (c.root / "app/lookups.py").read_text() == "x = 1\n" and (c.root / "other.txt").exists()
    tree = c.state / "7/tree"
    assert (tree / "app/lookups.py").read_text() == "x = 3\n" and git(tree, "diff", "--name-only", c.base(), "HEAD") == "app/lookups.py"
