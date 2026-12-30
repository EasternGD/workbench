"""Starts the background service, and goes back to the last good version when a new one does not get going.

    start.py <folder of the workbench>

deploy/local.sh puts a copy of this file beside the service's data and starts that one, so that no improvement can
change what has to work when an improvement does not. Files beside it: trying.json, a new version went live and has to
prove itself; ready, written by the service once it works; good/, the version before; fallen.json, good/ is in use.
"""
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

TIME = 120  # seconds to get going
DEATHS = 3


class Service:
    def __init__(self, repo: Path, state: Path, argv=(sys.executable, "-m", "runner.worker"), limit: float = TIME,
                 pause: float = 10):
        self.repo, self.state, self.argv, self.limit, self.pause = repo, state, list(argv), limit, pause
        self.child: subprocess.Popen | None = None
        self.trying, self.ready, self.fallen = state / "trying.json", state / "ready", state / "fallen.json"

    def begin(self) -> None:
        self.ready.unlink(missing_ok=True)
        good = self.state / "good"
        where = good if self.fallen.exists() and (good / "runner").is_dir() else self.repo
        self.child = subprocess.Popen(self.argv, cwd=where, env={
            **os.environ, "WORKBENCH_ROOT": str(self.repo), "WORKBENCH_STARTED_FROM": str(where)})

    def stop(self) -> None:
        if self.child and self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(5)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()

    @staticmethod
    def reachable() -> bool:
        """Whether the center answers at all, asked without the version that has to prove itself."""
        try:
            urllib.request.urlopen(os.environ["WORKBENCH_URL"] + "/login", timeout=5).close()
        except (urllib.error.HTTPError, KeyError):
            return True
        except (OSError, ValueError):
            return False
        return True

    def proves_itself(self) -> str:
        """Empty once it works, or why it does not."""
        end, deaths = time.monotonic() + self.limit, 0
        while True:
            if time.monotonic() >= end:
                if self.reachable():
                    break
                end = time.monotonic() + self.limit  # no version could have done it
            if self.ready.exists():
                return ""
            if self.child.poll() is not None:
                deaths += 1
                if deaths == DEATHS:
                    return f"啟動後馬上停掉，試了 {DEATHS} 次"
                self.begin()
            time.sleep(.2)
        return f"{round(self.limit)} 秒內沒有連上中心並完成自我檢查"

    def once(self) -> None:
        """Until the service ends."""
        self.begin()
        if self.trying.exists() and not self.fallen.exists():
            if why := self.proves_itself():
                self.stop()
                try:
                    id = json.loads(self.trying.read_text())["id"]
                except (ValueError, KeyError, TypeError):
                    id = 0
                print("the new version did not get going, back to the one before:", why, flush=True)
                self.fallen.write_text(json.dumps({"id": id, "why": why}))
                self.trying.unlink()
                return
            self.trying.unlink()
        code = self.child.wait()
        time.sleep(self.pause if code else 0)  # 0: it asked to be started again


def main() -> None:
    service = Service(Path(sys.argv[1]).resolve(), Path(__file__).resolve().parent)

    def end(*_):
        sys.exit(0)  # leaves what it is waiting for; waiting again in here would never end
    signal.signal(signal.SIGTERM, end)
    signal.signal(signal.SIGINT, end)
    try:
        while True:
            service.once()
    finally:
        service.stop()


if __name__ == "__main__":
    main()
