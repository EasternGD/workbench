"""What the user has not looked at yet stands out in the list."""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.store import Store
from app.web import create_app, hash_password
from tests.browser import files, page_at, site, store  # noqa: F401


@pytest.fixture
def client(store, tmp_path):
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32, memory=tmp_path), follow_redirects=False)
    client.post("/login", data={"password": "pw"})
    return client


@pytest.fixture
def card(store):
    card = store.create_card("查一下", "user")
    store.add_turn(card, "user", "查一下")
    return card


def answer(store, card, text="好"):
    store.add_turn(card, "agent", text)
    store.set_status(card, "waiting", actor="agent")


def test_only_news_counts_and_opening_the_card_ends_it(store, client, card):
    unread = lambda: store.get_card(card).unread
    assert not unread()  # the user's own words are no news
    answer(store, card)
    client.get("/")
    assert unread()  # seeing the list is not reading the card
    client.get(f"/cards/{card}")
    assert not unread()
    client.post(f"/cards/{card}/reply", data={"text": "再查"})
    assert not unread()
    answer(store, card)
    assert unread()


def test_a_page_in_the_background_does_not_count(store, client, card):
    answer(store, card)
    client.get(f"/cards/{card}", headers={"X-Hidden": "1"})
    assert store.get_card(card).unread
    client.get(f"/cards/{card}")
    assert not store.get_card(card).unread


def test_reminders_and_failures_are_news_too(store, client, card):
    client.get(f"/cards/{card}")
    store.add_message("schedule", "提醒：開會", card_id=card)
    assert store.get_card(card).unread
    client.get(f"/cards/{card}")
    assert not store.get_card(card).unread
    store.set_status(card, "failed", actor="agent", reason="x")
    assert store.get_card(card).unread


def test_closed_cards_are_never_unread(store, card):
    answer(store, card)
    store.set_status(card, "closed", actor="user")
    assert not store.get_card(card).unread


def test_an_older_database_gets_the_column(tmp_path):
    path = str(tmp_path / "old.db")
    card = Store(path).create_card("t", "user")
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE cards DROP COLUMN seen_at")
    new = Store(path)
    answer(new, card)
    assert new.get_card(card).unread


def test_unread_is_brighter_and_opening_it_dims_it(store, page_at, card):
    answer(store, card)
    other = store.create_card("另一張", "user")
    answer(store, other)
    page = page_at(1393, f"/cards/{other}")
    look = """id => { const s = getComputedStyle(document.querySelector(`#list a[href$="/cards/${id}"] b`));
      return [s.color, +s.fontWeight] }"""
    (bright, bold), (dim, thin) = page.evaluate(look, card), page.evaluate(look, other)
    assert bright != dim and bold > thin
    page.locator(f'#list a[href$="/cards/{card}"]').click()
    page.wait_for_url(f"**/cards/{card}")
    assert page.evaluate(look, card) == [dim, thin]
    answer(store, other)  # while the user is somewhere else
    page.locator(f'#list a.unread[href$="/cards/{other}"]').wait_for()
    assert page.evaluate(look, other) == [bright, bold]
