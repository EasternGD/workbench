"""Reads one file from a listed repo for the user's page, under the same rules that cover files from the agent."""
import base64
import os
import stat
from pathlib import Path

from runner.hide import FOLDERS, Hidden, is_secret

MAX_BYTES = 10_000_000


def _open(path: Path) -> int | None:
    """The resolved path itself: not a link put there meanwhile, and nothing that could block."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    if stat.S_ISREG(os.fstat(fd).st_mode) and os.readlink(f"/proc/self/fd/{fd}") == str(path):
        return fd
    os.close(fd)
    return None


def read(repo: str, path: str, repos: dict[str, Path], hidden: Hidden) -> dict:
    """{"data": base64}, or {"error": "missing" | "hidden" | "too_big"}."""
    root = repos.get(repo)
    if root is None or Path(path).is_absolute():
        return {"error": "missing"}
    root = root.resolve()
    try:
        real = (root / path).resolve(strict=True)
    except (OSError, ValueError, RuntimeError):  # not there, not a name, links in a circle
        return {"error": "missing"}
    if not real.is_relative_to(root):
        return {"error": "missing"}
    parts = [*Path(path).parts, *real.relative_to(root).parts]
    if any(is_secret(part) or part.lower() in FOLDERS for part in parts):
        return {"error": "hidden"}
    covered, folders = hidden.find([r.resolve() for r in repos.values()])  # a link called .env covers what it points to
    if real in covered or any(real.is_relative_to(f) for f in folders):
        return {"error": "hidden"}
    fd = _open(real)
    if fd is None:
        return {"error": "missing"}
    with os.fdopen(fd, "rb") as file:
        if os.fstat(fd).st_size > MAX_BYTES:
            return {"error": "too_big"}
        data = file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            return {"error": "too_big"}
    return {"data": base64.b64encode(data).decode()}
