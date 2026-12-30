"""What may be changed in the user's own settings (~/.config/workbench), and which of it needs a yes. The center and the
user's computer both ask here; what the computer finds is what counts. Only the standard library.

A change is {"file": one of FILES, "add": [lines], "remove": [what names a line]}:
  repos.txt           add "name folder" (same name: replaced); remove: the name
  personal-words.txt  add and remove: the word
  lookups.json        add '"name": {entry}' (same name: replaced); remove: the name
  repo-map.md         add and remove: the whole line
  settings.env        add "KEY=value" (same key: replaced); remove: the key
"""
import json
import re

FILES = {"repos.txt": "可讀的 repo 清單", "personal-words.txt": "個人用語", "lookups.json": "固定查詢",
         "repo-map.md": "repo 說明", "settings.env": "設定"}
NAME = re.compile(r"\w[\w.-]{0,60}")
MOST = 30  # lines in one go
LONGEST = 500
# no character that a shell, which reads settings.env, would take as anything but itself
HOST = r"[A-Za-z0-9_][A-Za-z0-9_.@-]*"
ADDRESS = r"[0-9A-Fa-f.:]+"
SETTINGS = {
    "WORKBENCH_URL": r"https?://[A-Za-z0-9.\[\]:-]+/?", "TZ": r"[A-Za-z][A-Za-z0-9_+/-]*", "IMAGE_DAYS": r"\d{1,4}",
    "CHANGES_AT_ONCE": r"[123]", "SERVER_SSH": rf"(?:{HOST})?", "SERVER_DIR": r"/[A-Za-z0-9_./-]+",
    "SERVER_DOCKER": r"(?:sudo (?:-n )?)?(?:docker|podman)", "BIND_IP": ADDRESS, "ALSO_BIND_IP": rf"(?:{ADDRESS})?",
    "APP_UID": r"\d{1,6}", "APP_GID": r"\d{1,6}", "DB_NAME": r"[A-Za-z0-9_]*", "DB_ADDR": r"[A-Za-z0-9.\[\]:-]+",
    "DB_CONTAINER": rf"(?:{HOST})?", "DB_SCHEMAS": r"(?:[a-z_][a-z0-9_]*(?: [a-z_][a-z0-9_]*)*)?",
}
HARMLESS = {"TZ", "IMAGE_DAYS", "CHANGES_AT_ONCE"}  # these neither show the agent more nor send anything elsewhere
PASSWORD = re.compile(
    r"""(?:password|passwd|pwd|secret|token|api[_ -]?key|密碼)[\w-]*["']?\]?\s*(?:[:=]|：)\s*\S"""
    r"""|authorization["']?\s*[:=]\s*["']?(?:bearer|basic|token)\s+\S|://[^\s/:@"']*:[^\s/"']+@"""
    r"""|PRIVATE KEY-----|\b(?:sk-|ghp_|xox[bp]-|AKIA)[A-Za-z0-9_-]{12,}""", re.I)


def normalize(value) -> list[dict]:
    """As the agent wrote it, never cut short: what does not fit is refused by wrong()."""
    found = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("file"), str):
            continue
        listed = lambda key: [x.strip() for x in item.get(key) or [] if isinstance(x, str) and x.strip()]  # noqa: E731
        if isinstance(item.get("add") or [], list) and isinstance(item.get("remove") or [], list):
            change = {"file": item["file"].strip(), "add": listed("add"), "remove": listed("remove")}
            if change["add"] or change["remove"]:
                found.append(change)
    return found


def setting(line: str) -> tuple[str, str]:
    """KEY and value of one line of settings.env."""
    key, _, value = line.strip().removeprefix("export ").partition("=")
    value = value.strip()
    if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return key.strip(), value


def entry(line: str) -> tuple[str, dict]:
    """Name and entry of one line for lookups.json. Raises ValueError."""
    found = json.loads("{" + line.rstrip(", ") + "}")
    if len(found) != 1:
        raise ValueError("one at a time")
    [(name, value)] = found.items()
    words = lambda x: isinstance(x, list) and x and all(isinstance(w, str) and w for w in x)  # noqa: E731
    if not (NAME.fullmatch(name) and isinstance(value, dict) and set(value) <= {"about", "argv", "search", "types"}
            and isinstance(value.get("about"), str) and words(value.get("argv"))
            and isinstance(value.get("search", ""), str) and ("types" not in value or words(value["types"]))):
        raise ValueError("not an entry")
    return name, value


def _wrong_line(file: str, line: str) -> str:
    if file == "repos.txt":
        parts = line.split(maxsplit=1)
        if len(parts) != 2 or not NAME.fullmatch(parts[0]) or not parts[1].startswith(("/", "~/")):
            return "repo 清單一行要是「名稱 資料夾的完整路徑」"
    elif file == "settings.env":
        key, value = setting(line)
        if key not in SETTINGS:
            return f"{key} 不在可以改的設定裡（密碼和金鑰不能改）"
        if not re.fullmatch(SETTINGS[key], value):
            return f"{key} 的值看不懂，或含有不允許的字元"
    elif file == "lookups.json":
        try:
            name, value = entry(line)
        except ValueError:
            return "固定查詢一行要是「\"名稱\": {\"about\": …, \"argv\": […]}」"
        folder = value.get("search")
        if folder is not None:
            parts = [p for p in folder.split("/") if p not in ("", ".", "~")]
            if not parts or any(p.startswith(".") or p in ("secrets", "..") for p in parts):
                return "搜尋的資料夾不能是整個家目錄、根目錄，或放密碼和設定的資料夾"
        if any(".config/secrets" in word or ".ssh/" in word for word in value["argv"]):
            return "固定查詢不能碰放密碼的資料夾"
    return ""


def wrong(changes: list[dict]) -> str:
    """Why this cannot be written; empty: it can, as far as can be told away from the user's computer."""
    if not changes:
        return "沒有要改的內容"
    if sum(len(c["add"]) + len(c["remove"]) for c in changes) > MOST:
        return f"一次最多改 {MOST} 行"
    for change in changes:
        if change["file"] not in FILES:
            return f"{change['file'][:60]} 不是可以改的個人設定"
        for line in [*change["add"], *change["remove"]]:
            if len(line) > LONGEST or not line.isprintable():
                return "有一行太長，或含有看不見的字元"
        for line in change["add"]:
            if PASSWORD.search(line):
                return "內容看起來有密碼或金鑰"
            if why := _wrong_line(change["file"], line):
                return why
    return ""


def more(changes: list[dict]) -> bool:
    """Whether it lets the agent see or do more: then the user says yes first, in 高級模式 too."""
    for change in changes:
        if change["file"] in ("repos.txt", "lookups.json") and change["add"]:
            return True
        if change["file"] == "settings.env":
            keys = [setting(x)[0] for x in change["add"]] + [setting(x)[0] for x in change["remove"]]
            if set(keys) - HARMLESS:
                return True
    return False


def lines(changes: list[dict]) -> list[tuple[str, str, str]]:
    """For the card: which settings, added or taken out, and the line."""
    return [(FILES.get(c["file"], c["file"]), how, line)
            for c in changes for key, how in (("remove", "拿掉"), ("add", "加上")) for line in c[key]]
