import base64
import os
import shutil
import time
from pathlib import Path

import pytest

from runner.files import MAX_BYTES, read
from runner.hide import Hidden

GITLEAKS = os.environ.get("GITLEAKS_BIN") or shutil.which("gitleaks") or str(
    Path(__file__).parent.parent / ".tools" / "gitleaks")
needs_gitleaks = pytest.mark.skipif(not Path(GITLEAKS).exists(), reason="gitleaks not available")
FAKE_KEY = "AKIA" + "Z7QK3M5N2P4R6T2W"  # split so that this file is not itself reported


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "repo" / "sub").mkdir(parents=True)
    return tmp_path / "repo"


@pytest.fixture
def get(repo, tmp_path):
    hidden = Hidden(GITLEAKS)
    return lambda path, name="r": read(name, path, {"r": repo}, hidden)


@needs_gitleaks
def test_reads_an_ordinary_file(repo, get):
    (repo / "sub" / "報告 1.md").write_text("內容")
    assert base64.b64decode(get("sub/報告 1.md")["data"]).decode() == "內容"
    (repo / "link.md").symlink_to("sub/報告 1.md")
    assert "data" in get("link.md")
    (repo / "empty").touch()
    assert get("empty") == {"data": ""}


@needs_gitleaks
def test_what_is_outside_is_missing(repo, get, tmp_path):
    (tmp_path / "out.txt").write_text("x")
    (repo / "a.txt").write_text("x")
    (repo / "link.txt").symlink_to(tmp_path / "out.txt")
    (repo / "folder").symlink_to(tmp_path)
    (repo / "circle").symlink_to("circle")
    os.mkfifo(repo / "pipe")
    for path in ("../out.txt", str(tmp_path / "out.txt"), str(repo / "a.txt"), "link.txt", "folder/out.txt", "circle",
                 "pipe", "sub", "", ".", "none.txt", "a\0b", "x" * 5000, "\ud800"):
        assert get(path) == {"error": "missing"}, path
    assert get("a.txt", name="other") == {"error": "missing"}


@needs_gitleaks
def test_credentials_are_hidden(repo, get):
    (repo / ".env").write_text("A=1")
    (repo / ".git").mkdir()
    (repo / ".git" / "config").write_text("x")
    (repo / "key.py").write_text(f"k = '{FAKE_KEY}'")
    (repo / "real.txt").write_text("plain")
    (repo / "sub" / ".env").symlink_to("../real.txt")
    (repo / "to-env").symlink_to(".env")
    assert "data" in get("key.py")  # not by what is written inside
    for path in (".env", ".git/config", "real.txt", "sub/.env", "to-env", "sub/../.env"):
        assert get(path) == {"error": "hidden"}, path


@needs_gitleaks
def test_size_limit(repo, get):
    (repo / "big").write_bytes(b"\n" * (MAX_BYTES + 1))
    assert get("big") == {"error": "too_big"}
    (repo / "fits").write_bytes(b"\n" * MAX_BYTES)
    assert "data" in get("fits")


def test_the_loop_survives_and_answers(monkeypatch):
    from runner import worker
    sent, jobs = [], [{"id": "1", "repo": "r", "path": "p"}, OSError("away"), {"id": "2", "repo": "r", "path": "p"}]

    def post(path, body=None, timeout=40):
        if path != "/worker/file/next":
            sent.append((path, body))
            return None
        if not jobs:
            raise SystemExit
        job = jobs.pop(0)
        if isinstance(job, Exception):
            raise job
        return job
    answers = [{"data": "eA=="}, ValueError("scan broke")]

    def read_file(repo, path):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(worker, "_post", post)
    monkeypatch.setattr(worker, "read_file", read_file)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    with pytest.raises(SystemExit):
        worker.serve_files()
    assert sent == [("/worker/file/result/1", {"data": "eA=="}), ("/worker/file/result/2", {"error": "failed"})]
