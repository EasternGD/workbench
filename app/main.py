"""Entry point: the web page, a thread for reminders, and a thread for work that needs the agent."""
import getpass
import os
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

import uvicorn

from app import events
from app.memory import backup
from app.accounts import Accounts, in_words
from app.broker import Broker
from app.files import Files
from app.images import DAYS
from app.runclient import Run
from app.schedule import tick
from app.store import TZ, Store
from app.web import create_app, hash_password
from app.worker import process_one


_last_error: dict[str, str] = {}


def _guard(name: str, part):
    """Run one part of the round; its failure must not stop the others. Repeats are logged once."""
    try:
        result = part()
        _last_error.pop(name, None)
        return result
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        if _last_error.get(name) != error:
            print(f"{name} failed: {error}", flush=True)
        _last_error[name] = error
        return False


def _daily_backup(store: Store, backups: Path) -> None:
    if not (backups / f"workbench-{datetime.now(TZ):%Y%m%d}.db").exists():
        backup(store.path, backups)


def remind(store: Store, now: datetime, backups: Path) -> None:
    """What must be on time, and needs no agent."""
    _guard("reminders", lambda: tick(store, None, now))
    _guard("calendar", lambda: events.due(store, now))
    _guard("images", lambda: store.drop_images(now - timedelta(days=DAYS)))
    _guard("backup", lambda: _daily_backup(store, backups))


def work(store: Store, run: Run | None, now: datetime, notes: Path | None = None) -> bool:
    """One check and one message; run is None while the computer is away. True if a message was processed."""
    if not run:
        return False
    _guard("checks", lambda: tick(store, run, now))
    return _guard("messages", lambda: process_one(store, run, now, notes))


def start(store: Store, broker: Broker, backups: Path, pause: float = 3,
          stop: threading.Event | None = None, notes: Path | None = None) -> None:
    store.recover()  # messages cut off by a restart go back to the queue
    stop = stop or threading.Event()

    def reminders():
        while not stop.wait(pause):
            remind(store, datetime.now(TZ), backups)

    def agent():
        while not stop.is_set():
            if not work(store, broker.run if broker.online() else None, datetime.now(TZ), notes):
                stop.wait(min(pause, 0.5))  # the user is waiting

    for part in (reminders, agent):
        threading.Thread(target=part, daemon=True).start()


def check_secret(secret: str, name: str = "SESSION_SECRET") -> None:
    if len(secret) < 32:
        raise SystemExit(f"{name} 至少要 32 個字元（openssl rand -hex 32）")


def main() -> None:
    if sys.argv[1:] == ["hash"]:
        print(hash_password(getpass.getpass("密碼：")))
        return
    check_secret(os.environ.get("SESSION_SECRET", ""))
    check_secret(os.environ.get("WORKER_TOKEN", ""), "WORKER_TOKEN")
    data = Path(os.environ.get("DATA_DIR", "/data"))
    data.mkdir(parents=True, exist_ok=True)
    store = Store(str(data / "workbench.db"))
    memory = Path(os.environ.get("MEMORY_DIR", "/memory"))
    broker, accounts = Broker(memory), Accounts()
    broker.limited = accounts.limited
    broker.usage = lambda: in_words(accounts.shown())
    start(store, broker, data / "backup", notes=memory)
    app = create_app(store, os.environ["PASSWORD_HASH"], os.environ["SESSION_SECRET"],
                     memory=memory, broker=broker, worker_token=os.environ["WORKER_TOKEN"], files=Files(), accounts=accounts)
    uvicorn.run(app, host="0.0.0.0", port=8000, access_log=False)


if __name__ == "__main__":
    main()
