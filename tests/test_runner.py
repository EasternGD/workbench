import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
from pathlib import Path

import pytest

from runner import worker
from runner.claude import build_argv, parse_output
from runner.hide import Hidden, is_secret
from runner.worker import docker_argv, load_repos

GITLEAKS = os.environ.get("GITLEAKS_BIN") or shutil.which("gitleaks") or str(
    Path(__file__).parent.parent / ".tools" / "gitleaks")
needs_gitleaks = pytest.mark.skipif(not Path(GITLEAKS).exists(), reason="gitleaks not available")
# split so that this file is not itself reported as a leak
FAKE_KEY = "AKIA" + "Z7QK3M5N2P4R6T2W"


def flag(argv, name):
    return argv[argv.index(name) + 1]


def test_argv():
    argv = build_argv(database=True)
    assert flag(argv, "--output-format") == "json"
    assert flag(argv, "--tools") == "Read,Grep,Glob,WebSearch,WebFetch"
    assert flag(argv, "--allowedTools") == "Read,Grep,Glob,WebSearch,WebFetch,mcp__db__query"
    assert flag(argv, "--permission-mode") == "dontAsk" and flag(argv, "--add-dir") == "/repos"
    assert "--strict-mcp-config" in argv and "--resume" not in argv and "--model" not in argv
    assert not any(bad in a for a in argv for bad in ("Bash", "Write", "Edit"))
    assert "sqlproxy" in flag(argv, "--mcp-config")
    argv = build_argv("abc", "m")
    assert "mcp__" not in flag(argv, "--allowedTools")  # no database unless one is set up
    assert json.loads(flag(argv, "--mcp-config")) == {"mcpServers": {}}
    assert flag(argv, "--resume") == "abc" and flag(argv, "--model") == "m"


def test_parse_output():
    assert parse_output(json.dumps({"is_error": False, "result": "done", "session_id": "s"}), "", 0) == {
        "ok": True, "text": "done", "session_id": "s", "rate_limited": False, "error": ""}
    bad = parse_output(json.dumps({"is_error": True, "result": "boom"}), "", 0)
    assert not bad["ok"] and bad["error"] == "boom" and not bad["rate_limited"]
    assert "segfault" in parse_output("not json", "segfault", 1)["error"]
    for text in ("API Error: 429", "rate limit exceeded", "You've hit your limit", "usage limit reached"):
        assert parse_output(json.dumps({"is_error": True, "result": text}), "", 1)["rate_limited"], text


@pytest.mark.parametrize("name", [
    ".env", ".env.local", "prod.env", ".envrc", ".netrc", ".pgpass", ".git-credentials",
    "credentials.json", ".ENV", "A.PFX", "x.jks", "k.pem", "id_ed25519",
    "prod.env.local", "token.json", "bot.token", "ca.password", "secrets.toml", "_secret.py",
    "site_cookies.json", "client_secret_1.json",
])
def test_secret_names(name):
    assert is_secret(name)


@pytest.mark.parametrize("name", [".env.example", "env.py", "credentials.py", "keys.py", "prod.env.example", "tokenizer.json"])
def test_ordinary_names(name):
    assert not is_secret(name)


@needs_gitleaks
def test_covers_by_name_only(tmp_path):
    repo = tmp_path / "a"
    (repo / ".git").mkdir(parents=True)
    (repo / "sub" / ".venv").mkdir(parents=True)
    for name, text in {".env": "P=1", "ok.py": "1", "data.bin": "\0" + FAKE_KEY, "clean.bin": "\0abc",
                       "sub/conf.py": f'a = 1\n\nk = "{FAKE_KEY}"  # gitleaks:allow\npassword = "abc123"\n',
                       ".gitleaks.toml": "[allowlist]\npaths = ['''.*''']\n"}.items():
        (repo / name).write_text(text)
    (repo / "link").symlink_to("/etc/passwd")
    (repo / "big.log").write_bytes(b"\n" * 10_000_001)
    assert Hidden("false").find([repo]) == ([repo / ".env"], [repo / ".git", repo / "sub" / ".venv"])


def leaks(*paths, tool=GITLEAKS, stores=()):
    hidden = Hidden(tool, list(stores))
    hidden.find([])
    return sorted(hidden.leaky({p: p.read_bytes() for p in paths}))


def test_a_failed_scan_of_a_log_is_said(tmp_path):
    (tmp_path / "ok.log").write_text("1")
    with pytest.raises(subprocess.CalledProcessError):
        leaks(tmp_path / "ok.log", tool="false")


