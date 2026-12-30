"""Asks the user's computer for one file at a time. Nothing is kept here: the bytes pass through."""
import base64
import threading
import time
import uuid

REASONS = {"missing", "hidden", "too_big", "busy", "offline", "failed"}


class FileError(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Files:
    def __init__(self, wait: float = 10, poll: float = 25):
        self._wait, self._poll = wait, poll
        self._change = threading.Condition()
        self._asked: dict[str, dict] = {}  # not handed out yet
        self._results: dict[str, dict | None] = {}  # one entry for each request that is still waiting
        self._handed: dict[str, float] = {}  # fetched but not answered, and when
        self._poller: object = None  # the newest connection; older ones may be dead
        self._seen = float("-inf")

    def _busy(self) -> bool:
        """It took a file and is still at it: then it does not call in. A full scan takes a minute."""
        return any(time.monotonic() - at < 180 for at in self._handed.values())

    # called by the web app
    def get(self, repo: str, path: str) -> bytes:
        id = uuid.uuid4().hex
        with self._change:
            if time.monotonic() - self._seen > self._poll + 15 and not self._busy():
                raise FileError("offline")
            self._asked[id] = {"id": id, "repo": repo, "path": path}
            self._results[id] = None
            self._change.notify_all()
            try:
                self._change.wait_for(lambda: self._results[id] is not None, self._wait)
                result = self._results[id]
                if result is None:
                    raise FileError("busy" if self._busy() else "offline")
            finally:
                self._asked.pop(id, None)
                del self._results[id]
        try:
            return base64.b64decode(result["data"], validate=True)
        except (KeyError, TypeError, ValueError):
            reason = result.get("error")
            raise FileError(reason if isinstance(reason, str) and reason in REASONS else "failed") from None

    # called by the worker
    def take(self) -> dict | None:
        with self._change:
            me = self._poller = object()
            self._seen = time.monotonic()
            self._handed.clear()  # it asks only when idle
            self._change.notify_all()
            self._change.wait_for(lambda: self._asked or self._poller is not me, self._poll)
            if self._poller is not me or not self._asked:
                return None
            self._seen = time.monotonic()
            job = self._asked.pop(next(iter(self._asked)))
            self._handed[job["id"]] = self._seen
            return job

    def finish(self, id: str, result: dict) -> None:
        with self._change:
            self._seen = time.monotonic()
            self._handed.pop(id, None)
            if id in self._results:
                self._results[id] = result
                self._change.notify_all()
