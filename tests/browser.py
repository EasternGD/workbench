"""A real page in a real browser, served over plain http under a name that is not localhost."""
import socket
import threading
import time

import pytest
import uvicorn

from app.store import Store
from app.web import create_app, hash_password
from tests.conftest import HOST

# an open page asks for news every 5 seconds when nothing runs: here ten times as often, so that no test sits waiting
SOONER = "const later = setTimeout; window.setTimeout = (run, ms, ...more) => later(run, ms === 5000 ? 500 : ms, ...more)"


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


@pytest.fixture
def files():
    return None


@pytest.fixture
def site(store, tmp_path, files, accounts):
    (tmp_path / "memory").mkdir()
    held = socket.socket()  # kept and handed over, so that no other test can take the port in between
    held.bind(("127.0.0.1", 0))
    port = held.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(
        create_app(store, hash_password("pw"), "s" * 32, memory=tmp_path / "memory", files=files, accounts=accounts),
        port=port, log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [held]})
    thread.start()
    while not server.started:
        assert thread.is_alive(), "the site did not start"
        time.sleep(0.01)
    yield f"http://{HOST}:{port}"
    server.should_exit = True
    thread.join(10)
    held.close()


@pytest.fixture
def page_at(chromium, site):
    contexts = []

    def open_page(width: int, path: str = "/", height: int = 800, **options):
        context = chromium.new_context(viewport={"width": width, "height": height}, base_url=site, **options)
        contexts.append(context)
        context.add_init_script(SOONER)
        page = context.new_page()
        page.set_default_timeout(8000)
        page.goto("/login")
        page.fill("input[name=password]", "pw")
        page.click("button")
        page.wait_for_url(site + "/")
        if path != "/":
            page.goto(path)
        return page
    yield open_page
    for context in contexts:
        context.close()
