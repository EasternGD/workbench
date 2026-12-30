"""The agent that answers on the card of an improvement can read what was changed."""
import os
from datetime import datetime

import pytest

from app import changes
from app.store import TZ
from app.worker import process_one
from runner import worker
from runner.change import unfinished
from tests.fakes import FakeRun
from tests.test_changes import PNG, agreed, ready
from tests.test_images import client, store  # noqa: F401


def asked(store, card):
    store.add_message("user", "這版改了什麼", card_id=card)
    run = FakeRun("好")
    process_one(store, run, datetime.now(TZ))
    return run.calls[-1][0], run.images[-1]


def test_what_was_changed_goes_along_also_after_it_is_over(store, client):
    card, id = ready(store)
    names = [f"change-{id}.diff", f"change-{id}-1.png"]
    prompt, files = asked(store, card)
    assert files == names and all(f"/images/{n}" in prompt for n in names)
    store.set_change(id, state="live")
    assert asked(store, card)[1] == names
    headers = {"Authorization": "Bearer " + "t" * 32}
    client.cookies.clear()
    assert client.get(f"/worker/made/{id}/0").status_code == 401
    assert client.get(f"/worker/made/{id}/0", headers=headers).text == "+button"
    assert client.get(f"/worker/made/{id}/1", headers=headers).content == PNG
    assert [client.get(f"/worker/made/{x}", headers=headers).status_code for x in (f"{id}/2", "9/0", "9/1")] == [404] * 3


def test_what_is_under_way_goes_along(store):
    card = agreed(store)
    id = changes.take(store)["id"]
    prompt, files = asked(store, card)
    assert files == [f"change-{id}-now.diff"] and "還沒做完" in prompt


def test_other_cards_get_nothing_more(store):
    ready(store)
    prompt, files = asked(store, store.create_card("別的", "user"))
    assert files == [] and "這張卡改了什麼" not in prompt


@pytest.fixture
def box(tmp_path):
    for name in ("tree", "src"):
        (tmp_path / "changes/7" / name / "app").mkdir(parents=True)
        (tmp_path / "changes/7" / name / "app/a.py").write_text("one\n")
    return tmp_path / "changes/7"


def test_unfinished_work_is_compared_without_following_links(box, tmp_path):
    assert unfinished(box) == "" == unfinished(tmp_path / "none")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "key").write_text("private")
    (box / "src/app/a.py").write_text("two\n")
    (box / "src/new.py").write_text("three")
    (box / "src/picture.png").write_bytes(PNG + b"\0")
    (box / "src/link").symlink_to(outside / "key")
    (box / "src/folder").symlink_to(outside)
    os.mkfifo(box / "src/pipe")
    said = unfinished(box)
    assert "-one\n+two\n" in said and "+three\n" in said and "picture.png" in said and "private" not in said


def test_the_computer_adds_its_own_part(box, tmp_path, monkeypatch):
    monkeypatch.setattr(worker, "STATE", tmp_path)
    monkeypatch.setenv("WORKBENCH_URL", "http://127.0.0.1:1")
    (box / "src/app/a.py").write_text("two\n")
    out = tmp_path / "out"
    out.mkdir()
    worker.fetch_images(["change-7-now.diff", "change-8-now.diff"], out)
    assert [p.name for p in out.iterdir()] == ["change-7-now.diff"]
    for name in ("change-7/../x.diff", "../change-7.diff", "change-7.png"):
        with pytest.raises(ValueError):
            worker.fetch_images([name], out)
