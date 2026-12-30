#!/usr/bin/env python3
"""Stops a commit that carries personal details into the framework. Standard library only.

    tools/check_personal.py            everything that would be in the next commit
    tools/check_personal.py --message FILE    a commit message

The words to look for are read from this computer (settings.env, repos.txt, lookups.json, ssh hosts, user and host name),
so the list itself is never in the repo. More words: ~/.config/workbench/personal-words.txt, one per line.
Turned on with: git config core.hooksPath .githooks
"""
import getpass
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

HOME = Path.home()
CONFIG = Path(os.environ.get("CFG") or HOME / ".config" / "workbench")
ADDRESS = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.]*\d)")
# made for examples, or the same on every computer
OPEN = [ipaddress.ip_network(n) for n in (
    "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "127.0.0.0/8", "0.0.0.0/32", "255.255.255.255/32")]
SETTINGS = ("WORKBENCH_URL", "SERVER_SSH", "SERVER_DIR", "BIND_IP", "ALSO_BIND_IP", "DB_NAME", "DB_SCHEMAS", "DB_ADDR", "DB_CONTAINER")
# too ordinary to be anyone's, or this project's own
ORDINARY = {"localhost", "workbench", "public", "postgres", "root", "user", "me", "docker", "git", "github.com", "gitlab.com"}


def _lines(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def _open(text: str) -> bool:
    """An address that is the same on every computer, or made for examples."""
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return any(address in network for network in OPEN if network.version == address.version)


def _settings() -> dict[str, str]:
    pairs = (line.removeprefix("export ").partition("=") for line in _lines(CONFIG / "settings.env"))
    return {name.strip(): value.strip().strip("\"'") for name, _, value in pairs}


def _sources() -> set[str]:
    """What the framework itself connects to, as of the version this check comes with: products anyone may have a repo of."""
    return {p.parent.name.lower() for p in (Path(__file__).resolve().parent.parent / "app" / "sources").glob("*/source.json")}


def words(this_repo: str) -> dict[str, str]:
    """Each personal word, and what it is."""
    found: dict[str, str] = {}
    products = _sources()

    def add(kind: str, *names: str) -> None:
        for name in names:
            if kind == "repo 名稱" and name.lower() in products:
                continue
            if len(name) > 1 and not name.isdigit() and not _open(name) and name.lower() not in ORDINARY | {this_repo.lower()}:
                found.setdefault(name.lower(), kind)

    for line in _lines(CONFIG / "personal-words.txt"):
        add("個人用語", line)
    settings = _settings()
    for key in SETTINGS:
        value = re.sub(r"^\w+://", "", settings.get(key, ""))
        if key == "SERVER_DIR":
            add("中心的資料夾", value)
        else:
            add("個人設定", *(re.sub(r":\d+$", "", part.split("/")[0]) for part in value.split()))
    parents = set()
    for line in _lines(CONFIG / "repos.txt"):
        name, _, folder = line.partition(" ")
        root = Path(os.path.expanduser(folder.strip()))
        add("repo 名稱", name, root.name)
        parents.add(root.parent)
    for parent in parents - {HOME}:  # the repos beside them, unless the name is an everyday word
        if parent.is_dir():
            add("repo 名稱", *(p.name for p in parent.iterdir()
                                if p.is_dir() and p.name[0] != "." and re.search(r"[\w][-_]\w|\d", p.name)))
    for line in _lines(HOME / ".ssh" / "config"):
        key, _, value = line.replace("=", " ", 1).partition(" ")
        if key.lower() in ("host", "hostname"):
            add("主機名", *(v for v in value.split() if not re.search(r"[*?!%]", v)))
    try:
        add("主機查詢的名稱", *json.loads((CONFIG / "lookups.json").read_text(encoding="utf-8")))
    except FileNotFoundError:
        pass
    add("主機名", socket.gethostname())
    add("使用者名稱", getpass.getuser())
    return found


def _pattern(names) -> re.Pattern | None:
    # whole words, and "log" is not in "log-file"; Chinese text right beside a word does not hide it
    parts = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(rf"(?<![A-Za-z0-9_-])(?:{parts})(?![A-Za-z0-9_-])", re.I) if parts else None


def look(text: str, personal: dict[str, str], pattern: re.Pattern | None) -> list[tuple[int, str, str]]:
    """Line, what it is, and the word."""
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        if pattern:
            found += [(number, personal[m.group().lower()], m.group()) for m in pattern.finditer(line)]
        for match in ADDRESS.finditer(line):
            try:
                ipaddress.ip_address(match.group())
            except ValueError:
                continue
            if not _open(match.group()):
                found.append((number, "IP", match.group()))
    return found


def staged() -> dict[str, str]:
    """Every text file as the next commit would hold it."""
    listed = subprocess.run(["git", "ls-files", "-s", "-z"], check=True, capture_output=True).stdout.decode()
    entries = [e.split("\t", 1) for e in listed.split("\0") if e and not e.startswith("160000")]
    blobs = [meta.split()[1] for meta, _ in entries]
    out = subprocess.run(["git", "cat-file", "--batch"], input="\n".join(blobs).encode(), check=True,
                         capture_output=True).stdout
    files, at = {}, 0
    for _, name in entries:
        end = out.index(b"\n", at)
        size = int(out[at:end].split()[2])
        data = out[end + 1:end + 1 + size]
        at = end + size + 2
        files[name] = "" if b"\0" in data else data.decode(errors="replace")
    return files


def main(argv: list[str]) -> int:
    root = subprocess.run(["git", "rev-parse", "--show-toplevel"], check=True, capture_output=True, text=True).stdout
    personal = words(Path(root.strip()).name)
    pattern = _pattern(personal)
    if argv[:1] == ["--message"]:
        texts = {"提交訊息": "\n".join(x for x in Path(argv[1]).read_text(encoding="utf-8").split("\n")
                                     if not x.startswith("#"))}
    else:
        os.chdir(root.strip())
        texts = staged()
    problems = [f"  {name}：檔名（{kind}「{word}」）" for name in texts for _, kind, word in look(name, personal, pattern)]
    problems += [f"  {name}:{line}：{kind}「{word}」" for name, text in texts.items() if name != "uv.lock"
                 for line, kind, word in look(text, personal, pattern)]
    if problems:
        print("沒有提交：框架裡不能有個人資訊。請改成通用的例子，或移到 ~/.config/workbench/\n"
              + "\n".join(problems), file=sys.stderr)
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
