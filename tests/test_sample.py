"""The trial version opens without a password; the workbench itself still asks for one."""
from fastapi.testclient import TestClient

from app.sample import PASSWORD, trial_app
from app.store import Store
from app.web import create_app, hash_password


def client(app) -> TestClient:
    return TestClient(app, follow_redirects=False)


def test_the_trial_opens_without_a_password(tmp_path):
    store = Store(str(tmp_path / "w.db"))
    id = store.create_card("範例", "user")
    trial = client(trial_app(store, tmp_path))
    assert trial.get("/").status_code == 200
    assert trial.get(f"/cards/{id}", headers={"Cookie": "wb=stale"}).status_code == 200
    # the steps of a trial, and the check that it is up, still find the form of the login page
    assert "password" in trial.get("/login").text
    assert trial.post("/login", data={"password": PASSWORD}).headers["location"] == "/"


def test_another_page_still_cannot_change_the_trial(tmp_path):
    store = Store(str(tmp_path / "w.db"))
    id = store.create_card("範例", "user")
    trial = client(trial_app(store, tmp_path))
    assert trial.post(f"/cards/{id}/close", headers={"Origin": "http://evil.test"}).status_code == 403
    assert store.get_card(id).status != "closed"


def test_the_workbench_itself_still_asks(tmp_path):
    real = client(create_app(Store(str(tmp_path / "w.db")), hash_password("pw"), "s" * 32, memory=tmp_path))
    answer = real.get("/")
    assert answer.status_code == 303 and answer.headers["location"] == "/login"
