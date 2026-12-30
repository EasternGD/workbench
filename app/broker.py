"""Hands agent jobs to the user's own computer, which connects in and asks for them.

The app never needs that computer's address. One job at a time: the app has one worker thread.
"""
import threading
import time
import uuid
from pathlib import Path

from app.runclient import RunResult


class Broker:
    def __init__(self, memory: Path, poll: float = 25, gone: float = 60, limit: float = 1200):
        self._memory, self._poll, self._gone, self._limit = memory, poll, gone, limit
        self._change = threading.Condition()
        self._job: dict | None = None
        self._poller: object = None  # the newest connection; older ones may be dead
        self._result: dict | None = None
        self._abandoned: tuple | None = None  # (job id, question) given up on; its answer may still come
        self._late: tuple | None = None  # (question, answer) for when the same question is asked again
        self._seen = float("-inf")
        self.limited = lambda error: None  # told when an answer runs into the usage limit, and when one does not
        self.usage = lambda: ""  # what the agent is told of the usage limits
        self._found = ""  # looked up for the job at hand, there before the answer is

    # called by the app
    def run(self, prompt: str, session_id: str | None = None, model: str | None = None,
            lookups: dict[str, str] | None = None, images: list[str] = ()) -> RunResult:
        notes = "\n\n".join(p.read_text(encoding="utf-8") for p in sorted(self._memory.glob("*.md")))
        job = {"id": uuid.uuid4().hex, "prompt": f"## 共同記憶\n\n{notes}\n\n{self.usage()}\n\n---\n\n{prompt}",
               "session_id": session_id, "model": model, "lookups": lookups or {}, "images": list(images)}
        question = (prompt, session_id, model, lookups or {}, list(images))
        start = time.monotonic()
        with self._change:
            late, self._late = self._late, None
            if late and late[0] == question:
                return late[1]
            self._job, self._result, self._found = job, None, ""
            self._change.notify_all()
            while self._result is None:
                now = time.monotonic()
                left = min(max(self._seen, start) + self._gone, start + self._limit) - now
                if left <= 0:
                    self._job = None
                    self._abandoned = (job["id"], question)
                    if now - start >= self._limit:
                        return RunResult(False, error="電腦上的 agent 逾時")
                    # not the message's fault: tried again later without using up an attempt
                    return RunResult(False, rate_limited=True, error="電腦已離線")
                self._change.wait(left)
            self._job, self._found = None, ""
            return self._read(self._result)

    @staticmethod
    def _read(result: dict) -> RunResult:
        return RunResult(**{k: result[k] for k in RunResult.__dataclass_fields__ if k in result})

    def online(self) -> bool:
        with self._change:
            return time.monotonic() - self._seen < self._gone

    def shown(self) -> str:
        with self._change:
            return self._found

    def busy(self) -> bool:
        with self._change:
            return self._job is not None

    # called by the worker, through the web app
    def beat(self, job_id: str | None = None) -> bool:
        """Still here. The answer: whether that job is still wanted."""
        with self._change:
            self._seen = time.monotonic()
            self._change.notify_all()
            return bool(self._job) and self._job["id"] == job_id

    def take(self) -> dict | None:
        """The waiting job. The worker asks only when idle, so a job handed out before was lost."""
        self.beat()
        with self._change:
            me = self._poller = object()
            self._change.notify_all()
            self._change.wait_for(lambda: self._job or self._poller is not me, self._poll)
            return self._job if self._poller is me else None

    def found(self, job_id: str, text: str) -> None:
        with self._change:
            if self._job and self._job["id"] == job_id:
                self._found = text

    def finish(self, job_id: str, result: dict) -> None:
        self.beat()
        if result.get("ok") or result.get("rate_limited"):
            self.limited("" if result.get("ok") else str(result.get("error") or "limit"))
        with self._change:
            if self._job and self._job["id"] == job_id:
                self._result = result
                self._change.notify_all()
            elif self._abandoned and self._abandoned[0] == job_id and result.get("ok"):
                self._late, self._abandoned = (self._abandoned[1], self._read(result)), None
