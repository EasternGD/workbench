"""What keeps an agent that writes code from waiting for nothing: a limit on each command, and on being quiet."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from runner import change, limit
from runner.change import Changer, Stop

WRAPPER = Path(limit.__file__)


def run(command, seconds="1", **more):
    return subprocess.run([sys.executable, str(WRAPPER), command], capture_output=True, text=True, timeout=30,
                          env={**os.environ, "COMMAND_LIMIT": seconds}, **more)


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def test_a_command_in_time_is_as_it_was():
    done = run("echo out; echo err >&2; exit 3", "20")
    assert (done.returncode, done.stdout, done.stderr) == (3, "out\n", "err\n")


def test_one_that_takes_too_long_is_stopped_with_all_it_started(tmp_path):
    began = time.monotonic()
    # one of them leaves the group, as a browser does
    done = run(f"echo begun; setsid sleep 60 & echo $! > {tmp_path}/pid; sleep 61")
    assert done.returncode == 124 and time.monotonic() - began < 15
    assert "begun" in done.stdout and "超過 1 秒" in done.stdout and "sleep 61" in done.stdout
    assert not alive(int((tmp_path / "pid").read_text()))


def test_it_can_be_run_as_the_agent_runs_it():
    assert os.access(WRAPPER, os.X_OK) and WRAPPER.read_text().startswith("#!/opt/venv/bin/python")


def test_the_options_for_a_container(tmp_path):
    options = limit.options(tmp_path / "box")
    assert "--init" in options  # something there takes away what has ended, such as the browsers
    copy = tmp_path / "box" / "limit.py"
    assert copy.read_text() == WRAPPER.read_text() and os.access(copy, os.X_OK)
    assert f"{copy}:/opt/limit.py:ro" in options and "CLAUDE_CODE_SHELL_PREFIX=/opt/limit.py" in options
    assert "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1" in options and limit.SECONDS == 180


class Writer(Changer):
    """quiet: how many times in a row the agent stops doing anything."""

    def __init__(self, tmp_path, quiet):
        super().__init__(tmp_path, tmp_path / "state", "label")
        self.quiet, self.runs, self.seen = quiet, [], []
        (self.state / "7").mkdir(parents=True)
        self.phase[7] = "building"

    def _call(self, argv, timeout=120, **more):
        if argv[:2] != ["docker", "run"]:
            if argv[:3] == ["docker", "rm", "-f"]:
                self.removed = True
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        self.runs.append((argv, more["input"].decode()))
        self.removed = False
        transcript = self.state / "7" / "session" / "projects" / "-work-src" / "s1.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text("x" * len(self.runs))
        if len(self.runs) <= self.quiet:
            end = time.monotonic() + 10
            while not self.removed and time.monotonic() < end:
                time.sleep(.01)
            return subprocess.CompletedProcess(argv, 137, b"", b"")
        time.sleep(.1)
        self.seen.append(self.phase[7])
        return subprocess.CompletedProcess(argv, 0, json.dumps({"result": "done", "session_id": "s1"}).encode(), b"")

    def _at(self, id, phase):
        self.phase[id] = phase


@pytest.fixture
def quickly(monkeypatch):
    monkeypatch.setattr(change, "QUIET", .3)
    monkeypatch.setattr(change, "WATCH", .02)


def test_an_agent_that_does_nothing_is_started_again_where_it_was(tmp_path, quickly):
    c = Writer(tmp_path, quiet=1)
    shown = []
    keep = c._stuck
    c._stuck = lambda id: (keep(id), shown.append(c.phase[id]))
    assert c.write(7, "做這件事", "s1", fresh=True)["text"] == "done"
    assert shown == ["stuck"] and c.phase[7] == "building"
    (first, prompt), (second, again) = c.runs
    assert "--session-id" in first and prompt == "做這件事"
    assert second[second.index("--resume") + 1] == "s1" and "沒有任何進展" in again
    assert "--init" in first and "CLAUDE_CODE_SHELL_PREFIX=/opt/limit.py" in first


def test_it_is_not_started_again_for_ever(tmp_path, quickly):
    c = Writer(tmp_path, quiet=9)
    with pytest.raises(Stop, match="一直卡住"):
        c.write(7, "做這件事", "s1", fresh=True)
    assert len(c.runs) == 1 + change.STUCK_TRIES
