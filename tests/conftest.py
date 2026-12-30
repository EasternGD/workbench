import asyncio
import functools
import hashlib
import os
import sqlite3
from pathlib import Path

os.environ["TZ"] = "Asia/Taipei"  # read when app.store is imported

import pytest

from tests import workers

# Preparing a test, made cheap. Nothing here is shared that a test could change:
# waiting for the disk is most of what the database costs when many run at once, and no test is about a power cut
_connect = sqlite3.connect


def _quick(*args, **kwargs):
    db = _connect(*args, **kwargs)
    db.execute("PRAGMA synchronous=OFF")
    return db


sqlite3.connect = _quick
hashlib.scrypt = functools.lru_cache(maxsize=256)(hashlib.scrypt)  # the same words in, the same out

import app.web  # noqa: E402

app.web.hash_password = functools.cache(app.web.hash_password)  # before the tests import it


def pytest_configure(config):
    """In the container of an agent that writes a change, all the tests are the system's to run, once."""
    if not os.environ.get("WORKBENCH_AGENT") or hasattr(config, "workerinput"):
        return
    tests = Path(__file__).resolve().parent
    named = [Path(config.invocation_params.dir, a.split("::")[0]).resolve() for a in config.args]
    if config.args_source != config.ArgsSource.ARGS or {tests, tests.parent} & set(named):
        pytest.exit("全部測試由系統跑一次。請指定和這次改動有關的測試檔，例如 tests/test_x.py", returncode=4)


def pytest_xdist_auto_num_workers(config):
    cores = workers.cores()
    config.places = []  # held until this run ends
    return workers.take(workers.wanted(cores, workers.available()), cores,
                        os.environ.get("WORKBENCH_TEST_SLOTS") or workers.PLACES, config.places)


HOST = "workbench.test"
_browser_loop = None


def pytest_runtest_setup(item):
    """The browser stays open for the whole run, and with it an event loop that counts as running in this thread.
    Only the tests that use the browser see it: the others may start their own."""
    asyncio._set_running_loop(_browser_loop if "chromium" in item.fixturenames else None)


@pytest.fixture(scope="session")
def chromium():
    """One browser for each process of the tests; every test opens a context of its own in it."""
    global _browser_loop
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as p:
        _browser_loop = asyncio._get_running_loop()
        if not Path(p.chromium.executable_path).exists():
            pytest.skip("run: uv run playwright install chromium")
        browser = p.chromium.launch(args=[f"--host-resolver-rules=MAP {HOST} 127.0.0.1, MAP evil.test 127.0.0.1"])
        yield browser
        asyncio._set_running_loop(_browser_loop)
        browser.close()


@pytest.fixture
def accounts():
    """None: the page says nothing of Claude accounts. tests/test_accounts.py has some."""
    return None