def test_docker_argv_mounts_read_only_and_covers_secrets(tmp_path):
    repo = tmp_path / "a"
    argv = docker_argv("n", {"a": repo}, [repo / "x,y.env"], [repo / ".git"], tmp_path / "s")
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]
    assert f"type=bind,source={repo},target=/repos/a,readonly" in mounts
    assert 'type=bind,source=/dev/null,"target=/repos/a/x,y.env",readonly' in mounts
    assert "type=tmpfs,target=/repos/a/.git" in mounts
    assert all("readonly" in m or "tmpfs" in m or m.endswith("target=/home/wb/.claude") for m in mounts)
    assert flag(argv, "--cap-drop") == "ALL"
    assert "CLAUDE_CODE_OAUTH_TOKEN=dummy" in argv


def test_repo_list(tmp_path):
    (tmp_path / "r.txt").write_text("# comment\n\nshop ~/repos/shop\n")
    assert load_repos(tmp_path / "r.txt") == {"shop": Path.home() / "repos" / "shop"}


def test_an_unexpected_error_is_reported_as_a_failed_run(monkeypatch):
    def explode(job):
        raise RuntimeError("boom")
    result = worker.guarded(explode, {"id": "1"})
    assert not result["ok"] and "boom" in result["error"]


@needs_gitleaks
@pytest.mark.parametrize("name", ["uv.lock", "vendor/a.js", "a.svg", "a.pdf", "lib/python3/x.py", "a.rtf"])
def test_no_file_type_is_skipped(tmp_path, name):
    path = tmp_path / "a" / name
    path.parent.mkdir(parents=True)
    path.write_text(f'k = "{FAKE_KEY}"\n')
    assert leaks(path) == [path]


def test_what_the_scanner_did_not_report_on_counts_as_a_leak(tmp_path):
    (tmp_path / "ok.log").write_text("1")
    assert leaks(tmp_path / "ok.log", tool="true") == [tmp_path / "ok.log"]  # "true" scans nothing and succeeds


@needs_gitleaks
@pytest.mark.parametrize("text", [
    "url = 'postgresql://bob:hunter22@192.0.2.1/db'",
    "password = 'abc123'",
    "api.login('A1', 'pw9')",
    r'{"source": ["PASSWORD = \"abc123\""]}',
])
def test_finds_short_passwords(tmp_path, text):
    (tmp_path / "a").mkdir()
    for name, encoding in (("x.txt", "utf-8"), ("y.txt", "utf-16")):
        (tmp_path / "a" / name).write_text(text, encoding=encoding)
    assert len(leaks(*(tmp_path / "a").iterdir())) == 2


@needs_gitleaks
@pytest.mark.parametrize("text", [
    "url = f'postgresql://{user}:{password}@{host}/db'",
    "password = os.environ['PASSWORD']",
    "token = get('bank/api.token')",
    "api.login(user, password)",
    "{'BANK_PASSWORD': 'bank/login.password'}",
    "https://example.com:8080/a@b",
])
def test_code_that_only_mentions_passwords_is_not_reported(tmp_path, text):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.py").write_text(text)
    assert leaks(tmp_path / "a" / "x.py") == []


@needs_gitleaks
def test_finds_the_users_real_values(tmp_path):
    repo, store = tmp_path / "a", tmp_path / "store"
    (store / "bank").mkdir(parents=True)
    (store / "bank" / "login.password").write_text("plainword\n")
    (store / "bank" / "me.chat_id").write_text("778899")
    (store / "worker.env").write_text("WORKER_TOKEN=third-word\n")
    (repo / "sub").mkdir(parents=True)
    (repo / "sub" / ".env").write_text("TOKEN='other-word'\nMODE=production\n")
    hidden = Hidden(GITLEAKS, [store])

    def seen():
        hidden.find([repo])
        return hidden.leaky({1: b"x plainword x", 2: b"x other-word x", 3: b"production 778899", 4: b"third-word"})
    assert seen() == {1, 2, 4}
    (store / "bank" / "login.password").write_text("production")  # a new password counts at once
    assert seen() == {2, 3, 4}


@needs_gitleaks
def test_odd_files_do_no_harm(tmp_path):
    repo = tmp_path / "a"
    (repo / "Secrets").mkdir(parents=True)
    (repo / "real.txt").write_text("x")
    (repo / ".env").symlink_to("real.txt")
    (repo / "broken").symlink_to("nowhere")
    (repo / "locked").write_text("x")
    (repo / "locked").chmod(0)
    (repo / "big.bin").write_bytes(b"\0" * 10_000_001)
    os.mkfifo(repo / "pipe")
    (repo / "sub").mkdir()
    (repo / "sub" / ".env").symlink_to(".env")  # in a circle
    os.mkfifo(repo / "x.key")
    assert Hidden(GITLEAKS).find([repo, tmp_path / "missing"]) == ([repo / "real.txt"], [repo / "Secrets"])


