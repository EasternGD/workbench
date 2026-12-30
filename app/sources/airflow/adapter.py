"""Reads failed and recovered DAG runs from Airflow 2 or 3 through its REST API. Only reads.
Runs on the user's computer, with the standard library only."""
import base64
import http.cookiejar
import json
import re
import socket
import ssl
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode, urlsplit

from app.sources import Problem

TIMEOUT = 20
PAGE = 100
PAGES = 10  # of runs in one look; the newest are read first
LOGS_EACH = 3  # newest failures of a DAG that come with their log
TASKS = 3  # failed tasks of a run whose log is read
LOG_TAIL = 1800  # characters of one task's log: all of them fit in what the center keeps
MOST = 10_000_000  # bytes of one answer; the end of a log is what matters
WRONG = "帳號或密碼不對。請確認能用同一組帳密登入 Airflow 的網頁"
NO_RIGHT = "帳號能登入，但沒有讀取權限。需要能看 DAG 和執行紀錄的角色（例如 Viewer）"


class _Status(Exception):
    def __init__(self, code: int):
        super().__init__(code)
        self.code = code


class _SameHost(urllib.request.HTTPRedirectHandler):
    """A redirect elsewhere would take the password along."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if (old.scheme, old.netloc) != (new.scheme, new.netloc):
            raise Problem(f"這個網址被轉到 {new.scheme}://{new.hostname}。如果那是你的 Airflow，請直接填那個網址")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _Airflow:
    def __init__(self, config: dict):
        self.base = str(config.get("url") or "").strip().rstrip("/")
        parts = urlsplit(self.base)
        if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
            raise Problem("網址要以 http:// 或 https:// 開頭，帳號密碼不要寫在網址裡")
        self.user, self.password = str(config.get("user") or ""), str(config.get("password") or "")
        self.opener = urllib.request.build_opener(_SameHost, urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.headers: dict = {}
        self.version = 0

    def send(self, path: str, data: bytes | None = None, headers: dict | None = None) -> str:
        request = urllib.request.Request(self.base + path, data=data, headers={**self.headers, **(headers or {})})
        try:
            with self.opener.open(request, timeout=TIMEOUT) as response:
                return response.read(MOST).decode(errors="replace")
        except urllib.error.HTTPError as exc:
            raise _Status(exc.code) from None
        except (OSError, ValueError) as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, socket.gaierror):
                why = "找不到這台主機，請確認網址裡的主機名稱"
            elif isinstance(reason, ConnectionRefusedError):
                why = "主機有回應，但這個埠沒有服務，請確認網址裡的埠號"
            elif isinstance(reason, ssl.SSLError):
                why = "HTTPS 憑證有問題，電腦不信任這個網址"
            elif isinstance(reason, TimeoutError):
                why = "等太久沒有回應，請確認這台電腦連得到（例如需要 VPN）"
            else:
                why = f"連線失敗（{type(reason).__name__}）"
            raise Problem(f"連不上：{why}") from None

    def get(self, path: str, query: dict | None = None) -> dict:
        try:
            found = json.loads(self.send(self.api + path + ("?" + urlencode(query) if query else ""),
                                         headers={"Accept": "application/json"}))
        except _Status as exc:
            if exc.code in (401, 403):
                raise Problem(WRONG if exc.code == 401 else NO_RIGHT) from None
            raise Problem(f"Airflow 回應錯誤（HTTP {exc.code}）") from None
        except ValueError:
            raise Problem("回應看不懂，請確認網址是 Airflow 的首頁") from None
        return found if isinstance(found, dict) else {}

    @property
    def api(self) -> str:
        return f"/api/v{2 if self.version == 3 else 1}"

    def _exists(self, path: str) -> bool:
        try:
            self.send(path)
        except _Status as exc:
            if exc.code == 404:
                return False
            if exc.code >= 500:
                raise Problem(f"Airflow 回應錯誤（HTTP {exc.code}）") from None
        return True

    def sign_in(self) -> None:
        if self._exists("/api/v2/version"):
            self.version = 3
            try:
                token = json.loads(self.send("/auth/token", json.dumps(
                    {"username": self.user, "password": self.password}).encode(),
                    {"Content-Type": "application/json"}))["access_token"]
            except _Status as exc:
                raise Problem(WRONG if exc.code in (400, 401, 403) else f"登入失敗（HTTP {exc.code}）") from None
            except (ValueError, KeyError, TypeError):
                raise Problem("登入回應看不懂，請確認網址是 Airflow 的首頁") from None
            self.headers = {"Authorization": f"Bearer {token}"}
        elif self._exists("/api/v1/version"):
            self.version = 2
            pair = base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
            self.headers = {"Authorization": f"Basic {pair}"}
            try:
                self.send("/api/v1/dags?limit=1")
            except _Status as exc:
                if exc.code == 401:  # the API takes no password here: sign in as the web page does
                    self._through_the_page()
        else:
            raise Problem("這個網址找不到 Airflow 的 API，請確認網址（有子路徑要一起填）")
        self.get("/dags", {"limit": 1})

    def _through_the_page(self) -> None:
        self.headers = {}
        try:
            page = self.send("/login/")
            token = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page)
            if token:
                self.send("/login/", urlencode({"username": self.user, "password": self.password,
                                               "csrf_token": token[1]}).encode(),
                          {"Content-Type": "application/x-www-form-urlencoded", "Referer": self.base + "/login/"})
        except _Status:
            pass  # the request that follows says whether it worked

    def runs(self, dag: str, state: str, since: datetime, most: int) -> list[dict]:
        found: list[dict] = []
        while len(found) < most:
            page = self.get(f"/dags/{quote(dag, safe='~')}/dagRuns", {
                "state": state, "end_date_gte": since.astimezone(timezone.utc).isoformat(), "order_by": "-end_date",
                "limit": min(PAGE, most - len(found)), "offset": len(found)})
            batch = page.get("dag_runs") or []
            found += batch
            if not batch or len(found) >= (page.get("total_entries") or 0):
                break
        return found

    def log(self, dag: str, run: str) -> str:
        where = f"/dags/{quote(dag, safe='')}/dagRuns/{quote(run, safe='')}/taskInstances"
        try:
            tasks = self.get(where).get("task_instances") or []
            said = []
            for task in [t for t in tasks if t.get("state") == "failed"][:TASKS]:
                query = {"full_content": "true"}
                if (task.get("map_index") if task.get("map_index") is not None else -1) >= 0:
                    query["map_index"] = task["map_index"]
                text = self.send(f"{self.api}{where}/{quote(task['task_id'], safe='')}/logs/{task.get('try_number') or 1}?"
                                 + urlencode(query), headers={"Accept": "application/json" if self.version == 3 else "text/plain"})
                if self.version == 3:
                    text = _lines(text)
                said.append(f"任務 {task['task_id']} 的 log（最後一段）：\n{text[-LOG_TAIL:].strip()}")
            return "\n\n".join(said) or "沒有失敗的任務（可能是逾時或被手動標成失敗）"
        except (Problem, _Status, KeyError, TypeError, ValueError):
            return "（拿不到 log，請點連結查看）"

    def link(self, dag: str, run: str) -> str:
        dag, run = quote(dag, safe=""), quote(run, safe="")
        if self.version == 3:
            return f"{self.base}/dags/{dag}/runs/{run}"
        return f"{self.base}/dags/{dag}/grid?dag_run_id={run}"


def _lines(text: str) -> str:
    """The log of version 3, which comes as a list of entries."""
    try:
        content = json.loads(text)["content"]
    except (ValueError, KeyError, TypeError):
        return text
    found = []
    for entry in content if isinstance(content, list) else [content]:
        if not isinstance(entry, dict):
            found.append(str(entry))
            continue
        found.append(" ".join(str(entry[k]) for k in ("timestamp", "level", "event") if entry.get(k)))
        errors = entry.get("error_detail")
        found += [f"{e.get('exc_type')}: {e.get('exc_value')}" for e in errors or [] if isinstance(e, dict)]
    return "\n".join(found)


def _time(run: dict) -> datetime:
    at = datetime.fromisoformat(str(run["end_date"]).replace("Z", "+00:00"))
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def connect(config: dict) -> str:
    """Try it out. What was found, in a few words."""
    airflow = _Airflow(config)
    airflow.sign_in()
    airflow.runs("~", "failed", datetime.now(timezone.utc) - timedelta(days=1), 1)
    return f"Airflow {airflow.version}"


def fetch(config: dict, since: datetime, state: dict, seen: set = frozenset(), skip: set = frozenset(),
          logs: bool = True) -> tuple[list[dict], dict, list[str]]:
    """What happened since then: the messages, what to remember for next time, and the ids passed over.

    state["broken"] has the DAGs that failed and have not succeeded since, with the time of the failure.
    """
    airflow = _Airflow(config)
    airflow.sign_in()
    broken = dict(state.get("broken") or {})
    events, passed, failed = [], [], {}
    for run in airflow.runs("~", "failed", since, PAGE * PAGES):  # newest first
        if not run.get("end_date") or run["dag_id"] in skip:
            continue
        dag, at = run["dag_id"], _time(run)
        if dag not in broken or at > datetime.fromisoformat(broken[dag]):
            broken[dag] = at.isoformat()
        id = f"{dag}/{run['dag_run_id']}/{at.isoformat()}"
        if id not in seen:
            failed.setdefault(dag, []).append((id, run, at))
    for dag, found in failed.items():
        kept = found[:LOGS_EACH] if logs else found
        passed += [id for id, _, _ in found[len(kept):]]
        for id, run, at in reversed(kept):
            body = airflow.log(dag, run["dag_run_id"]) if logs else ""
            if len(found) > len(kept) and id == kept[-1][0]:
                body = f"這段時間更早另外還失敗 {len(found) - len(kept)} 次。\n\n{body}"
            events.append({"id": id, "key": dag, "title": f"{dag} 執行失敗", "body": body, "status": "firing",
                           "time": at.isoformat(), "link": airflow.link(dag, run["dag_run_id"])})
    for dag, at in list(broken.items()) if logs else []:
        failure = datetime.fromisoformat(at)
        for run in airflow.runs(dag, "success", failure, 1):
            if _time(run) > failure:
                events.append({"id": f"{dag}/{run['dag_run_id']}/ok/{_time(run).isoformat()}", "key": dag,
                               "title": f"{dag} 已恢復", "body": "", "status": "resolved",
                               "time": _time(run).isoformat(), "link": airflow.link(dag, run["dag_run_id"])})
                del broken[dag]
    events.sort(key=lambda e: datetime.fromisoformat(e["time"]))
    return events, {"broken": broken}, passed
