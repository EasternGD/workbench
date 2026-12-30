"""Changes one of the user's repos, once the user said yes on a card.

The agent works on a copy, in a container that reaches nothing but the model. Only this program writes to the repo:
after looking over every file, with a copy of what was there kept, and never over work that is not committed.
Nothing is committed, pushed or deployed. This program does not run what the agent wrote; where a command that needs
no yes may run it later, the differences are shown first and written only on a second yes.
"""
import difflib
import fnmatch
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import traceback
import unicodedata
import uuid
from pathlib import Path

from runner import limit
from runner.change import GIT, IMAGE, NEW_NETWORK
from runner.claude import parse_output
from runner.hide import FOLDERS, Hidden, is_secret

TIME = 30 * 60
MAX_FILE = 5_000_000  # a larger one is not copied, so it cannot be changed
MAX_FILES = 5_000
MAX_TOTAL = 300_000_000
MAX_CHANGED = 50
MAX_DELETED = 10
MAX_DIFF = 200_000
ROUNDS = 2  # what could not be written back is made once more, another way
KEY = re.compile(r"\d+-[0-9a-f]+")
# run by themselves, or say what agents may do
AUTOMATIC = {".claude", ".githooks", ".husky", ".vscode", ".envrc", ".mcp.json", ".gitattributes", ".gitmodules",
             ".pre-commit-config.yaml", ".cursor", ".cursorrules", ".windsurfrules", ".codex", ".gemini", ".agents"}
TO_AGENTS = re.compile(r"(claude[^/]*|agents|gemini|copilot-instructions)\.md")

RULES = """使用者在工作台的卡片上同意了下面這項改動。目前資料夾是那個 repo 的複本（含還沒 commit 的修改；密碼檔、.git、套件資料夾沒有複製進來）。

- 只做「要做的事」寫的，照現有的寫法改
- 不要改使用者原本就在改的地方，除非要做的事非改不可：系統發現動到還沒 commit 的內容，整項不會寫回
- 改完跑相關的測試。這裡不能上網、不能安裝套件；跑不了就照實說原因，不要說成通過
- 不要為了讓測試通過而放寬或刪除既有測試
- 不要 commit

最後一則回覆只放一個 JSON，用白話和使用者的語言：{"summary": "改了什麼", "tests": "跑了哪些測試、結果如何；沒跑就說為什麼"}
一種做法走不通就自己換一種，不要停。密碼檔、git 設定、會自動執行或給 agent 指示的檔案（.claude、.githooks、CLAUDE.md 等）系統不會寫回。
要使用者決定才做得下去時改回 {"stuck": "原因", "ask": [{"question": "要決定的事", "options": ["建議的做法", "另一個做法"]}]}，
用說給完全不懂程式的人聽的話，每題最多 3 個選項。"""


DOCUMENTS = (".md", ".rst")
LOOKS = {"ls", "cat", "head", "tail", "grep", "wc", "stat", "file", "du", "df", "ps", "pwd", "echo", "uptime", "free",
         "whoami", "id", "journalctl"}  # none of these can be told to run another program


class Refused(Exception):
    """Nothing is written; this is what the user is told. kind: which choices go with it. ask: the agent's own."""

    def __init__(self, note: str, kind: str = "", ask: list | None = None):
        super().__init__(note)
        self.kind, self.ask = kind, ask or []


