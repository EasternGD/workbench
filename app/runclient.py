"""What running the agent once returns."""
from collections.abc import Callable
from dataclasses import dataclass

NO_ACCOUNT = "no Claude account"  # the computer has no sign-in yet, so no agent was started


@dataclass
class RunResult:
    ok: bool
    text: str = ""
    session_id: str | None = None
    rate_limited: bool = False
    error: str = ""
    ran: str = ""  # what was looked up for it, as it came back


Run = Callable[..., RunResult]  # (prompt, session_id=None, model=None, lookups=None, images=())
