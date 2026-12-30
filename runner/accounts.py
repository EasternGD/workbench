"""The user's own Claude accounts. Claude Code signs in and renews; this only has it do so, and says which one is in use.

Each account has a folder of its own under ~/.config/secrets/claude, which no agent sees. The user's own
Claude Code is another sign-in and is never touched.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

URL = re.compile(r"https://\S+")
ID = re.compile(r"[0-9a-f]{12}")
FIRST = "first"  # the long-lived token from before there were accounts
RENEW = 240  # seconds before the end: Claude Code renews by itself when under 5 minutes are left
LOGIN_TIME = 900
ASK_USAGE = 300
MISSING = "電腦上沒有裝 Claude Code。裝好後在電腦上重新執行 deploy/local.sh"
# what Claude Code answers to /usage, which costs nothing
USAGE = re.compile(r"^Current (session|week \(all models\)): (\d+)% used(?:.*resets (\w{3} \d+), (\d+)(?::(\d+))?([ap]m) \(([\w/+-]+)\))?", re.M)
WINDOWS = {"session": ("5h", 5 * 3600), "week (all models)": ("7d", 7 * 86400)}


def read_usage(said: str, now: float) -> dict:
    """In the words of the headers that authproxy keeps."""
    found = {}
    for which, used, day, hour, minute, half, zone in USAGE.findall(said):
        name, reset = WINDOWS[which][0], now + WINDOWS[which][1]
        if day:
            here = datetime.fromtimestamp(now, ZoneInfo(zone))
            at = datetime.strptime(f"{here.year} {day} {hour}:{minute or 0} {half}", "%Y %b %d %I:%M %p").replace(tzinfo=here.tzinfo)
            reset = (at.replace(year=at.year + 1) if at < here - timedelta(days=30) else at).timestamp()
        found |= {f"{name}-utilization": str(int(used) / 100), f"{name}-reset": str(int(reset))}
    return found


def _json(path: Path) -> dict:
    try:
        found = json.loads(path.read_text())
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


class Accounts:
    def __init__(self, root: Path, proxy: Path, first: bool = False, claude: str = "claude"):
        self._root, self._proxy, self._first, self._claude = root, proxy, first, claude
        self._lock = threading.RLock()
        self._login: dict | None = None  # {id, process, url, said}
        self._error = ""
        self._tried = float("-inf")
        self._asked: dict[str, float] = {}  # when its usage was last asked for
        self._lost: set[str] = set()  # could not be renewed
        for folder in (root, proxy):
            folder.mkdir(parents=True, exist_ok=True)
            folder.chmod(0o700)

    def _env(self, id: str) -> dict:
        kept = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC", "WORKER_"))}
        return kept | {"CLAUDE_CONFIG_DIR": str(self._root / id), "BROWSER": "true"}

    def _run(self, id: str, *args: str) -> str:
        return subprocess.run([self._claude, *args], env=self._env(id), cwd=self._root / id, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=90).stdout

    def _ids(self) -> list[str]:
        return sorted(p.name for p in self._root.iterdir() if ID.fullmatch(p.name) and (p / "account.json").exists())

    def _sign_in(self, id: str) -> dict:
        return _json(self._root / id / ".credentials.json").get("claudeAiOauth") or {}

    def current(self) -> str:
        return _json(self._proxy / "current.json").get("id") or (FIRST if self._first else "")

    def state(self) -> dict:
        with self._lock:
            now, found = self.current(), []
            for id in self._ids():
                sign_in = self._sign_in(id)
                who = _json(self._root / id / "account.json")
                found.append({"id": id, "email": who.get("email"), "plan": who.get("plan"),
                              "lost": id in self._lost or not sign_in.get("accessToken"), "ends": (sign_in.get("refreshTokenExpiresAt") or 0) / 1000,
                              "limits": _json(self._proxy / f"limits-{id}.json")})
            if self._first:
                found.append({"id": FIRST, "email": "", "plan": "", "lost": False, "ends": 0, "limits": {}})
            login = self._login
            return {"accounts": [a | {"current": a["id"] == now} for a in found], "error": self._error or ("" if shutil.which(self._claude) else MISSING),
                    "login": {"url": login["url"]} if login else None}

    def do(self, order: dict) -> None:
        with self._lock:
            self._error = ""
            try:
                what, id = order.get("do"), str(order.get("id") or "")
                if what in ("use", "remove") and id not in [*self._ids(), *([FIRST] if self._first else [])]:
                    raise ValueError("找不到這個帳號")
                if what in ("add", "code") and not shutil.which(self._claude):
                    raise ValueError(MISSING)
                {"add": self._add, "cancel": self._stop_login, "code": lambda: self._code(str(order.get("code") or "")),
                 "use": lambda: self._use(id), "remove": lambda: self._remove(id)}[what]()
            except ValueError as exc:
                self._error = str(exc)
            except (OSError, KeyError, subprocess.SubprocessError) as exc:
                self._error = f"沒有成功（{type(exc).__name__}），請再試一次"

    def _add(self) -> None:
        self._stop_login()
        id = uuid.uuid4().hex[:12]
        (self._root / id).mkdir(mode=0o700)
        process = subprocess.Popen([self._claude, "auth", "login", "--claudeai"], env=self._env(id), cwd=self._root / id, text=True,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        login = self._login = {"id": id, "process": process, "url": "", "said": "", "since": time.monotonic()}

        def listen():
            for line in process.stdout:
                if not login["url"] and (url := URL.search(line)):
                    login["url"] = url[0]
                login["said"] = line.strip()

        threading.Thread(target=listen, daemon=True).start()
        self._wait(lambda: login["url"] or process.poll() is not None, 20)
        if not login["url"]:
            self._stop_login()
            raise ValueError("拿不到登入網址，請確認電腦連得到 claude.ai")

    @staticmethod
    def _wait(done, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while not done() and time.monotonic() < end:
            time.sleep(0.05)
        return bool(done())

    def _code(self, code: str) -> None:
        if not (login := self._login) or login["process"].poll() is not None:
            self._stop_login()
            raise ValueError("這次登入已經過期，請重新新增")
        login["said"] = ""
        login["process"].stdin.write("".join(code.split()) + "\n")
        login["process"].stdin.flush()
        self._wait(lambda: login["process"].poll() is not None or login["said"], 45)
        if not self._wait(lambda: login["process"].poll() is not None, 5 if login["said"] else 0):
            raise ValueError("代碼不對，請整段複製（中間有 #）再貼一次")
        id = login["id"]
        if not self._sign_in(id).get("accessToken"):
            self._stop_login()
            raise ValueError("登入沒有成功，請重新新增")
        try:
            status = json.loads(self._run(id, "auth", "status"))
        except ValueError:
            status = {}
        who = {"email": str(status.get("email") or "")[:200], "plan": str(status.get("subscriptionType") or "")[:40],
               "org": str(status.get("orgId") or "")}
        same = [o for o in self._ids() if who["email"] and [_json(self._root / o / "account.json").get(k) for k in ("email", "org")]
                == [who["email"], who["org"]]]
        (self._root / id / "account.json").write_text(json.dumps(who))
        self._login = None
        if self.current() in ("", FIRST, *same):  # signed in again, or the first one there is
            self._use(id)
        self._ask_usage(id)
        for old in same:
            shutil.rmtree(self._root / old)
            (self._proxy / f"limits-{old}.json").unlink(missing_ok=True)

    def _ask_usage(self, id: str) -> None:
        self._asked[id] = time.monotonic()
        try:
            found = read_usage(self._run(id, "-p", "/usage"), time.time())
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            return  # only for show
        if found:
            new = self._proxy / f"limits-{id}.ask"
            new.write_text(json.dumps(found | {"at": time.time()}))
            new.replace(self._proxy / f"limits-{id}.json")

    def _stop_login(self) -> None:
        if login := self._login:
            self._login = None
            if login["process"].poll() is None:
                login["process"].kill()
                login["process"].wait()
            shutil.rmtree(self._root / login["id"], ignore_errors=True)

    def _use(self, id: str) -> None:
        if id == FIRST:
            (self._proxy / "current.json").unlink(missing_ok=True)
            return
        if not self._renewed(id):
            raise ValueError("這個帳號的登入已失效，請用「新增帳號」重新登入")
        self._hand_over(id)

    def _hand_over(self, id: str) -> None:
        new = self._proxy / "current.new"
        new.touch(mode=0o600)
        new.write_text(json.dumps({"id": id, "token": self._sign_in(id)["accessToken"]}))
        new.replace(self._proxy / "current.json")

    def _remove(self, id: str) -> None:
        if id == self.current():
            raise ValueError("使用中的帳號不能移除，請先換到別的帳號")
        if id == FIRST:
            raise ValueError("這個帳號不能在這裡移除")
        self._run(id, "auth", "logout")
        shutil.rmtree(self._root / id)
        (self._proxy / f"limits-{id}.json").unlink(missing_ok=True)

    def _left(self, id: str) -> float:
        return (self._sign_in(id).get("expiresAt") or 0) / 1000 - time.time()

    def _renewed(self, id: str) -> bool:
        """Has Claude Code renew the sign-in if it is about to end: it does so before any question."""
        if self._left(id) < RENEW:
            self._run(id, "-p", "OK", "--model", "claude-haiku-5-5", "--tools", "")
        (self._lost.discard if self._left(id) > 0 else self._lost.add)(id)
        return id not in self._lost

    def keep(self) -> None:
        """Called every half minute: the one in use stays signed in, and an unfinished sign-in ends."""
        with self._lock:
            if self._login and time.monotonic() - self._login["since"] > LOGIN_TIME:
                self._stop_login()
            id = self.current()
            for other in self._ids():  # of the one in use, authproxy hears with every answer
                if (other != id or not (self._proxy / f"limits-{id}.json").exists()) and (
                        time.monotonic() - self._asked.get(other, float("-inf")) > ASK_USAGE):
                    self._ask_usage(other)
            if id in ("", FIRST):
                return
            if self._left(id) < RENEW and time.monotonic() - self._tried < 60:
                return
            if self._left(id) < RENEW:
                self._tried = time.monotonic()
            if self._renewed(id) and _json(self._proxy / "current.json").get("token") != self._sign_in(id)["accessToken"]:
                self._hand_over(id)


def serve(accounts: Accounts, post, pause: float = 30) -> None:
    def keep():
        while True:
            try:
                accounts.keep()
            except Exception as exc:
                print("cannot renew the sign-in:", type(exc).__name__, flush=True)
            time.sleep(pause)

    threading.Thread(target=keep, daemon=True).start()
    while True:
        try:
            if order := post("/worker/accounts", accounts.state()):
                accounts.do(order)
        except Exception:  # must never end; the main loop says so when the center is away
            time.sleep(10)
