#!/opt/venv/bin/python -I
"""Every command of an agent that writes code, with a time limit. options() is for the container it runs in; there Claude
Code starts each command through this file:

    limit.py '<command>'

What takes too long is stopped with all it started, and the agent is told what was still running.
"""
import ctypes
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

SECONDS = 180
SHOWN = 8  # of what was still running


def options(box: Path) -> list[str]:
    """For docker run. box: the folder of this piece of work, where a copy goes: nothing else is mounted."""
    here = box.resolve() / "limit.py"
    here.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(__file__, here)
    here.chmod(0o755)
    longer = str((SECONDS + 20) * 1000)  # this file stops it first, and says why
    env = {"CLAUDE_CODE_SHELL_PREFIX": "/opt/limit.py", "BASH_DEFAULT_TIMEOUT_MS": longer, "BASH_MAX_TIMEOUT_MS": longer,
           "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
           "PYTEST_ADDOPTS": f"-o faulthandler_timeout={SECONDS // 2}"}  # a test that hangs shows where
    # --init: without it nothing takes away what has ended, such as browsers, until no more can be started
    return ["--init", "-v", f"{here}:/opt/limit.py:ro",
            *(word for name, value in env.items() for word in ("-e", f"{name}={value}"))]


def started(by: int) -> dict[int, str]:
    """All that a process started, and theirs: number -> command."""
    under: dict[int, list[int]] = {}
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            state, parent = path.read_text(errors="replace").rsplit(")", 1)[1].split()[:2]
        except OSError:
            continue
        if state != "Z":
            under.setdefault(int(parent), []).append(int(path.parent.name))
    found, todo = {}, [by]
    while todo:
        for pid in under.get(todo.pop(), []):
            todo.append(pid)
            try:
                found[pid] = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
            except OSError:
                pass
    return found


def stop_all() -> None:
    end = time.monotonic() + 5
    while (left := started(os.getpid())) and time.monotonic() < end:
        for pid in left:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(.05)


def main() -> int:
    seconds = float(os.environ.get("COMMAND_LIMIT") or SECONDS)
    ctypes.CDLL(None).prctl(36, 1)  # PR_SET_CHILD_SUBREAPER: what leaves its parent stays under this one, and is found
    child = subprocess.Popen(["bash", "-c", sys.argv[1]])
    try:
        code = child.wait(seconds)
        return code if code >= 0 else 128 - code
    except subprocess.TimeoutExpired:
        running = [command for command in started(os.getpid()).values() if command and "shell-snapshots" not in command]  # not the shell around it
        stop_all()
        print(f"\n指令超過 {seconds:g} 秒，已經停掉。停掉時還在跑的（最後的最可能是卡住的地方）：", flush=True)
        for command in running[-SHOWN:]:
            print(f"- {command[:200]}")
        print("不要原樣重跑：把範圍縮小（例如只跑一個測試檔），或找出它在等什麼。", flush=True)
        return 124


if __name__ == "__main__":
    sys.exit(main())