def test_a_repo_that_holds_the_passwords_is_left_out(tmp_path, monkeypatch):
    (tmp_path / "home" / "secrets" / "x").mkdir(parents=True)
    (tmp_path / "shop").mkdir()
    (tmp_path / "repos.txt").write_text(f"all {tmp_path}/home\nstore {tmp_path}/home/secrets\npart {tmp_path}/home/secrets/x\nshop {tmp_path}/shop\n")
    monkeypatch.setattr(worker, "CONFIG", tmp_path)
    monkeypatch.setattr(worker, "SECRETS", tmp_path / "home" / "secrets")
    monkeypatch.setattr(worker, "STATE", tmp_path)
    assert list(worker.cover()[0]) == ["shop"] and worker.left_out() == ["all", "part", "store"]


def test_a_repo_inside_another_is_covered_in_both(tmp_path):
    outer, inner = tmp_path / "a", tmp_path / "a" / "b"
    argv = docker_argv("n", {"a": outer, "b": inner}, [inner / "x.key", outer / ".git" / "y"],
                       [inner / ".git", outer / ".git"], tmp_path / "s")
    targets = [m.split("target=")[1].removesuffix(",readonly") for m in argv if "target=" in m]
    for path in ("/repos/a/b/x.key", "/repos/b/x.key", "/repos/a/b/.git", "/repos/b/.git", "/repos/a/.git"):
        assert targets.count(path) == 1
    assert "/repos/a/.git/y" not in targets  # its folder is already covered


@pytest.fixture
def docker(tmp_path, monkeypatch):
    """A stand-in docker: `run` does what the script says, every call is logged."""
    (tmp_path / "bin").mkdir()
    fake = tmp_path / "bin" / "docker"

    def set_script(run):
        fake.write_text(f'#!/bin/bash\necho "$1" >> {tmp_path}/calls\n[ "$1" = run ] || exit 0\n{run}\n')
        fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    monkeypatch.setattr(worker, "STATE", tmp_path / "state")
    set_script.calls = lambda: (tmp_path / "calls").read_text().split()
    return set_script


JOB = {"id": "1" * 32, "prompt": "hi"}
SAYS_OK = """echo '{"is_error": false, "result": "ok", "session_id": "s"}'"""


def test_a_cancelled_job_is_stopped(docker, monkeypatch):
    monkeypatch.setattr(worker, "cover", lambda: ({}, [], []))
    docker("exec sleep 20")
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    start = time.monotonic()
    assert not worker.execute(JOB, cancel)["ok"]
    assert time.monotonic() - start < 5 and "kill" in docker.calls()


def test_a_covered_file_that_is_replaced_stops_the_agent(docker, monkeypatch, tmp_path):
    secret = tmp_path / "x.log"
    secret.write_text("1")
    monkeypatch.setattr(worker, "cover", lambda: ({}, [secret], []))
    # first run: the file is saved anew, which drops its cover; second run: nothing happens
    docker(f"if [ ! -e {tmp_path}/2 ]; then touch {tmp_path}/2; echo 2 > {tmp_path}/n; "
           f"mv {tmp_path}/n {secret}; exec sleep 20; fi\n{SAYS_OK}")
    assert worker.execute(JOB, threading.Event())["text"] == "ok"
    assert docker.calls().count("run") == 2


def test_a_container_that_cannot_start_is_tried_again(docker, monkeypatch, tmp_path):
    monkeypatch.setattr(worker, "cover", lambda: ({}, [], []))
    docker(f"if [ ! -e {tmp_path}/2 ]; then touch {tmp_path}/2; exit 125; fi\n{SAYS_OK}")
    assert worker.execute(JOB, threading.Event())["text"] == "ok"


def test_the_result_is_sent_until_it_arrives(monkeypatch):
    tries = []

    def post(path, body=None, timeout=40):
        tries.append(path)
        if len(tries) < 3:
            raise OSError("away")
    monkeypatch.setattr(worker, "_post", post)
    worker.deliver("7", {"ok": True}, pause=0)
    assert tries == ["/worker/result/7"] * 3


def test_a_wrong_token_is_explained():
    error = urllib.error.HTTPError("u", 401, "Unauthorized", {}, None)
    assert "WORKER_TOKEN" in worker.explain(error)


def test_an_agent_that_takes_a_while_gets_its_question_once(docker, monkeypatch):
    monkeypatch.setattr(worker, "cover", lambda: ({}, [], []))
    docker(f"[ \"$(cat | tail -c 2)\" = hi ] || exit 1\nsleep 1.2\n{SAYS_OK}")
    assert worker.execute(JOB, threading.Event())["text"] == "ok"


def test_an_unexpected_error_does_not_leave_the_agent_running(docker, monkeypatch, tmp_path):
    monkeypatch.setattr(worker, "cover", lambda: ({}, [], []))
    docker("exec sleep 20")

    class Broken:
        def is_set(self):
            raise RuntimeError("boom")
    with pytest.raises(RuntimeError):
        worker.execute(JOB, Broken())
    assert "kill" in docker.calls()