def _git(where: Path, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([*GIT, "-C", str(where), *args], capture_output=True, timeout=300, input=stdin)


def listed(root: Path) -> list[str]:
    """The files git tracks or does not ignore; without git, all of them."""
    if _git(root, "rev-parse", "--is-inside-work-tree").stdout.strip() != b"true":
        found = []
        for here, folders, names in os.walk(root):
            folders[:] = [n for n in folders if n.lower() not in FOLDERS and not Path(here, n).is_symlink()]
            found += [str(Path(here, n).relative_to(root)) for n in names]
        return found
    done = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if done.returncode:
        raise Refused("讀不到這個 repo 的 git 檔案清單", "env")
    found = []
    for name in dict.fromkeys(os.fsdecode(x).rstrip("/") for x in done.stdout.split(b"\0") if x):
        path = root / name
        if path.is_dir() and not path.is_symlink():  # a repo inside this one
            if (path / ".git").exists():
                found += [f"{name}/{x}" for x in listed(path)]
        else:
            found.append(name)
    return found


def _ignored(root: Path, names: list[str]) -> set[str]:
    if not names:
        return set()
    done = _git(root, "check-ignore", "-z", "--stdin", stdin=b"".join(os.fsencode(n) + b"\0" for n in names))
    if done.returncode in (0, 1):
        return {os.fsdecode(x) for x in done.stdout.split(b"\0") if x}
    if len(names) == 1:  # not a git repo, or git cannot say about this one
        return set()
    return set().union(*(_ignored(root, [n]) for n in names))


def _forbidden(name: str) -> bool:
    """Passwords, git, what runs by itself and what tells agents what to do."""
    return any(is_secret(p) or p in FOLDERS or p in AUTOMATIC or p == ".git" or TO_AGENTS.fullmatch(p)
               for p in (x.lower() for x in Path(name).parts))


def _through_link(root: Path, name: str) -> bool:
    path = root
    for part in Path(name).parts:
        path = path / part
        if path.is_symlink():
            return True
    return False


def _sum(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def _read(root: Path, name: str) -> bytes | None:
    """An ordinary file under root, reached through no link. None: there is nothing there."""
    path = root
    for part in Path(name).parts:
        path = path / part
        if path.is_symlink():
            raise Refused(f"{name} 是連結，或在連結的資料夾裡，不寫入")
    if not path.exists():
        return None
    if not path.is_file():
        raise Refused(f"{name} 不是一般檔案，不寫入")
    return path.read_bytes()


def _put(root: Path, name: str, data: bytes | None, mode: int) -> None:
    """The whole file or nothing of it."""
    path = root / name
    if data is None:
        path.unlink(missing_ok=True)
        for folder in path.parents:  # those that only held this
            if folder == root or not folder.is_dir() or any(folder.iterdir()):
                break
            folder.rmdir()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, made = tempfile.mkstemp(dir=path.parent, prefix=".workbench-")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.chmod(made, mode)
        os.replace(made, path)
    finally:
        Path(made).unlink(missing_ok=True)


def copy_out(root: Path, target: Path) -> dict[str, tuple[str, int]]:
    """The files the agent may see, each with what it held. Links, ignored files and large ones are left out."""
    found, total = {}, 0
    covered = Hidden._walk([root])[0]  # also what a link with such a name points to
    for relative in listed(root):
        path, parts = root / relative, Path(relative).parts
        if (any(p.lower() in FOLDERS for p in parts[:-1]) or is_secret(path.name) or path.name == ".git"
                or path in covered or _through_link(root, relative) or not path.is_file()):
            continue
        size = path.stat().st_size
        if size > MAX_FILE:
            continue
        total += size
        if len(found) >= MAX_FILES or total > MAX_TOTAL:
            raise Refused("這個 repo 太大，沒辦法複製一份來改")
        data = path.read_bytes()
        (target / relative).parent.mkdir(parents=True, exist_ok=True)
        (target / relative).write_bytes(data)
        (target / relative).chmod(0o755 if path.stat().st_mode & 0o100 else 0o644)
        found[relative] = (_sum(data), path.stat().st_mode & 0o777)
    return found


def changed_in(folder: Path, before: dict, root: Path, skipped: list[str]) -> dict[str, bytes | None]:
    """What the agent left different. None: it deleted the file. New files that root's git ignores were left by
    running things; new ones too large are named in skipped."""
    there = []
    for here, folders, names in os.walk(folder):
        for name in [*folders]:
            if name in ("__pycache__", ".pytest_cache", "node_modules", ".venv", "venv"):
                folders.remove(name)  # left by running the tests
            elif Path(here, name).is_symlink():
                there.append(str(Path(here, name).relative_to(folder)))
        there += [str(Path(here, n).relative_to(folder)) for n in names if not n.endswith(".pyc")]
    ignored = _ignored(root, [n for n in there if n not in before])
    now = {}
    for name in there:
        if name in ignored:
            continue
        path = folder / name
        if path.is_symlink() or not path.is_file():
            raise Refused(f"改動裡有連結或特殊檔案，不寫入：{name}")
        if path.stat().st_size > MAX_FILE:
            if name in before:
                raise Refused(f"改完的 {name} 太大，不寫入")
            skipped.append(name)
            continue
        now[name] = path.read_bytes()
    found = {name: data for name, data in now.items() if before.get(name, (None,))[0] != _sum(data)}
    return found | {name: None for name in before if name not in now}


def _lines(data: bytes) -> list[bytes]:
    return data.replace(b"\r\n", b"\n").split(b"\n")


def touches(committed: bytes | None, before: bytes | None, after: bytes | None) -> bool:
    """Would writing `after` over `before` change something that is not in the last commit?"""
    if committed == before:
        return False
    if committed is None or before is None or after is None or b"\0" in committed + before + after:
        return True
    old, mine, new = _lines(committed), _lines(before), _lines(after)
    kept = [(j1, j2) for tag, _, _, j1, j2 in difflib.SequenceMatcher(None, old, mine, autojunk=False).get_opcodes()
            if tag != "equal"]  # in `before`; empty where the user took lines out
    for tag, i1, i2, _, _ in difflib.SequenceMatcher(None, mine, new, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        for j1, j2 in kept:
            if j1 == j2:
                if i1 < j1 < i2 or i1 == i2 == j1:
                    return True
            elif i1 < j2 and j1 < i2 if i1 < i2 else j1 < i1 < j2:
                return True
    return False


def _inert(words: list[str]) -> bool:
    """A command that runs nothing it finds in a repo: it only looks, or goes to one named machine."""
    program = words[0].removeprefix("/usr").removeprefix("/bin/")
    if program in LOOKS:
        return True
    if program == "git":
        return len(words) > 1 and words[1] in ("status", "log", "diff", "show", "blame")
    if program == "ssh":  # "ssh *" could be given an option that runs something here
        return not any("*" in w for w in words) or len(words) > 1 and not words[1].startswith("-") and "*" not in words[1]
    return False


def _names(root: Path, name: str, word: str) -> bool:
    """Whether the word, or what it sets an option to, is this file or a folder that it is in."""
    for text in {word, word.partition("=")[2]} - {""}:
        if set(text) <= {"*"}:
            continue
        path = Path(os.path.realpath(os.path.join(root, os.path.expanduser(text))))
        if path != root and path.is_relative_to(root):
            pattern = str(path.relative_to(root))
            if fnmatch.fnmatchcase(name, pattern) or Path(name).is_relative_to(pattern):
                return True
    return False


def _runs_unasked(root: Path, name: str, command: list[str]) -> bool:
    """Whether a command that needs no yes may come to run this file.

    What a program loads cannot be told from its words (pytest reads conftest.py, a script imports its neighbours),
    so with any that may run something, only documents it does not name can be changed. With a * the agent
    chooses words itself and could hand it a document to run: then nothing can.
    """
    words = [w.strip("\"'").removesuffix(":*") for w in command]
    if _inert(words):
        return False
    program = words[0]
    if "/" in program and not program.startswith(("/", "~")) and not glob.glob(program, root_dir=root):
        return _names(root, name, program)  # not in this repo: it only must not be put there
    if any("*" in w for w in command):
        return True
    return Path(name).suffix.lower() not in DOCUMENTS or any(_names(root, name, w) for w in words)


class Editor:
    def __init__(self, state: Path, repos, barred: list[Path], allowed, scrub, label: str):
        """repos(): name -> folder. barred: folders never changed this way. allowed(): each command, as words, that
        runs without asking. scrub: takes passwords out of what goes to the page."""
        self.state, self.repos, self.barred, self.allowed, self.scrub, self.label = state, repos, barred, allowed, scrub, label

    def ready(self) -> None:
        """Replaced in tests."""
        if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode:
            raise Refused("這台電腦還沒準備好改程式用的環境，請先執行 deploy/local.sh", "env")

    def agent(self, folder: Path, prompt: str, name: str) -> str:
        """Replaced in tests."""
        self.ready()
        container, network = f"workbench-edit-{name}", f"workbench-edit-{name}"
        home = folder.parent / "session"
        home.mkdir(exist_ok=True)
        subprocess.run(["docker", "rm", "-f", container], capture_output=True)
        subprocess.run([*NEW_NETWORK, network], capture_output=True)
        subprocess.run(["docker", "network", "connect", "--alias", "authproxy", network, "workbench-authproxy"], capture_output=True)
        argv = [
            "docker", "run", "--rm", "-i", "--name", container, "--label", self.label, "--network", network,
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--memory", "3g", "--cpu-shares", "256",
            "--pids-limit", "1024", "--user", f"{os.getuid()}:{os.getgid()}", "-e", f"TZ={os.environ.get('TZ') or 'UTC'}",
            "-e", "CLAUDE_CODE_OAUTH_TOKEN=dummy", "-e", "ANTHROPIC_BASE_URL=http://authproxy:8701",
            *limit.options(folder.parent), "-v", f"{folder}:/work/src", "-v", f"{home}:/home/wb/.claude",
            "-w", "/work/src", IMAGE, "timeout", str(TIME + 30), "claude", "-p", "--output-format", "json",
            "--tools", "Read,Grep,Glob,Edit,Write,Bash", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--permission-mode", "bypassPermissions", "--session-id", str(uuid.uuid4())]
        try:
            done = subprocess.run(argv, input=prompt.encode(), capture_output=True, timeout=TIME)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "rm", "-f", container], capture_output=True)
            raise Refused(f"改了 {TIME // 60} 分鐘還沒做完，先停下來") from None
        finally:
            subprocess.run(["docker", "network", "disconnect", "-f", network, "workbench-authproxy"], capture_output=True)
            subprocess.run(["docker", "network", "rm", network], capture_output=True)
        result = parse_output(done.stdout.decode(errors="replace"), done.stderr.decode(errors="replace"), done.returncode)
        if result["rate_limited"]:
            raise Later
        if not result["ok"]:
            raise Refused(f"改程式的 agent 出錯：{result['error'][-300:]}")
        return result["text"]

    def do(self, job: dict) -> dict:
        if not KEY.fullmatch(str(job.get("key"))):
            return {"state": "failed", "note": "工作的編號不對"}
        box = self.state / job["key"]
        run = {"undo": self._undo, "write": lambda box: self._confirmed(job, box), "drop": self._drop}.get(job["do"])
        try:
            return run(box) if run else self._edit(job, box)
        except Later:
            return {"state": "later"}
        except Refused as exc:
            if job["do"] == "undo":
                return {"state": "kept", "note": str(exc)}
            return {"state": "failed", "note": str(exc), "kind": exc.kind, "ask": exc.ask}
        except Exception as exc:
            traceback.print_exc()
            return {"state": "kept" if job["do"] == "undo" else "failed", "note": f"出錯了：{type(exc).__name__}"}

    def check(self, job: dict) -> dict:
        """Before the user says yes: what would stop it, and what they should know."""
        notes, big = [], bool(job.get("big"))
        try:
            root = self._root(job["repo"])
            self.ready()
            in_git = _git(root, "rev-parse", "--is-inside-work-tree").stdout.strip() == b"true"
            if big and not self._top(root):
                big = False
                notes.append("這個資料夾開不了另一份 worktree，改成直接改資料夾（會先備份）")
            names = set(listed(root))
            if sum(size for n in names if (root / n).is_file() and (size := (root / n).stat().st_size) <= MAX_FILE) > MAX_TOTAL:
                raise Refused("這個 repo 太大，沒辦法複製一份來改")
            hooks = _git(root, "config", "--local", "core.hooksPath").stdout.decode().strip()
            wanted = [os.path.normpath(x.removeprefix(f"/repos/{job['repo']}/")) for x in job.get("files") or []]
            wanted = [x for x in wanted if not x.startswith(("/", ".."))]
            for name in wanted:
                if _forbidden(name) or hooks and _names(root, name, hooks):
                    raise Refused(f"不能寫這個檔案（密碼、git、會自動執行或給 agent 指示的）：{name}", "file")
                path = root / name
                if not path.exists():
                    continue
                if _through_link(root, name) or not path.is_file() or name not in names or path.stat().st_size > MAX_FILE:
                    raise Refused(f"{name} 不會複製給 agent（被 .gitignore 忽略、是連結或太大），沒辦法改", "file")
                if in_git and not big:
                    state = _git(root, "status", "--porcelain", "--", name).stdout.decode(errors="replace")[:2]
                    if state in ("??", "A "):
                        raise Refused(f"{name} 整個還沒 commit，改它不會寫回", "uncommitted")
                    if state:
                        notes.append(f"{name} 有還沒 commit 的修改：沒碰到那幾行才寫得回去")
            if any(_runs_unasked(root, name, command) for command in self.allowed()
                   for name in wanted or ["workbench-probe.py"]):
                notes.append("這個 repo 有不用問就能跑的指令：改好後先給你看程式差異，按確認才寫入")
        except Refused as exc:
            return {"blocked": str(exc), "kind": exc.kind}
        except Exception as exc:
            traceback.print_exc()
            return {"blocked": f"檢查時出錯了：{type(exc).__name__}", "kind": "env"}
        return {"blocked": "", "notes": notes, "big": big}

    def _root(self, name: str) -> Path:
        root = self.repos().get(name)
        if not root:
            raise Refused(f"清單上沒有叫 {name} 的 repo，或它不能給 agent 看", "env")
        root = root.resolve()
        for folder in (x.resolve() for x in self.barred):
            if root.is_relative_to(folder) or folder.is_relative_to(root):
                raise Refused("這個資料夾是工作台自己的程式或設定，不能這樣改（改工作台請用 /do）")
        return root

    def _top(self, root: Path) -> bool:
        top = _git(root, "rev-parse", "--show-toplevel")
        return not top.returncode and Path(top.stdout.decode().strip()).resolve() == root

    def _cut_off(self, box: Path) -> dict:
        self._restore(box, json.loads((box / "record.json").read_text()), partly=True)
        return self._say(box, {"state": "failed", "note": "寫到一半中斷了，已經把檔案放回原樣"})

    def _edit(self, job: dict, box: Path) -> dict:
        if (box / "result.json").is_file():  # done already: given again because the answer got lost
            return json.loads((box / "result.json").read_text())
        if (box / "record.json").is_file():  # cut off while writing
            return self._cut_off(box)
        root = self._root(job["repo"])
        leftover = self.state.parent / "worktrees" / f"{job['repo']}-{job['key']}"
        if job.get("big") and leftover.exists():  # cut off before anything was written back
            _git(root, "worktree", "remove", "--force", str(leftover))
        shutil.rmtree(box, ignore_errors=True)
        box.mkdir(parents=True)
        target, tree = root, None
        try:
            if job.get("big"):
                if not self._top(root):
                    raise Refused("這個資料夾不是一個 git repo，沒辦法開 worktree")
                tree = target = leftover
                if _git(root, "worktree", "add", "-q", "--detach", str(tree), "HEAD").returncode:
                    raise Refused("開不了 worktree")
            why = ""
            for attempt in range(1, ROUNDS + 1):
                shutil.rmtree(box / "src", ignore_errors=True)
                (box / "src").mkdir()
                before = copy_out(target, box / "src")
                again = why and f"\n\n## 上一次做的沒有寫回\n{why}\n換一個做法避開它；避不開就回 stuck。"
                said = _answer(self.agent(box / "src", f"{RULES}\n\n## 要做的事\n{job['task']}{again}", job["key"]))
                if said.get("stuck"):
                    raise Refused(f"沒有改：{str(said['stuck'])[:600]}",
                                  ask=said.get("ask") if isinstance(said.get("ask"), list) else None)
                try:
                    skipped: list[str] = []
                    changed = changed_in(box / "src", before, target, skipped)
                    if not changed:
                        raise Refused("agent 沒有改到任何檔案")
                    record = self._check(root, target, before, changed)
                    risky = record.pop("risky")
                    diff = self._diff(target, changed, whole=bool(risky))
                    break
                except Refused as exc:
                    if attempt == ROUNDS:
                        raise
                    why = str(exc)
            record.update(root=str(target), repo=str(root), tree=bool(tree),
                          head=_git(target, "rev-parse", "HEAD").stdout.decode().strip())
            how = {name: "新增" if f["before"] is None else "刪除" if f["after"] is None else "改"
                   for name, f in record["files"].items()}
            result = {"state": "done", "summary": str(said.get("summary") or "")[:2000],
                      "tests": str(said.get("tests") or "")[:2000],
                      "files": [{"path": name, "how": how[name]} for name in sorted(how)], "diff": diff,
                      "where": str(tree or ""), "skipped": sorted(skipped)[:20]}
            if risky:  # kept here, and written only if the user says so on the card
                for name, data in changed.items():
                    if data is not None:
                        (box / "after" / name).parent.mkdir(parents=True, exist_ok=True)
                        (box / "after" / name).write_bytes(data)
                (box / "pending.json").write_text(json.dumps({**record, "result": result}, ensure_ascii=False))
                return self._say(box, {**result, "state": "review", "risky": risky})
            self._write(box, target, record, changed)
        except BaseException:
            if tree:
                _git(root, "worktree", "remove", "--force", str(tree))
            raise
        finally:
            shutil.rmtree(box / "src", ignore_errors=True)
            shutil.rmtree(box / "session", ignore_errors=True)
        return self._say(box, result)

    def _confirmed(self, job: dict, box: Path) -> dict:
        """The user saw the differences and said yes: exactly those, if nothing else changed."""
        if (box / "result.json").is_file():
            done = json.loads((box / "result.json").read_text())
            if done["state"] != "review":
                return done
        if (box / "record.json").is_file():
            return self._cut_off(box)
        if not (box / "pending.json").is_file():
            raise Refused("找不到等著寫入的改動")
        pending = json.loads((box / "pending.json").read_text())
        root = self._root(job["repo"])
        target = Path(pending["root"]) if pending["tree"] else root
        try:
            changed = {name: None if f["after"] is None else (box / "after" / name).read_bytes()
                       for name, f in pending["files"].items()}
            if any(_sum(data) != pending["files"][name]["after"] for name, data in changed.items()):
                raise Refused("等著寫入的內容和給你看的不一樣了，沒有寫入")
            before = {name: (f["before"], f["mode"]) for name, f in pending["files"].items()}
            self._check(root, target, before, changed)
            self._write(box, target, {k: v for k, v in pending.items() if k != "result"}, changed)
        except BaseException:
            if pending["tree"]:
                _git(root, "worktree", "remove", "--force", str(target))
            raise
        finally:
            (box / "pending.json").unlink()
            shutil.rmtree(box / "after", ignore_errors=True)
        return self._say(box, pending["result"])

    def _drop(self, box: Path) -> dict:
        """Turned down: nothing was written."""
        if (box / "pending.json").is_file():
            pending = json.loads((box / "pending.json").read_text())
            if pending["tree"]:
                _git(Path(pending["repo"]), "worktree", "remove", "--force", pending["root"])
        shutil.rmtree(box, ignore_errors=True)
        return {"state": "dropped"}

    def _say(self, box: Path, result: dict) -> dict:
        (box / "result.json").write_text(json.dumps(result, ensure_ascii=False))
        return result

    def _check(self, root: Path, target: Path, before: dict, changed: dict) -> dict:
        """Every file, before any is written. risky: those a command that needs no yes may come to run."""
        if len(changed) > MAX_CHANGED or sum(data is None for data in changed.values()) > MAX_DELETED:
            raise Refused(f"改動太大（一次最多 {MAX_CHANGED} 個檔案、刪 {MAX_DELETED} 個），請分開做")
        commands = self.allowed()
        hooks = _git(root, "config", "--local", "core.hooksPath").stdout.decode().strip()
        files, risky = {}, []
        for name, data in changed.items():
            if not name.isprintable():
                raise Refused("有檔名帶看不見的字元，不寫入", "file")
            if _forbidden(name):
                raise Refused(f"不能寫這個檔案（密碼、git、會自動執行或給 agent 指示的）：{name}", "file")
            if hooks and (_names(root, name, hooks) or _names(target, name, hooks)):
                raise Refused(f"不能寫這個檔案（git 會自動執行）：{name}", "file")
            if any(_runs_unasked(where, name, command) for command in commands for where in (root, target)):
                risky.append(name)
            now = _read(target, name)
            if _sum(now) != before.get(name, (None,))[0]:
                if name not in before:
                    raise Refused(f"{name} 原本就有，但沒有複製給 agent，不能蓋掉", "file")
                raise Refused(f"改的期間 {name} 被別的地方改過了，什麼都沒有寫入")
            if target == root:
                committed = _git(root, "cat-file", "blob", f"HEAD:./{name}")
                in_git = _git(root, "rev-parse", "--git-dir").returncode == 0
                if in_git and touches(None if committed.returncode else committed.stdout, now, data):
                    raise Refused(f"會動到 {name} 裡還沒 commit 的內容，什麼都沒有寫入", "uncommitted")
            files[name] = {"before": _sum(now), "after": _sum(data), "mode": before.get(name, (None, 0o644))[1]}
        return {"files": files, "risky": sorted(risky)}

    def _diff(self, target: Path, changed: dict, whole: bool) -> str:
        """whole: the user decides by it, so all of it has to be there to be seen."""
        said = []
        for name, data in sorted(changed.items()):
            was = _read(target, name)
            old, new = was or b"", data or b""
            try:
                if b"\0" in old + new:
                    raise UnicodeError
                texts = [x.decode() if whole else x.decode(errors="replace") for x in (old, new)]
            except UnicodeError:
                if whole:
                    raise Refused(f"{name} 不是文字檔，沒辦法把改了什麼給你看，所以不寫入", "file") from None
                said.append(f"{name}：不是文字檔，有改動\n")
                continue
            if (b"\r\n" in old) == (b"\r\n" in new):
                texts = [x.replace("\r\n", "\n") for x in texts]
            # only \n ends a line: nothing else may look like it does
            lines = [re.findall(r"[^\n]*\n|[^\n]+$", x) for x in texts]
            found = list(difflib.unified_diff(*lines, f"a/{name}", f"b/{name}"))
            if not found and (was is None or data is None):
                found = [f"{name}：{'新增' if was is None else '刪除'}空檔案\n"]
            said += found
        text = "".join(_visible(line.removesuffix("\n")) + "\n" for line in said)
        shown = self.scrub(text.encode()).decode(errors="replace")
        if whole:
            marked = lambda x: [line for line in x.split("\n") if line.startswith(("+", "-"))]  # noqa: E731
            if marked(shown) != marked(text):
                raise Refused("改到的那幾行有像密碼的內容，沒辦法完整給你看，所以不寫入")
            if len(shown) > MAX_DIFF:
                raise Refused("改動太長，沒辦法完整給你看，請分開做")
        return shown if len(shown) <= MAX_DIFF else shown[:MAX_DIFF] + "\n（太長，後面省略）\n"

    def _write(self, box: Path, target: Path, record: dict, changed: dict) -> None:
        for name, file in record["files"].items():
            if file["before"] is not None:
                kept = box / "before" / name
                kept.parent.mkdir(parents=True, exist_ok=True)
                kept.write_bytes(_read(target, name))
        (box / "record.json").write_text(json.dumps(record))
        try:
            for name, data in changed.items():
                _put(target, name, data, record["files"][name]["mode"])
        except OSError:
            self._restore(box, record, partly=True)
            (box / "record.json").unlink()
            raise

    def _restore(self, box: Path, record: dict, partly: bool = False) -> None:
        """Nothing is put back over later work. partly: some may not have been written."""
        target, wanted = Path(record["root"]), {}
        for name, file in record["files"].items():
            now = _sum(_read(target, name))
            if now == file["before"]:
                continue
            if now != file["after"]:
                if partly:
                    continue  # someone else's by now
                raise Refused(f"{name} 之後又改過了，自動退回會蓋掉它，所以什麼都沒動。原本的內容在這台電腦的 {box / 'before'}")
            wanted[name] = None if file["before"] is None else (box / "before" / name).read_bytes()
        for name, data in wanted.items():
            _put(target, name, data, record["files"][name]["mode"])

    def _undo(self, box: Path) -> dict:
        if not (box / "record.json").is_file():
            raise Refused("找不到這次改動的備份")
        record = json.loads((box / "record.json").read_text())
        if not record["tree"]:
            self._restore(box, record)
            return {"state": "undone"}
        tree = Path(record["root"])
        if tree.exists():
            listed = _git(tree, "status", "--porcelain", "-z", "--untracked-files=all", "--ignored", "--no-renames").stdout
            others = {x[3:] for x in listed.decode(errors="replace").split("\0") if x} - record["files"].keys()
            others = {x for x in others if not {"__pycache__", ".pytest_cache"} & set(Path(x).parts)}
            moved = _git(tree, "rev-parse", "HEAD").stdout.decode().strip() != record["head"]
            if moved or others or any(_sum(_read(tree, name)) != f["after"] for name, f in record["files"].items()):
                raise Refused(f"這份 worktree 之後又改過了，沒有刪掉：{tree}")
            if _git(Path(record["repo"]), "worktree", "remove", "--force", str(tree)).returncode:
                raise Refused("worktree 刪不掉")
        return {"state": "undone"}


def _visible(line: str) -> str:
    """Characters that hide or reorder what is around them, written out."""
    return "".join(c if c == "\t" or unicodedata.category(c) not in ("Cc", "Cf", "Zl", "Zp") else f"\\u{ord(c):04x}"
                   for c in line)


class Later(Exception):
    """The usage limit is reached."""


def _answer(text: str) -> dict:
    """The JSON at the end of what the agent said."""
    for start in (m.start() for m in re.finditer(r"\{", text)):
        try:
            found = json.JSONDecoder().raw_decode(text[start:])[0]
        except ValueError:
            continue
        if isinstance(found, dict) and ({"summary", "stuck"} & found.keys()):
            return found
    return {"summary": text.strip()[-1000:]}


def serve(editor: Editor, post, pause: float = 5) -> None:
    """One at a time, so no repo ever has two at once."""
    while True:
        try:
            job = post("/worker/edit/next")
            if not job:
                time.sleep(pause)
                continue
            result = editor.do(job)
            while True:
                try:
                    post(f"/worker/edit/result/{int(job['id'])}", result)
                    break
                except (OSError, ValueError):
                    time.sleep(10)
        except Exception as exc:  # must never end; the main loop says so when the center is away
            if not isinstance(exc, OSError):
                traceback.print_exc()
            time.sleep(10)


def serve_checks(editor: Editor, post, pause: float = 3) -> None:
    """Apart from the changes themselves, so that a long one does not keep the next card waiting."""
    while True:
        try:
            job = post("/worker/edit/check/next")
            if not job:
                time.sleep(pause)
                continue
            post(f"/worker/edit/check/result/{int(job['id'])}", editor.check(job))
        except Exception as exc:  # must never end
            if not isinstance(exc, OSError):
                traceback.print_exc()
            time.sleep(10)
