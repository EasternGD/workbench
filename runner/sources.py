"""Reads the sources the user connected, on the user's computer, and sends what is new to the center.

    python3 -m runner.sources connect <source>    fill in, try out, and show on the page what it would bring
                                                  (after filling in on the page: only the password is asked for)
    python3 -m runner.sources remove <source>     forget what was filled in, password included

What is filled in, the password too, is kept here only, beside the other secrets, which no agent sees. What a source
is and how it is read is in its folder under app/sources. Standard library only.
"""
import getpass
import importlib
import json
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import sources
from app.sources import Problem

PREVIEW_DAYS = 30
OVERLAP = timedelta(minutes=10)  # read again, for what was written late; the ids keep it from coming twice
FAILURES = 3  # in a row before a conversation is opened about it
LONGEST_WAIT = 900
KEPT = 3000  # ids remembered
DOWN = "~connection"


def config_file(secrets: Path, name: str) -> Path:
    sources.named(name)
    return secrets / "workbench" / "sources" / f"{name}.json"


def _write(path: Path, data: dict) -> None:
    """Readable by the user only, from the first byte on."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    new = path.with_suffix(".new")
    new.unlink(missing_ok=True)
    with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False)
    new.replace(path)


def asked_file(secrets: Path, name: str) -> Path:
    """What was filled in on the page and still waits for the password."""
    return config_file(secrets, name).with_suffix(".asked.json")


def _read(path: Path) -> dict:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def _hide(items: list[dict], scrub) -> None:
    """Lines with passwords do not leave this computer. A title is never left empty."""
    for item in items:
        for key in ("title", "location", "note"):
            item[key] = scrub(item[key])
        item["title"] = item["title"].strip() or "（標題含密碼，已遮住）"


def adapter(name: str):
    return importlib.import_module(f"app.sources.{name}.adapter")


class Poller:
    def __init__(self, secrets: Path, state: Path, root: Path, post, scrub=None, repos=None):
        """repos(): the readable repos, by name."""
        self.secrets, self.state, self.root, self.post = secrets, state, root, post
        self.repos = repos or (lambda: {})
        self.scrub = scrub or _without_passwords
        self.next: dict[str, float] = {}

    def tick(self, now: float) -> None:
        """now: seconds on a clock that only goes forward."""
        names = [s["id"] for s in sources.listed()]
        problems = {n: _read(self.state / f"{n}.json").get("problem", "") for n in names}
        answer = self.post("/worker/sources", {"root": str(self.root), "problems": problems, "found": self._found(names)})
        for name, ask in (answer.get("connect") or {}).items():
            if name in names:
                self.connect_asked(name, ask)
                self.next.pop(name, None)  # read at once with what is filled in now
        wanted = answer["on"]
        for name, how in wanted.items():
            if name in names and now >= self.next.get(name, 0):
                every = sources.named(name)["every"]
                failures = self.check(name, how["since"], set(how.get("skip") or []))
                self.next[name] = now + min(every * 2 ** min(failures, 8), max(every, LONGEST_WAIT))

    def _found(self, names: list[str]) -> dict:
        try:
            repos = self.repos()
            return {n: adapter(n).candidates(repos) for n in names if sources.named(n).get("kind") == "calendar"}
        except Exception:  # the sources that are on are read all the same
            traceback.print_exc()
            return {}

    def connect_asked(self, name: str, ask: dict) -> None:
        """Write and try what was filled in on the page or agreed to in a conversation."""
        source, path, waiting = sources.named(name), config_file(self.secrets, name), asked_file(self.secrets, name)
        given = ask.get("fields") or {}
        secrets = [f["key"] for f in source["fields"] if f.get("secret")]
        try:
            if source.get("kind") == "calendar":
                repos = self.repos()
                wanted = {"repo": given.get("repo"), "tool": given.get("tool")}
                if wanted not in adapter(name).candidates(repos):  # no folder but a listed one is ever run
                    raise Problem("可讀的 repo 清單裡找不到這個行事曆工具")
                config = {"dir": str(repos[wanted["repo"]]), "tool": wanted["tool"], "label": str(given.get("label") or "")}
                events = adapter(name).read(config)["items"]
                _hide(events, self.scrub)
            else:
                config = {f["key"]: str(given.get(f["key"]) or "").strip() for f in source["fields"] if not f.get("secret")}
                old = _read(path)
                # a password goes only where it was typed for
                if secrets and not (all(old.get(k) for k in secrets) and all(old.get(k) == v for k, v in config.items())):
                    _write(waiting, {"id": ask["id"], "fields": config})
                    self.post(f"/worker/sources/{name}/failed", {"asked": ask["id"], "password": True})
                    return
                config |= {k: old[k] for k in secrets}
                adapter(name).connect(config)
                events, _, _ = adapter(name).fetch(config, datetime.now(timezone.utc) - timedelta(days=PREVIEW_DAYS),
                                                   {}, logs=False)
        except Exception as exc:
            if not isinstance(exc, Problem):
                traceback.print_exc()
            why = str(exc) if isinstance(exc, Problem) else f"讀取時出錯（{type(exc).__name__}）"
            self.post(f"/worker/sources/{name}/failed", {"asked": ask["id"], "why": why})
            return
        _write(path, config)
        waiting.unlink(missing_ok=True)
        self.post(f"/worker/sources/{name}/preview", {"events": events, "asked": ask["id"]})

    def check(self, name: str, since: str, skip: set) -> int:
        """Read one source once. How many times in a row that has failed."""
        kept_at = self.state / f"{name}.json"
        kept = _read(kept_at)
        if kept.get("since") != since:  # turned on anew
            kept = {"since": since}
        config = _read(config_file(self.secrets, name))
        started = datetime.now(timezone.utc)
        label = sources.named(name)["name"]
        calendar = sources.named(name).get("kind") == "calendar"
        try:
            if not config:
                raise Problem("這台電腦沒有連線設定，請到 設定 → 來源 重新連接")
            if calendar:  # all there is, each time
                found = adapter(name).read(config)
                _hide(found["items"], self.scrub)
                events, state, passed = [], {}, []
            else:
                cursor = datetime.fromisoformat(kept.get("cursor") or since)
                events, state, passed = adapter(name).fetch(
                    config, cursor - OVERLAP, kept.get("state") or {}, set(kept.get("seen") or []), skip)
        except Exception as exc:
            if not isinstance(exc, Problem):
                traceback.print_exc()
            why = str(exc) if isinstance(exc, Problem) else f"讀取時出錯（{type(exc).__name__}）"
            failures = kept.get("failures", 0) + 1
            down = kept.get("down")
            if failures >= FAILURES and not down:
                down = started.isoformat()
                if not self._send(name, [{"id": f"down/{down}", "key": DOWN, "status": "firing", "time": down,
                                          "title": f"{label} 連不上", "link": "", "body": f"連續 {failures} 次讀不到。{why}"}]):
                    down = None
            _write(kept_at, kept | {"failures": failures, "down": down, "problem": why})
            return failures
        for event in events:
            if event["body"]:
                body = event["body"].replace(config.get("password") or "\0", "（密碼）")
                try:
                    event["body"] = self.scrub(body)
                except Exception:  # unfiltered it does not leave this computer
                    traceback.print_exc()
                    event["body"] = "（log 沒辦法過濾密碼，沒有送出，請點連結查看）"
        if kept.get("down"):
            events.append({"id": f"up/{kept['down']}", "key": DOWN, "status": "resolved", "time": started.isoformat(),
                           "title": f"{label} 接通了", "link": "", "body": ""})
        if calendar and not self.post(f"/worker/calendar/{name}", found)["on"]:
            return 0  # turned off meanwhile
        if events and not self._send(name, events):
            return 0  # turned off meanwhile
        seen = [*(kept.get("seen") or []), *passed, *(e["id"] for e in events)][-KEPT:]
        _write(kept_at, {"since": since, "cursor": started.isoformat(), "state": state, "seen": seen})
        return 0

    def _send(self, name: str, events: list[dict]) -> bool:
        return all(self.post(f"/worker/events/{name}", {"events": events[i:i + 100]})["on"]
                   for i in range(0, len(events), 100))


def _without_passwords(text: str) -> str:
    """When there is no scanner at hand, as in tests: the common forms only."""
    from runner.worker import COMMON_SECRET
    return "\n".join(line for line in text.split("\n") if not COMMON_SECRET.search(line.encode()))


def serve(poller: Poller, pause: float = 10) -> None:
    """Must never end; the main loop says so when the center is away."""
    while True:
        try:
            poller.tick(time.monotonic())
        except (OSError, ValueError):
            pass
        except Exception:
            traceback.print_exc()
        time.sleep(pause)


def connect(name: str, secrets: Path, post, ask=input, secret=getpass.getpass, say=print, again: bool = True) -> bool:
    source = sources.named(name)
    path = config_file(secrets, name)
    say(f"連接 {source['name']}。填的內容只存在這台電腦：{path}")
    pending = _read(asked_file(secrets, name))
    for field in source["fields"]:
        if field["key"] in pending.get("fields", {}):  # to be seen before a password is typed for it
            say(f"{field['label'].split('（')[0]}（網頁上填的）：{pending['fields'][field['key']]}")
    while True:
        old, config = _read(path), dict(pending.get("fields", {}))
        for field in source["fields"]:
            if field["key"] in config:
                continue
            if pending:
                old = {}  # filled in anew: the password is typed anew
            hidden = field.get("secret")
            before = old.get(field["key"], "")
            hint = "（直接按 Enter 沿用之前的）" if before else ""
            typed = (secret if hidden else ask)(f"{field['label']}{hint}：")
            config[field["key"]] = (typed if hidden else typed.strip()) or before
        say("測試連線中…")
        try:
            if source.get("kind") == "calendar":
                events = adapter(name).read(config)["items"]
                found = f"讀到 {len(events)} 筆你的行程"
                _hide(events, _without_passwords)
            else:
                found = adapter(name).connect(config)
                events, _, _ = adapter(name).fetch(config, datetime.now(timezone.utc) - timedelta(days=PREVIEW_DAYS),
                                                   {}, logs=False)
            break
        except Problem as exc:
            say(f"沒有連上：{exc}")
            if not again or ask("再填一次嗎？(Y/n) ").strip().lower() == "n":
                return False
    say(f"連線成功（{found}）")
    if config.get("url", "").startswith("http://"):
        say("提醒：這個網址是 http，密碼在網路上傳送時沒有加密。")
    _write(path, config)
    asked_file(secrets, name).unlink(missing_ok=True)
    state = post(f"/worker/sources/{name}/preview", {"events": events, "asked": pending.get("id", "")})["state"]
    say("已更新，繼續使用。" if state == "on" else "到工作台的 設定 → 來源，看過預覽後按「啟用」。")
    return True


def remove(name: str, secrets: Path) -> None:
    config_file(secrets, name).unlink(missing_ok=True)
    asked_file(secrets, name).unlink(missing_ok=True)


def _settings(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    pairs = (line.strip().partition("=") for line in lines if not line.lstrip().startswith("#"))
    return {name.removeprefix("export ").strip(): value.strip().strip("\"'") for name, equals, value in pairs if equals}


def main(argv: list[str]) -> int:
    ids = [s["id"] for s in sources.listed()]
    if len(argv) != 2 or argv[0] not in ("connect", "remove") or argv[1] not in ids:
        print(f"用法：python3 -m runner.sources connect|remove {'|'.join(ids)}", file=sys.stderr)
        return 2
    home = Path.home()
    settings = _settings(Path(os.environ.get("CFG") or home / ".config" / "workbench") / "settings.env") | dict(os.environ)
    secrets = Path(os.path.expandvars(os.path.expanduser(settings.get("SECRETS_DIR") or "~/.config/secrets")))
    if argv[0] == "remove":
        remove(argv[1], secrets)
        print("這台電腦存的連線設定已刪除。頁面上也要按「停用」。")
        return 0
    settings = _settings(secrets / "workbench" / "worker.env") | settings
    if not settings.get("WORKBENCH_URL") or not settings.get("WORKER_TOKEN"):
        print("找不到工作台的設定，請先完成 deploy/setup.sh 和 deploy/local.sh", file=sys.stderr)
        return 1

    def post(path: str, body: dict) -> dict:
        request = urllib.request.Request(settings["WORKBENCH_URL"] + path, data=json.dumps(body).encode(), headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {settings['WORKER_TOKEN']}"})
        with urllib.request.urlopen(request, timeout=40) as response:
            return json.loads(response.read())

    try:
        return 0 if connect(argv[1], secrets, post) else 1
    except (OSError, ValueError) as exc:
        print("連不到工作台，請確認它開著：" + type(exc).__name__, file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print()
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
