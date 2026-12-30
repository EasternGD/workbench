"""Reads the user's events with their own calendar tool. Only reads, and only the user's: always --mine.

The tool finds its own account and password; nothing of them is asked for or kept here. Standard library only.
"""
import json
import os
import re
import shutil
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.sources import Problem

TAIPEI = ZoneInfo("Asia/Taipei")
DAYS = 90
TIMEOUT = 180
MOST = 1000
# what the tool is given of this program's surroundings: none of the workbench's own keys
PASSED = ("HOME", "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "TZ", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
          "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "SSL_CERT_FILE", "HTTP_PROXY", "HTTPS_PROXY",
          "NO_PROXY", "UV_CACHE_DIR")


def _uv() -> str:
    """A background service does not always have the folder of uv in its PATH."""
    if found := shutil.which("uv"):
        return found
    places = (Path.home() / ".local/bin/uv", Path.home() / ".cargo/bin/uv")
    return next((str(p) for p in places if p.is_file()), "uv")


def _first(item: dict, *names):
    return next((item[n] for n in names if item.get(n) not in (None, "")), "")


def _when(value, all_day: bool) -> tuple[str, bool]:
    """A date for a whole day, else the time with its zone. ValueError if it is neither."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        moment = datetime.fromtimestamp(value / 1000 if value > 1e11 else value, timezone.utc)
        return (moment.date().isoformat(), True) if all_day else (moment.astimezone(TAIPEI).isoformat(), False)
    if not isinstance(value, str):
        raise ValueError("no time")
    if all_day or len(value) == 10:
        return date.fromisoformat(value[:10]).isoformat(), True
    moment = datetime.fromisoformat(value)
    return (moment if moment.tzinfo else moment.replace(tzinfo=TAIPEI)).isoformat(), False


def _item(given) -> dict:
    if not isinstance(given, dict):
        raise Problem("行事曆工具的輸出看不懂：清單裡有一筆不是行程")
    id = str(_first(given, "id", "uuid", "event_id")).strip()
    title = str(_first(given, "title", "summary")).strip()
    try:
        start, all_day = _when(_first(given, "start", "start_at", "startAt"),
                               _first(given, "all_day", "allDay") is True)
        if not id:
            raise ValueError("no id")
    except (ValueError, OverflowError, OSError):
        names = "、".join(sorted(str(k)[:30] for k in given)[:20])
        raise Problem(f"行事曆工具的輸出看不懂：找不到編號或開始時間（它給的欄位：{names}）") from None
    original = _first(given, "original_start", "originalStart")
    color = str(_first(given, "color"))
    return {"id": id, "start": start, "all_day": all_day, "title": title or "（沒有標題）",
            "location": str(_first(given, "location", "place")),
            "note": str(_first(given, "note", "notes", "memo", "description")),
            "original": str(original)[:10] if isinstance(original, str) else "",
            "color": color if re.fullmatch(r"#[0-9a-fA-F]{6}", color) else ""}


CALENDARISH = re.compile(r"calendar|行事曆|行程|caldav|(?<![a-z])i?cal(?![a-z])", re.I)


def candidates(repos: dict[str, Path]) -> list[dict]:
    """The commands in the readable repos that look like calendar tools. Nothing is run: only their own words are read."""
    try:
        import tomllib
    except ImportError:
        return []
    found = []
    for name, root in sorted(repos.items()):
        try:
            data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
            project = data.get("project") or {}
            scripts = [*(project.get("scripts") or {}),
                       *(((data.get("tool") or {}).get("poetry") or {}).get("scripts") or {})]
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        try:
            readme = (root / "README.md").read_text(encoding="utf-8", errors="replace")[:600]
        except OSError:
            readme = ""
        if not scripts or not re.fullmatch(r"\S+", name):
            continue
        said = " ".join([name, str(project.get("name")), str(project.get("description")), *scripts, readme])
        if CALENDARISH.search(said):
            found += [{"repo": name, "tool": s} for s in scripts if re.fullmatch(r"\w[\w.-]*", s)]
    return found[:50]


def read(config: dict, now: datetime | None = None) -> dict:
    """All of the user's events from the first of this month to 90 days from today. Problem if they cannot all be read."""
    folder = os.path.expandvars(os.path.expanduser(config.get("dir") or ""))
    if not folder or not os.path.isdir(folder):
        raise Problem("找不到 行事曆工具的資料夾，請到 設定 → 來源 重新連接")
    tool = (config.get("tool") or os.path.basename(os.path.normpath(folder))).strip()
    if not re.fullmatch(r"\w[\w.-]*", tool):
        raise Problem("指令名稱只能用英數字、底線、點和減號，請到 設定 → 來源 重新連接")
    today = (now or datetime.now(TAIPEI)).astimezone(TAIPEI).date()
    first, last = today.replace(day=1).isoformat(), (today + timedelta(days=DAYS)).isoformat()
    argv = [_uv(), "run", "--directory", folder, tool, "list", "--from", first, "--to", last, "--mine"]
    try:
        done = subprocess.run(argv, capture_output=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL,
                              env={k: os.environ[k] for k in PASSED if k in os.environ})
    except subprocess.TimeoutExpired:
        raise Problem("行事曆工具太久沒有回應") from None
    except OSError:
        raise Problem("這台電腦執行不了 uv") from None
    # what the tool printed about the failure is not passed on: it may name the account
    if done.returncode:
        raise Problem(f"行事曆工具執行失敗（結束代碼 {done.returncode}），請在電腦上直接執行一次看原因")
    try:
        found = json.loads(done.stdout.decode("utf-8"))
    except (ValueError, RecursionError):
        raise Problem("行事曆工具的輸出不是 JSON") from None
    if isinstance(found, dict):
        found = found.get("events")
    if not isinstance(found, list):
        raise Problem("行事曆工具的輸出看不懂：找不到行程清單")
    if len(found) > MOST:
        raise Problem(f"行程超過 {MOST} 筆，這次沒有讀")
    return {"from": first, "to": last, "label": (config.get("label") or "").strip() or tool,
            "items": [_item(x) for x in found]}

