import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.store import SCHEMA, Store, stamp

TZ = ZoneInfo("Asia/Taipei")


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "w.db"))


def now():
    return datetime.now(TZ)


def test_dedupe(store):
    assert store.add_message("schedule", "x", dedupe_key="k") is not None
    assert store.add_message("schedule", "x", dedupe_key="k") is None


def test_claim_is_exclusive(store):
    store.add_message("user", "x")
    assert store.claim_message(now()).text == "x"
    assert store.claim_message(now()) is None


def test_recover(store):
    store.add_message("user", "x")
    store.claim_message(now())
    assert store.recover() == 1
    assert store.claim_message(now()).text == "x"


def test_retry_not_before_and_failure_count(store):
    mid = store.add_message("user", "x")
    store.claim_message(now())
    later = now() + timedelta(minutes=10)
    store.retry_message(mid, later)
    assert store.claim_message(now()) is None
    msg = store.claim_message(later + timedelta(seconds=1))
    assert msg.attempts == 0  # a rate-limit retry is not a failure
    store.retry_message(mid, now(), failed=True)
    assert store.claim_message(now() + timedelta(seconds=1)).attempts == 1


def test_message_keeps_its_card(store):
    mid = store.add_message("user", "x")
    card = store.create_card("t", "user")
    store.claim_message(now())
    store.attach_message(mid, card)
    store.recover()
    assert store.claim_message(now()).card_id == card
    store.attach_message(mid, card)  # a retry does not repeat the turn
    assert [t.text for t in store.turns(card)] == ["x"]


def test_agent_cannot_close_or_reopen(store):
    card = store.create_card("t", "user")
    with pytest.raises(PermissionError):
        store.set_status(card, "closed", actor="agent")
    store.set_status(card, "closed", actor="user")
    with pytest.raises(PermissionError):
        store.set_status(card, "waiting", actor="agent")
    store.set_status(card, "new", actor="system")
    assert store.get_card(card).status == "new"


def test_unknown_status_rejected(store):
    card = store.create_card("t", "user")
    with pytest.raises(ValueError):
        store.set_status(card, "done", actor="user")


def test_open_cards_newest_first_without_closed(store):
    a = store.create_card("a", "user")
    b = store.create_card("b", "user")
    store.add_turn(a, "user", "bump")
    assert [c.id for c in store.open_cards()] == [a, b]
    store.set_status(b, "closed", actor="user")
    assert [c.id for c in store.open_cards()] == [a]


def test_merge(store):
    src, dst = store.create_card("s", "user"), store.create_card("d", "user")
    store.add_turn(dst, "user", "one")
    store.add_turn(src, "user", "two")
    store.set_session(src, "s1")
    store.set_session(dst, "s2")
    queued = store.add_message("user", "pending", card_id=src)
    store.merge(src, dst)
    assert [t.text for t in store.turns(dst)] == ["one", "two"]
    assert store.turns(src) == []
    assert store.get_card(src).status == "closed"
    assert store.get_card(src).session_id is None
    assert store.get_card(dst).session_id is None
    msg = store.claim_message(now())
    assert (msg.id, msg.card_id) == (queued, dst)
    assert [f.kind for f in store.feedback(dst)] == ["merge"]


def test_split(store):
    card = store.create_card("c", "user")
    store.add_turn(card, "user", "keep")
    moved = store.add_turn(card, "user", "move")
    store.set_session(card, "s1")
    new = store.split(card, [moved], "other")
    assert [t.text for t in store.turns(card)] == ["keep"]
    assert [t.text for t in store.turns(new)] == ["move"]
    assert store.get_card(card).session_id is None
    assert store.get_card(new).session_id is None
    assert [f.kind for f in store.feedback(card)] == ["split"]


def test_split_rejects_foreign_turn(store):
    a, b = store.create_card("a", "user"), store.create_card("b", "user")
    foreign = store.add_turn(b, "user", "x")
    with pytest.raises(ValueError):
        store.split(a, [foreign], "n")


def test_agent_cards_on(store):
    store.create_card("a", "agent")
    store.create_card("b", "user")
    assert store.agent_cards_on(now().date()) == 1
    assert store.agent_cards_on(now().date() - timedelta(days=1)) == 0


def test_an_old_database_gains_the_new_columns(tmp_path):
    path = str(tmp_path / "old.db")
    schema = SCHEMA.replace(" started_at TEXT,", "")
    assert schema != SCHEMA
    with sqlite3.connect(path) as db:
        db.executescript(schema)
        db.execute("INSERT INTO cards (id, title, status, reason, session_id, created_by, tier, merged_into, epoch, created_at, updated_at) VALUES (7,'舊卡','waiting','',NULL,'user','general',NULL,0,'2026','2026')")
        db.execute("INSERT INTO turns VALUES (1,7,'agent','舊回覆','2026')")
        db.execute("INSERT INTO messages (id, source, text, card_id, created_at) VALUES (1,'user','問',7,'2026')")
    for _ in range(2):
        store = Store(path)
    assert store.get_card(7).title == "舊卡" and store.turns(7)[0].text == "舊回覆"
    assert store.claim_message(datetime.now(TZ)).text == "問"
    assert store.running_since(7)


def test_groups_and_order(store):
    ids = {}
    for status in ("closed", "new", "planning", "suggest_close", "waiting", "failed"):
        ids[status] = store.create_card(status, "user")
        store.set_status(ids[status], status, actor="user")
    for status in ("planning", "new"):
        store.add_message("user", "x", card_id=ids[status])
    newer = store.create_card("waiting 2", "user")
    store.set_status(newer, "waiting", actor="user")
    assert [(name, [c.title for c in cards]) for name, cards in store.grouped_cards()] == [
        ("待處理", ["failed", "waiting 2", "waiting", "suggest_close"]), ("處理中", ["new", "planning"]),
        ("今天關閉", ["closed"])]


def test_summary_prefers_the_reason(store):
    card = store.create_card("t", "user")
    assert store.get_card(card).summary == ""
    store.add_turn(card, "agent", "## 結論\n\n**沒有訂單**，見 [表](https://a.example/x)\n\n|a|\n|-|\n" + "長" * 200)
    store.add_turn(card, "user", "好")
    assert store.get_card(card).summary.startswith("結論 沒有訂單，見 表")
    assert len(store.get_card(card).summary) <= 80
    store.set_status(card, "failed", actor="agent", reason="逾時")
    assert store.get_card(card).summary == "逾時"


def test_running_since_is_set_while_processing_only(store):
    card, now = store.create_card("t", "user"), datetime.now(TZ)
    store.add_message("user", "x", card_id=card)
    assert store.running_since(card) is None
    message = store.claim_message(now)
    assert store.running_since(card) == stamp(now)
    store.retry_message(message.id, now)
    assert store.running_since(card) is None
    store.claim_message(now)
    store.recover()
    assert store.running_since(card) is None
    store.claim_message(now)
    store.finish_message(message.id, card)
    assert store.running_since(card) is None
