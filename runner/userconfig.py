"""Writes the user's own settings (~/.config/workbench), and only the five files of app/configrules.py.

Everything is checked here again, whatever the center says. What was there is kept first; when the workbench is not
well afterwards, it is put back.
"""
import json
import os
import tempfile
import time
import traceback
from pathlib import Path

from app import configrules
from runner.advanced import NEVER, SYSTEM
from runner.edit import KEY


class Refused(Exception):
    pass


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _write(path: Path, text: str | None) -> None:
    """text None: there was no such file."""
    path = Path(os.path.realpath(path))  # a link stays a link
    if text is None:
        path.unlink(missing_ok=True)
        return
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, made = tempfile.mkstemp(dir=path.parent, prefix=".new-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
        os.chmod(made, mode)
        os.replace(made, path)
    finally:
        Path(made).unlink(missing_ok=True)


def _name(file: str, line: str) -> str:
    """What names a line: the one with the same name is replaced."""
    if file == "repos.txt":
        return "" if line.lstrip().startswith("#") else (line.split() or [""])[0]
    if file == "settings.env":
        return "" if line.lstrip().startswith("#") else configrules.setting(line)[0]
    return line.strip()


def _lookups(text: str | None, change: dict) -> str:
    try:
        found = json.loads(text or "{}")
        if not isinstance(found, dict):
            raise ValueError
    except ValueError:
        raise Refused("現在的固定查詢清單格式就讀不懂，沒有改它") from None
    for name in change["remove"]:
        if found.pop(name, None) is None:
            raise Refused(f"固定查詢裡沒有 {name}")
    found.update(configrules.entry(line) for line in change["add"])
    return json.dumps(found, ensure_ascii=False, indent=2) + "\n"


def changed_text(text: str | None, change: dict) -> str:
    file = change["file"]
    if file == "lookups.json":
        return _lookups(text, change)
    lines, at = (text or "").splitlines(), None
    for wanted in change["remove"]:
        named = wanted if file != "settings.env" else configrules.setting(wanted)[0]
        hits = [i for i, line in enumerate(lines) if _name(file, line) == named]
        if not hits:
            raise Refused(f"{configrules.FILES[file]}裡沒有要拿掉的：{wanted}")
        at = hits[0] if at is None else min(at, hits[0])
        lines = [line for i, line in enumerate(lines) if i not in hits]
    for new in change["add"]:
        if file == "settings.env":
            key, value = configrules.setting(new)
            new = f'{key}="{value}"'
        same = [i for i, line in enumerate(lines) if _name(file, line) and _name(file, line) == _name(file, new)]
        if same:
            lines[same[0]] = new
            lines = [line for i, line in enumerate(lines) if i not in same[1:]]
            continue
        rows = [i for i, line in enumerate(lines) if line.startswith("|")]
        # in place of what was taken out; a row of a table goes with the table
        where = at if at is not None else rows[-1] + 1 if new.startswith("|") and rows else len(lines)
        lines.insert(where, new)
        at = None if at is None else where + 1
    return "".join(f"{line}\n" for line in lines)


class Config:
    def __init__(self, folder: Path, state: Path, home: Path, secrets: Path, leaks, healthy, offers=None):
        """leaks(text): a password is in it. healthy(changed files): why the workbench is not well, or empty.
        offers(): the fixed queries as they are now, for the center."""
        self.folder, self.state, self.home, self.secrets = folder, state, home, secrets
        self.leaks, self.healthy, self.offers = leaks, healthy, offers

    def do(self, job: dict) -> dict:
        undo = job.get("do") == "undo"
        if not KEY.fullmatch(str(job.get("key"))):
            return {"state": "kept" if undo else "failed", "note": "工作的編號不對"}
        box = self.state / job["key"]
        said = box / f"result-{'undo' if undo else 'write'}.json"
        try:
            if said.is_file():  # done already: the answer got lost
                before = json.loads(said.read_text(encoding="utf-8"))
                if not undo or before.get("state") == "undone":  # one that could not go back is looked at again
                    return before
            result = self._back(box) if undo else self._apply(box, job)
        except Refused as exc:
            result = {"state": "kept" if undo else "failed", "note": str(exc)}
        except Exception as exc:
            traceback.print_exc()
            result = {"state": "kept" if undo else "failed", "note": f"出錯了：{type(exc).__name__}"}
        if not undo or result["state"] == "undone":
            box.mkdir(parents=True, exist_ok=True)
            said.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        return result

    def _path(self, name: str) -> Path:
        path = self.folder / name
        if Path(os.path.realpath(path)).is_relative_to(os.path.realpath(self.secrets)):
            raise Refused(f"{configrules.FILES[name]}的檔案指到放密碼的資料夾，沒有改")
        return path

    def _folder(self, text: str) -> None:
        """A folder the agent may be shown."""
        home = Path(os.path.realpath(self.home))
        path = Path(os.path.realpath(str(home) + text[1:] if text.startswith("~/") else text))
        if home.is_relative_to(path):
            raise Refused(f"不能開放整個家目錄或它上面的資料夾：{text}")
        for kept in (self.secrets, self.folder, self.state):
            kept = Path(os.path.realpath(kept))
            if path.is_relative_to(kept) or kept.is_relative_to(path):
                raise Refused(f"這個資料夾放著密碼、設定或工作台的紀錄，不能開放：{text}")
        inside = path.relative_to(home).parts if path.is_relative_to(home) else path.parts[1:]
        if NEVER & {p.lower() for p in path.parts} or any(p.startswith(".") for p in inside) or path.parts[1] in SYSTEM:
            raise Refused(f"密碼、設定或系統的資料夾不能開放：{text}")
        if not path.is_dir():
            raise Refused(f"沒有這個資料夾：{text}")

    def _apply(self, box: Path, job: dict) -> dict:
        changes = configrules.normalize(job.get("changes"))
        if why := configrules.wrong(changes):
            raise Refused(why)
        if configrules.more(changes) and job.get("yes") is not True:
            raise Refused("這項改動會讓 agent 看到或做到更多，要你按同意")
        for change in changes:
            for line in change["add"]:
                if self.leaks(line):
                    raise Refused("內容看起來有密碼或金鑰")
                if change["file"] == "repos.txt":
                    self._folder(line.split(maxsplit=1)[1])
                if change["file"] == "lookups.json":
                    self._argv(configrules.entry(line)[1]["argv"])
        kept = box / "record.json"
        if kept.is_file():  # cut off half way: from what was there before it all
            record = json.loads(kept.read_text(encoding="utf-8"))
        else:
            record = {c["file"]: {"before": _read(self._path(c["file"]))} for c in changes}
        for name, one in record.items():
            text = one["before"]
            for change in (c for c in changes if c["file"] == name):
                text = changed_text(text, change)
            one["after"] = text
        (box / "before").mkdir(parents=True, exist_ok=True)
        for name, one in record.items():
            if one["before"] is not None:
                (box / "before" / name).write_text(one["before"], encoding="utf-8")
        kept.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        try:
            for name, one in record.items():
                _write(self._path(name), one["after"])
            why = self.healthy(list(record))
        except Exception as exc:
            traceback.print_exc()
            why = type(exc).__name__
        if why:
            for name, one in record.items():
                _write(self._path(name), one["before"])
            raise Refused(f"改完後工作台不正常（{why}），已經自動還原")
        note = "設定裡的項目，背景程式和中心下次重新啟動或更新時才會用到。" if "settings.env" in record else ""
        return {"state": "done", "note": note} | self._for_center(record, "after")

    def _argv(self, argv: list[str]) -> None:
        kept = os.path.realpath(self.secrets)
        for word in argv:
            for text in {word, word.partition("=")[2]} - {""}:
                path = os.path.realpath(os.path.join(self.home, os.path.expanduser(text)))
                if path == kept or path.startswith(kept + os.sep) or kept.startswith(path.rstrip(os.sep) + os.sep):
                    raise Refused("固定查詢不能碰放密碼的資料夾")

    def _for_center(self, record: dict, side: str) -> dict:
        found = {}
        if "repo-map.md" in record:
            found["map"] = record["repo-map.md"][side] or ""
        if "lookups.json" in record and self.offers:
            found["lookups"] = self.offers()
        return found

    def _back(self, box: Path) -> dict:
        if not (box / "record.json").is_file():
            raise Refused("找不到這次改動的備份")
        record = json.loads((box / "record.json").read_text(encoding="utf-8"))
        for name, one in record.items():  # all of them, before any is put back
            if _read(self._path(name)) not in (one["before"], one["after"]):
                raise Refused(f"{configrules.FILES[name]}之後又改過了，自動退回會蓋掉它，所以什麼都沒動。原本的內容在這台電腦的 {box}")
        for name, one in record.items():
            _write(self._path(name), one["before"])
        return {"state": "undone"} | self._for_center(record, "before")


def serve(config: Config, post, pause: float = 3) -> None:
    while True:
        try:
            job = post("/worker/config/next")
            if not job:
                time.sleep(pause)
                continue
            result = config.do(job)
            while True:
                try:
                    post(f"/worker/config/result/{int(job['id'])}", result)
                    break
                except (OSError, ValueError):
                    time.sleep(10)
        except Exception as exc:  # must never end; the main loop says so when the center is away
            if not isinstance(exc, OSError):
                traceback.print_exc()
            time.sleep(10)
