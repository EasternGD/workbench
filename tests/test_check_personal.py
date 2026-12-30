"""The check before a commit, run by git itself in a throwaway repo."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
PRIVATE = "192.168" + ".7.20"  # split: this file goes through the check too


@pytest.fixture
def repo(tmp_path):
    home, folder = tmp_path / "home", tmp_path / "framework"
    config = home / ".config" / "workbench"
    config.mkdir(parents=True)
    (home / ".ssh").mkdir()
    for name in ("bakery", "side-project", "photos"):
        (home / "code" / name).mkdir(parents=True)
    (config / "settings.env").write_text(
        f'WORKBENCH_URL="http://{PRIVATE}:8780"\nTZ="UTC"\nSERVER_SSH="attic"\nDB_NAME="orders_db"\nDB_SCHEMAS="public jo"\n')
    (config / "repos.txt").write_text("# mine\nbakery ~/code/bakery\n")
    (config / "lookups.json").write_text(json.dumps({"door-status": {}}))
    (config / "personal-words.txt").write_text("Secret Hobby\n")
    (home / ".ssh" / "config").write_text("Host cellar *.lan\n  HostName cellar.example.net\n")
    folder.mkdir()
    for name in ("tools", ".githooks"):
        shutil.copytree(ROOT / name, folder / name, ignore=shutil.ignore_patterns("__pycache__"))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CFG"))} | {"HOME": str(home)}

    def git(*args):
        return subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@example.com", *args],
                              cwd=folder, env=env, capture_output=True, text=True)

    git("init", "-q")
    git("config", "core.hooksPath", ".githooks")

    def commit(text="ok", name="a.txt", message="add"):
        (folder / name).write_text(text)
        git("add", "-A")
        done = git("commit", "-m", message)
        return done.returncode == 0, done.stderr
    commit.git, commit.folder, commit.config = git, folder, config
    return commit


def test_ordinary_text_passes(repo):
    ok, said = repo("bakery-price, unbakery, photos, public, 127.0.0.1, 192.0.2.10, version 1.2.3.4.5\n")
    assert ok, said


def test_hidden_folders_beside_the_repos_are_no_repos(repo, tmp_path):
    (tmp_path / "code/.some_cache").mkdir(parents=True)
    assert repo("skips .some_cache\n")[0]


@pytest.mark.parametrize("text", [
    PRIVATE, f"http://{PRIVATE}:8780/x", "8.8" + ".8.8", "用bakery查", "BAKERY", "side-project", "~/code/bakery/a.py",
    "attic", "orders_db", "jo.fills", "cellar", "cellar.example.net", "door-status", "a secret hobby"])
def test_personal_details_stop_the_commit(repo, text):
    ok, said = repo(f"fine\n{text}\n")
    assert not ok and "a.txt:2" in said


def test_names_and_messages_count_too(repo):
    assert not repo(name="bakery.md")[0]
    repo.git("rm", "-qf", "bakery.md")
    ok, said = repo(message="fix it for attic")
    assert not ok and "提交訊息:1" in said


def test_what_is_staged_counts_not_what_is_on_disk(repo):
    (repo.folder / "a.txt").write_text(PRIVATE)
    repo.git("add", "-A")
    (repo.folder / "a.txt").write_text("clean")
    assert repo.git("commit", "-m", "x").returncode
    repo.git("add", "-A")
    (repo.folder / "a.txt").write_text(PRIVATE)
    assert repo.git("commit", "-m", "x").returncode == 0


def test_addresses_are_checked_without_any_settings(repo):
    shutil.rmtree(repo.config)
    assert not repo(PRIVATE)[0] and repo("bakery")[0]


def test_unreadable_settings_stop_the_commit(repo):
    (repo.config / "lookups.json").write_text("{broken")
    assert not repo()[0]


def test_a_setting_that_is_the_same_on_every_computer_is_not_personal(repo):
    (repo.config / "settings.env").write_text(f'WORKBENCH_URL="http://127.0.0.1:8780"\nBIND_IP="127.0.0.1"\nDB_ADDR="{PRIVATE}:5432"\n')
    ok, said = repo("curl http://127.0.0.1:8780\n")
    assert ok, said
    assert not repo(f"{PRIVATE}\n")[0]


def test_a_source_of_the_framework_is_not_a_personal_name(repo):
    """The user has a repo called like something the framework connects to."""
    (repo.config / "repos.txt").write_text("bakery ~/code/bakery\nweather ~/code/weather\n")
    assert not repo("reads weather")[0]
    folder = repo.folder / "app/sources/weather"
    folder.mkdir(parents=True)
    (folder / "source.json").write_text("{}")
    assert repo("reads weather")[0] and not repo("reads bakery")[0]
    (repo.config / "personal-words.txt").write_text("weather\n")  # said by the user: that counts
    assert not repo("weather again")[0]
