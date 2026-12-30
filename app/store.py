"""SQLite storage. One connection per operation, so threads can share a Store."""
import hashlib
import json
import shutil
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from croniter import croniter

from app.permits import KINDS

TZ = ZoneInfo(os.environ.get("TZ") or "UTC")
SHORTEST = timedelta(minutes=5)  # between two runs of one schedule
# What is kept is how the work ended; whose turn it is follows from that and from the messages still to be handled
STATUSES = {"new", "planning", "waiting", "suggest_close", "failed", "closed", "idle"}  # idle: a schedule not due yet
YOURS, WORKING, CLOSED, LATER, TODAY = "待處理", "處理中", "已關閉", "等時間", "今天關閉"
# a question about a change to the workbench can be picked from only while the change is as it was asked about.
# By its "kind"; none: the change stopped and was not made
DECIDABLE = {None: ("failed",), "found": ("ready", "opening", "unproven", "live"), "failing": ("ready", "opening"),
             "undone": ("undone",)}
KIND = {"talk": "對話", "remind": "提醒", "track": "追蹤", "improve": "優化"}
MARKS = {"failed": "失敗", "suggest_close": "可關閉"}  # shown only while it is the user's turn

SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new',
  reason TEXT NOT NULL DEFAULT '', session_id TEXT, created_by TEXT NOT NULL,
  tier TEXT NOT NULL DEFAULT 'general', merged_into INTEGER, epoch INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, seen_at TEXT, kind TEXT NOT NULL DEFAULT 'talk', parent INTEGER);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, text TEXT NOT NULL, dedupe_key TEXT UNIQUE,
  card_id INTEGER, state TEXT NOT NULL DEFAULT 'queued', attempts INTEGER NOT NULL DEFAULT 0,
  not_before TEXT, turn_id INTEGER, schedule_id INTEGER, started_at TEXT, created_at TEXT NOT NULL,
  origin INTEGER);
CREATE TABLE IF NOT EXISTS turns (
  id INTEGER PRIMARY KEY, card_id INTEGER NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY, card_id INTEGER NOT NULL, kind TEXT NOT NULL, note TEXT NOT NULL,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS schedules (
  id INTEGER PRIMARY KEY, card_id INTEGER, mode TEXT NOT NULL, cron TEXT, text TEXT NOT NULL,
  next_run TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, failures INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY, card_id INTEGER, text TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
  created_at TEXT NOT NULL, turn_id INTEGER, replaces TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS checks (
  id INTEGER PRIMARY KEY, schedule_id INTEGER NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS artifacts (
  id INTEGER PRIMARY KEY, turn_id INTEGER NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
  repo TEXT NOT NULL, path TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lookups (name TEXT PRIMARY KEY, about TEXT NOT NULL, command TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS grants (
  id INTEGER PRIMARY KEY, card_id INTEGER NOT NULL, name TEXT NOT NULL, about TEXT NOT NULL, command TEXT NOT NULL,
  why TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending', told INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
  scope TEXT NOT NULL DEFAULT 'personal', queries TEXT NOT NULL DEFAULT '[]', level INTEGER NOT NULL DEFAULT 0,
  level_why TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS repeats (
  card_id INTEGER NOT NULL, text TEXT NOT NULL, day TEXT NOT NULL, wanted TEXT NOT NULL, PRIMARY KEY (card_id, text));
CREATE TABLE IF NOT EXISTS looks (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS asks (turn_id INTEGER PRIMARY KEY, questions TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS images (
  id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL, kind TEXT NOT NULL, gone INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS changes (
  id INTEGER PRIMARY KEY, grant_id INTEGER NOT NULL UNIQUE, card_id INTEGER NOT NULL, about TEXT NOT NULL,
  why TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'building', wish TEXT NOT NULL DEFAULT '', slot INTEGER,
  attempts INTEGER NOT NULL DEFAULT 0, started_at TEXT, not_before TEXT, files TEXT NOT NULL DEFAULT '[]',
  guarded TEXT NOT NULL DEFAULT '[]', commit_id TEXT NOT NULL DEFAULT '', reviewed TEXT NOT NULL DEFAULT '',
  diff_id INTEGER, url TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS links (
  turn_id INTEGER NOT NULL, card_id INTEGER NOT NULL, how TEXT NOT NULL, PRIMARY KEY (turn_id, card_id, how));
CREATE TABLE IF NOT EXISTS sources (
  name TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT '', enabled_at TEXT, preview TEXT NOT NULL DEFAULT '[]',
  excluded TEXT NOT NULL DEFAULT '[]', problem TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS events (message_id INTEGER PRIMARY KEY, source TEXT NOT NULL, key TEXT NOT NULL, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS threads (source TEXT NOT NULL, key TEXT NOT NULL, card_id INTEGER NOT NULL, PRIMARY KEY (source, key));
CREATE TABLE IF NOT EXISTS edits (
  id INTEGER PRIMARY KEY, grant_id INTEGER NOT NULL UNIQUE, card_id INTEGER NOT NULL, repo TEXT NOT NULL, task TEXT NOT NULL,
  big INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'waiting', summary TEXT NOT NULL DEFAULT '',
  tests TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', files TEXT NOT NULL DEFAULT '[]',
  diff TEXT NOT NULL DEFAULT '', tree TEXT NOT NULL DEFAULT '', not_before TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS advanced (
  id INTEGER PRIMARY KEY, card_id INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'finding', text TEXT NOT NULL,
  minutes INTEGER NOT NULL, folders TEXT NOT NULL DEFAULT '[]', wanted TEXT NOT NULL DEFAULT '[]', ends_at TEXT,
  asked_at TEXT, asked_turn INTEGER NOT NULL DEFAULT 0, round INTEGER NOT NULL DEFAULT 0, heard INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL DEFAULT '',
  tests TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', files TEXT NOT NULL DEFAULT '[]',
  diff TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS prechecks (
  grant_id INTEGER PRIMARY KEY, files TEXT NOT NULL DEFAULT '[]', done INTEGER NOT NULL DEFAULT 0,
  notes TEXT NOT NULL DEFAULT '[]');
CREATE TABLE IF NOT EXISTS config_changes (
  id INTEGER PRIMARY KEY, card_id INTEGER NOT NULL, grant_id INTEGER UNIQUE, changes TEXT NOT NULL,
  yes INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'waiting', note TEXT NOT NULL DEFAULT '',
  done_at TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS series (
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, event_id TEXT NOT NULL, repeats INTEGER NOT NULL DEFAULT 0,
  wanted TEXT NOT NULL DEFAULT '', lead TEXT NOT NULL DEFAULT '', UNIQUE (source, event_id));
CREATE TABLE IF NOT EXISTS occurrences (
  id INTEGER PRIMARY KEY, series_id INTEGER NOT NULL, original TEXT NOT NULL, start TEXT NOT NULL,
  all_day INTEGER NOT NULL, title TEXT NOT NULL, location TEXT NOT NULL, note TEXT NOT NULL,
  gone INTEGER NOT NULL DEFAULT 0, opened INTEGER NOT NULL DEFAULT 0, color TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS artifacts_turn ON artifacts (turn_id);
"""


@dataclass
class Message:
    id: int
    source: str
    text: str
    card_id: int | None
    attempts: int


@dataclass
class Card:
    id: int
    title: str
    status: str
    reason: str
    session_id: str | None
    created_by: str
    updated_at: str
    tier: str = "general"
    epoch: int = 0  # goes up when a merge or split rewrites the card's turns
    summary: str = ""  # one line: why it is in this state, or how the last reply begins
    busy: int | None = None  # 1: work is queued or running; 0: only a reminder is; None: nothing
    reminder: str | None = None  # not handled by the agent yet
    unread: int = 0  # something came after the user last opened it
    kind: str = "talk"
    parent: int | None = None  # the card it came from

    @property
    def state(self) -> str:
        if self.status == "closed":
            return CLOSED
        if self.status == "idle":
            return LATER
        return WORKING if self.busy else YOURS

    @property
    def mark(self) -> str:
        return MARKS.get(self.status, "") if self.busy is None else ""


@dataclass
class Turn:
    id: int
    card_id: int
    role: str
    text: str
    created_at: str


@dataclass
class Artifact:
    id: int
    turn_id: int  # it goes wherever its turn goes when cards are merged or split
    kind: str
    title: str
    body: str
    repo: str
    path: str
    created_at: str


@dataclass
class Image:
    """A picture the user pasted. The file is kept for a while only; this row stays."""
    id: int
    turn_id: int | None
    kind: str
    gone: int

    @property
    def name(self) -> str:
        return f"{self.id}.{self.kind}"


@dataclass
class Schedule:
    id: int
    card_id: int | None
    mode: str
    cron: str | None
    text: str
    next_run: str


@dataclass
class Occurrence:
    """One time an event of a calendar source happens, with what holds for all of its series."""
    id: int
    series_id: int
    original: str  # the date it was first on: with the event's id it names this one time
    start: str  # a date for a whole day, else the time with its zone
    all_day: int
    title: str
    location: str
    note: str
    gone: int  # no longer there
    opened: int  # its conversation was opened
    source: str
    event_id: str
    repeats: int  # seen more than once at a time: only on the calendar
    wanted: str  # what the user said: "on", "off", or nothing
    lead: str  # how long before, as the user said: "7d" or "3h"; nothing: the day before
    color: str  # "#rrggbb" as the calendar has it, or nothing


@dataclass
class Proposal:
    id: int
    card_id: int | None
    text: str
    created_at: str
    turn_id: int | None = None  # the reply that noted it
    replaces: str = "[]"  # what was remembered before and no longer holds


WORKING_CHANGES = ("building", "opening", "keeping", "undoing", "dropping")  # the user's computer has something to do


@dataclass
class Change:
    """A change to the workbench itself, on a branch of its own until the user decides."""
    id: int
    grant_id: int
    card_id: int
    about: str
    why: str
    state: str  # building, ready, opening, keeping, unproven, live, undoing, undone, dropping, dropped, failed
    wish: str  # what the user wants different after trying it
    next: str  # the same, said while it was being made
    untested: str  # the commit that went live before it was tested together with the newest version
    unreviewed: str  # the commit that went live and is still to be reviewed
    level: int  # 1 to 3: how careful the user wants it; 0: goes by what is changed
    slot: int | None  # its place among the trials, only while the user tries it
    attempts: int
    started_at: str | None
    files: list[str]
    guarded: list[str]  # those that touch permissions, passwords or the login
    commit_id: str
    reviewed: str  # the commit the user has read and approved
    diff_id: int | None
    url: str
    created_at: str
    not_before: str | None
    base: str  # the version of the workbench that commit_id includes and was tested with
    shown: str  # the commit that can be tried now
    down: int | None  # a trial still to be taken down
    planned: int  # 1: compared with the others under way
    spots: list[str]  # where the agent expects to change something
    after: list[int]  # changes to the same spot, to be decided first
    clash: list[int]  # finished ones that touch the same lines
    asked_at: str | None  # when the user last decided something
    doing: str  # what the user's computer was given to do
    phase: str  # how far it says it is
    going_live: int  # 1: too late to call off
    looks: int  # 1: something to see in the trial version
    told: dict  # steps to try, and what the user has to know; runner/accept.py says what is in it
    up: str  # the commit in use that the user has not confirmed yet
    live_at: str | None
    proof: int | None  # the message that has the agent check it for real
    was: dict  # what is known of the version in use, while the next one is made
    held: int  # 1: the user said not to put it live until they say so

    @property
    def working(self) -> bool:
        return self.state in WORKING_CHANGES

    @property
    def ability(self) -> bool:
        """Not to be judged by looking at it: needs a yes to what it can do, and a check once it is live."""
        return bool(self.guarded) and not (self.level and self.told.get("fast"))  # the user said beforehand to put it live at once


CHANGE_COLUMNS = {"untested": "TEXT NOT NULL DEFAULT ''", "unreviewed": "TEXT NOT NULL DEFAULT ''", "level": "INTEGER NOT NULL DEFAULT 0",
    "next": "TEXT NOT NULL DEFAULT ''",
    "base": "TEXT NOT NULL DEFAULT ''", "shown": "TEXT NOT NULL DEFAULT ''", "down": "INTEGER",
    "planned": "INTEGER NOT NULL DEFAULT 0", "spots": "TEXT NOT NULL DEFAULT '[]'", "after": "TEXT NOT NULL DEFAULT '[]'",
    "clash": "TEXT NOT NULL DEFAULT '[]'", "asked_at": "TEXT", "doing": "TEXT NOT NULL DEFAULT ''",
    "phase": "TEXT NOT NULL DEFAULT ''", "going_live": "INTEGER NOT NULL DEFAULT 0",
    "looks": "INTEGER NOT NULL DEFAULT 1", "told": "TEXT NOT NULL DEFAULT '{}'", "up": "TEXT NOT NULL DEFAULT ''",
    "live_at": "TEXT", "proof": "INTEGER", "was": "TEXT NOT NULL DEFAULT '{}'", "held": "INTEGER NOT NULL DEFAULT 0"}


@dataclass
class Edit:
    """A change to one of the user's repos; app/edits.py says what may happen when."""
    id: int
    grant_id: int
    card_id: int
    repo: str
    task: str
    big: int
    state: str  # waiting, working, review, write, writing, drop, dropping, dropped, done, failed, undo, undoing, undone
    summary: str
    tests: str
    note: str
    files: list[dict]
    diff: str
    tree: str  # the worktree of a large one
    created_at: str
    wish: str = ""  # what the user decided after it had stopped
    round: int = 0  # goes up each time it is taken up again

    @property
    def key(self) -> str:  # names its backup on the user's computer
        named = self.created_at + (f".{self.round}" if self.round else "")
        return f"{self.id}-{hashlib.sha256(named.encode()).hexdigest()[:8]}"


@dataclass
class Advanced:
    """One time of 高級模式 on a card; app/advanced.py says what may happen when."""
    id: int
    card_id: int
    state: str  # finding, choosing, proposed, waiting, working, confirm, write, writing, done, stopped, failed, undo, undoing, undone
    text: str  # the user's words that name the folders
    folders: list[str]
    wanted: list[str]  # proposed, not yet agreed to
    asked_at: str | None  # when it last asked the user
    asked_turn: int  # the question a yes would answer
    round: int
    heard: int  # the last typed message the agent was given
    summary: str
    tests: str
    note: str
    files: list[dict]
    diff: str
    created_at: str

    @property
    def key(self) -> str:  # names its backup on the user's computer
        return f"{self.id}-{hashlib.sha256(self.created_at.encode()).hexdigest()[:8]}"


@dataclass
class Lookup:
    """A fixed command on the user's computer that the agent may name."""
    name: str
    about: str
    command: str


@dataclass
class Grant:
    id: int
    card_id: int
    name: str  # empty: a wish that nothing on the list covers
    about: str
    command: str
    why: str
    scope: str  # personal: only this user's settings; framework: the program itself, for everyone
    created_at: str
    level: int  # of an improvement: how careful the agent suggests to be; 0: it did not say
    level_why: str


@dataclass
class ConfigChange:
    """A change to the user's own settings; app/userconfig.py says what may happen when."""
    id: int
    card_id: int
    changes: str  # JSON, as app/configrules.py reads it
    yes: int  # the user said yes to these very lines
    state: str
    note: str
    done_at: str
    created_at: str

    @property
    def key(self) -> str:
        return f"{self.id}-{hashlib.sha256((self.created_at + self.changes).encode()).hexdigest()[:8]}"


@dataclass
class Feedback:
    card_id: int
    kind: str
    note: str


WRITE_OUT = "同意："  # begins the message that an agreed wish for a personal setting leads to


CARD = ("id, title, status, reason, session_id, created_by, updated_at, tier, epoch, kind, parent,"
        " (SELECT substr(text, 1, 1000) FROM turns WHERE card_id=cards.id AND role='agent'"
        " ORDER BY turns.id DESC LIMIT 1) AS summary,"
        " COALESCE((SELECT 1 FROM edits WHERE card_id=cards.id AND state IN ('waiting','working','write','writing','drop','dropping','undo','undoing') LIMIT 1),"
        " (SELECT 1 FROM advanced WHERE card_id=cards.id AND state IN ('finding','waiting','working','write','writing','undo','undoing') LIMIT 1),"
        " (SELECT 1 FROM config_changes WHERE card_id=cards.id AND state IN ('waiting','writing','undo','undoing') LIMIT 1),"
        " (SELECT 1 FROM changes WHERE card_id=cards.id AND (state IN ('building','opening','keeping','undoing','dropping') OR state='live' AND untested!='') LIMIT 1),"
        " (SELECT MAX(state='processing' OR source!='schedule') FROM messages"
        " WHERE card_id=cards.id AND state!='done')) AS busy,"
        " (SELECT substr(text, 1, 80) FROM messages WHERE card_id=cards.id AND state='queued' AND source='schedule'"
        " ORDER BY id DESC LIMIT 1) AS reminder,"
        # an answer, a reminder or a failure is news; what the user did is not
        " status!='closed' AND MAX("
        "COALESCE((SELECT MAX(created_at) FROM turns WHERE card_id=cards.id AND role IN ('agent','schedule','external')), ''),"
        " COALESCE((SELECT MAX(created_at) FROM messages WHERE card_id=cards.id AND state='queued'"
        " AND source='schedule'), ''),"
        " CASE status WHEN 'failed' THEN updated_at ELSE '' END) > COALESCE(seen_at, '') AS unread")


def _card(row: sqlite3.Row) -> Card:
    text = re.sub(r"\]\([^)]*\)|^〔成品：.*〕$", "", row["summary"] or "", flags=re.M)
    text = text.replace("請在下面決定。", "")  # there is nothing below a line in a list
    text = " ".join(re.sub(r"[`*#>|\[\]]|^\s*[-+] |:?-{2,}:?", " ", text, flags=re.M).split())
    # taking the marks out leaves gaps beside Chinese punctuation
    text = re.sub(r" ?([，。、；：！？]) ?", r"\1", text)
    return Card(**{**dict(row), "summary": (row["reminder"] or row["reason"] or text)[:80]})


def first_line(text: str) -> str:
    return text.strip().split("\n")[0][:40] or "未命名"


def stamp(moment: datetime | None = None) -> str:
    # fixed width, one time zone: string order is time order
    return (moment or datetime.now(TZ)).astimezone(TZ).isoformat(timespec="microseconds")


class Store:
    def __init__(self, path: str):
        self.path = path
        self._images = Path(path).parent / "images"
        self._local = threading.local()
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            if "color" not in {row["name"] for row in db.execute("PRAGMA table_info(occurrences)")}:
                db.execute("ALTER TABLE occurrences ADD COLUMN color TEXT NOT NULL DEFAULT ''")
            if "started_at" not in {row["name"] for row in db.execute("PRAGMA table_info(messages)")}:
                db.execute("ALTER TABLE messages ADD COLUMN started_at TEXT")
            if "origin" not in {row["name"] for row in db.execute("PRAGMA table_info(messages)")}:
                db.execute("ALTER TABLE messages ADD COLUMN origin INTEGER")
            if "seen_at" not in {row["name"] for row in db.execute("PRAGMA table_info(cards)")}:
                db.execute("ALTER TABLE cards ADD COLUMN seen_at TEXT")
            if "cleared_at" not in {row["name"] for row in db.execute("PRAGMA table_info(cards)")}:
                # what spoke up until then is over: the user closed the card or stopped its schedule
                db.execute("ALTER TABLE cards ADD COLUMN cleared_at TEXT")
                db.execute("UPDATE cards SET cleared_at=updated_at WHERE status IN ('closed','idle')")
                db.execute("UPDATE cards SET cleared_at=? WHERE id IN (SELECT card_id FROM schedules"
                           " WHERE cron IS NOT NULL GROUP BY card_id HAVING MAX(enabled)=0)", (stamp(),))
            if "typed" not in {row["name"] for row in db.execute("PRAGMA table_info(messages)")}:
                db.execute("ALTER TABLE messages ADD COLUMN typed TEXT")  # what the user typed on the page, as typed
            columns = {row["name"] for row in db.execute("PRAGMA table_info(edits)")}
            for name, kind in (("wish", "TEXT NOT NULL DEFAULT ''"), ("round", "INTEGER NOT NULL DEFAULT 0")):
                if name not in columns:
                    db.execute(f"ALTER TABLE edits ADD COLUMN {name} {kind}")
            if "scope" not in {row["name"] for row in db.execute("PRAGMA table_info(grants)")}:
                db.execute("ALTER TABLE grants ADD COLUMN scope TEXT NOT NULL DEFAULT 'personal'")
            if "queries" not in {row["name"] for row in db.execute("PRAGMA table_info(grants)")}:
                db.execute("ALTER TABLE grants ADD COLUMN queries TEXT NOT NULL DEFAULT '[]'")
            if "level" not in {r[1] for r in db.execute("PRAGMA table_info(grants)")}:
                db.execute("ALTER TABLE grants ADD COLUMN level INTEGER NOT NULL DEFAULT 0")
                db.execute("ALTER TABLE grants ADD COLUMN level_why TEXT NOT NULL DEFAULT ''")
            if "turn_id" not in {row["name"] for row in db.execute("PRAGMA table_info(proposals)")}:
                db.execute("ALTER TABLE proposals ADD COLUMN turn_id INTEGER")
                db.execute("ALTER TABLE proposals ADD COLUMN replaces TEXT NOT NULL DEFAULT '[]'")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(changes)")}
            for name, kind in CHANGE_COLUMNS.items():
                if name not in columns:
                    db.execute(f'ALTER TABLE changes ADD COLUMN "{name}" {kind}')
            if "shown" not in columns:  # begun when there was one at a time: a finished one was on trial at once
                db.execute("UPDATE changes SET planned=1, shown=CASE WHEN slot IS NULL THEN '' ELSE commit_id END")
            old = "kind" not in {row["name"] for row in db.execute("PRAGMA table_info(cards)")}
            if old:
                db.execute("ALTER TABLE cards ADD COLUMN kind TEXT NOT NULL DEFAULT 'talk'")
                db.execute("ALTER TABLE cards ADD COLUMN parent INTEGER")
        if old:
            with self.transaction():
                self._to_own_cards()

    def _to_own_cards(self) -> None:
        """Once: what used to hang on a conversation gets a card of its own."""
        with self._db() as db:
            for s in self.schedules():
                db.execute("UPDATE schedules SET card_id=? WHERE id=?", (self.create_card(
                    first_line(s.text), "user", s.mode, s.card_id, "idle"), s.id))
            for g in self._grants("name='' AND command='' AND state IN ('pending','approved')"):
                own = self.create_card(first_line(g.about), "agent", "improve", g.card_id, "waiting")
                self.add_turn(own, "agent", "\n\n".join(filter(None, [g.about, g.why])))
                db.execute("UPDATE grants SET card_id=? WHERE id=?", (own, g.id))
                db.execute("UPDATE changes SET card_id=? WHERE grant_id=?", (own, g.id))
                if g.scope == "personal" and not self.requests(own):  # agreed to, but nobody said how
                    self._write_out(own, g.about)
            db.execute("UPDATE proposals SET card_id=(SELECT merged_into FROM cards WHERE id=card_id)"
                       " WHERE card_id IN (SELECT id FROM cards WHERE merged_into IS NOT NULL)")
            db.execute("UPDATE cards SET status='waiting' WHERE status='closed' AND merged_into IS NULL"
                       " AND id IN (SELECT card_id FROM proposals WHERE state='pending')")

    @contextmanager
    def _db(self):
        if getattr(self._local, "db", None):
            yield self._local.db
            return
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def transaction(self):
        """Every Store call made inside, in this thread, is saved together or not at all."""
        if getattr(self._local, "db", None):  # part of a larger one
            yield
            return
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._local.db = db
            try:
                yield
            finally:
                self._local.db = None

    # messages
    def add_message(self, source, text, dedupe_key=None, card_id=None, schedule_id=None, images=(),
                    origin=None, event=None, typed=None) -> int | None:
        """images: (kind, bytes) pairs. origin: the card whose agent wrote it.
        event: (source, key, status) of a message from another system."""
        with self._db() as db:
            cur = db.execute(
                "INSERT OR IGNORE INTO messages (source, text, dedupe_key, card_id, schedule_id, created_at, origin, typed)"
                " VALUES (?,?,?,?,?,?,?,?)",
                (source, text, dedupe_key, card_id, schedule_id, stamp(), origin, typed),
            )
            if not cur.rowcount:
                return None
            if event:
                db.execute("INSERT INTO events VALUES (?,?,?,?)", (cur.lastrowid, *event))
            for kind, data in images:
                id = db.execute("INSERT INTO images (message_id, kind, created_at) VALUES (?,?,?)",
                                (cur.lastrowid, kind, stamp())).lastrowid
                self._images.mkdir(exist_ok=True)
                (self._images / f"{id}.{kind}").write_bytes(data)
            # news on a card brings it back in sight now, not when the agent gets to it
            db.execute("UPDATE cards SET updated_at=?, reason=CASE status WHEN 'closed' THEN '' ELSE reason END,"
                       " status=CASE WHEN status IN ('closed','idle') THEN 'new' ELSE status END"
                       " WHERE id=? AND merged_into IS NULL", (stamp(), card_id))
            return cur.lastrowid

    def add_typed(self, card_id: int, text: str) -> None:
        """What the user typed that no agent has to answer: it goes straight into the conversation."""
        turn = self.add_turn(card_id, "user", text)
        with self._db() as db:
            db.execute("INSERT INTO messages (source, text, card_id, state, turn_id, created_at, typed)"
                       " VALUES ('user',?,?,'done',?,?,?)", (text, card_id, turn, stamp(), text))
            db.execute("UPDATE cards SET status=CASE status WHEN 'closed' THEN 'waiting' ELSE status END, updated_at=?"
                       " WHERE id=?", (stamp(), card_id))

    def typed(self, card_id: int) -> list[tuple[int, str]]:
        """Only the user's own words on this card, oldest first."""
        with self._db() as db:
            return [(r[0], r[1]) for r in db.execute(
                "SELECT id, typed FROM messages WHERE card_id=? AND source='user' AND typed IS NOT NULL ORDER BY id",
                (card_id,)).fetchall()]

    def add_advanced(self, card_id: int, text: str) -> None:
        with self._db() as db:  # minutes: there is no time limit now, but the column of earlier databases wants a value
            db.execute("INSERT INTO advanced (card_id, text, minutes, created_at) VALUES (?,?,0,?)",
                       (card_id, text, stamp()))

    def advanced(self, where: str = "1", *values) -> list[Advanced]:
        names = ",".join(Advanced.__dataclass_fields__)
        with self._db() as db:
            rows = db.execute(f"SELECT {names} FROM advanced WHERE {where} ORDER BY id", values).fetchall()
        lists = ("folders", "wanted", "files")
        return [Advanced(**{**dict(r), **{n: json.loads(r[n]) for n in lists}}) for r in rows]

    def set_advanced(self, id: int, **values) -> None:
        values = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, list) else v for k, v in values.items()}
        with self._db() as db:
            db.execute(f"UPDATE advanced SET {','.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), id))

    def claim_message(self, now: datetime) -> Message | None:
        with self._db() as db:
            row = db.execute(
                "UPDATE messages SET state='processing', started_at=? WHERE id = ("
                " SELECT id FROM messages WHERE state='queued'"
                " AND (not_before IS NULL OR not_before <= ?)"
                " ORDER BY CASE source WHEN 'user' THEN 0 WHEN 'agent' THEN 2 ELSE 1 END, id LIMIT 1)"
                " RETURNING id, source, text, card_id, attempts",
                (stamp(now), stamp(now)),
            ).fetchone()
            return Message(**row) if row else None

    def attach_message(self, id: int, card_id: int) -> None:
        """Put the message on a card and show it as a turn there, once however often it is retried."""
        at = stamp()
        with self._db() as db:
            row = db.execute("SELECT source, text, turn_id FROM messages WHERE id=?", (id,)).fetchone()
            turn_id = row["turn_id"]
            if turn_id is None:
                turn_id = db.execute(
                    "INSERT INTO turns (card_id, role, text, created_at) VALUES (?,?,?,?)",
                    (card_id, row["source"], row["text"], at),
                ).lastrowid
                db.execute("UPDATE cards SET updated_at=? WHERE id=?", (at, card_id))
            db.execute("UPDATE messages SET card_id=?, turn_id=? WHERE id=?", (card_id, turn_id, id))
            # where the next message about the same thing goes
            db.execute("INSERT OR REPLACE INTO threads SELECT source, key, ? FROM events WHERE message_id=?", (card_id, id))

    # messages from other systems
    def event(self, message_id: int) -> tuple[str, str, str] | None:
        with self._db() as db:
            row = db.execute("SELECT source, key, status FROM events WHERE message_id=?", (message_id,)).fetchone()
        return tuple(row) if row else None

    def thread(self, source: str, key: str) -> int | None:
        with self._db() as db:
            row = db.execute("SELECT card_id FROM threads WHERE source=? AND key=?", (source, key)).fetchone()
        return row[0] if row else None

    def waiting_events(self, source: str, key: str, after: int = 0) -> int:
        """Failures of this that are still to be handled, later than that message."""
        with self._db() as db:
            return db.execute(
                "SELECT COUNT(*) FROM events JOIN messages ON messages.id=message_id WHERE events.source=? AND key=?"
                " AND status='firing' AND state!='done' AND messages.id>?", (source, key, after)).fetchone()[0]

    def waiting_on(self, card_id: int, but: int) -> bool:
        with self._db() as db:
            return db.execute("SELECT 1 FROM messages WHERE card_id=? AND state!='done' AND id!=?",
                              (card_id, but)).fetchone() is not None

    def source(self, name: str) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM sources WHERE name=?", (name,)).fetchone()
        if not row:
            return None
        return dict(row) | {"preview": json.loads(row["preview"]), "excluded": json.loads(row["excluded"])}

    def save_source(self, name: str, **fields) -> None:
        with self.transaction(), self._db() as db:
            db.execute("INSERT OR IGNORE INTO sources (name) VALUES (?)", (name,))
            for key, value in fields.items():  # names come from our own code
                if isinstance(value, list):
                    value = json.dumps(value, ensure_ascii=False)
                db.execute(f"UPDATE sources SET {key}=? WHERE name=?", (value, name))

    # events of a calendar source; app/events.py says what happens to them
    def series(self, source: str, event_id: str) -> int:
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO series (source, event_id) VALUES (?,?)", (source, event_id))
            return db.execute("SELECT id FROM series WHERE source=? AND event_id=?", (source, event_id)).fetchone()[0]

    def set_series(self, id: int, **values) -> None:
        with self._db() as db:  # names come from our own code
            db.execute(f"UPDATE series SET {','.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), id))

    def occurrences(self, where: str = "1", *values) -> list[Occurrence]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM (SELECT o.id, series_id, original, start, all_day, title, location, note, gone, opened,"
                " source, event_id, repeats, wanted, lead, color FROM occurrences o JOIN series s ON s.id=series_id)"
                f" WHERE {where} ORDER BY start, id", values).fetchall()
        return [Occurrence(**r) for r in rows]

    def add_occurrence(self, series_id: int, **values) -> None:
        names = ["series_id", *values]
        with self._db() as db:
            db.execute(f"INSERT INTO occurrences ({','.join(names)}) VALUES ({','.join('?' * len(names))})",
                       (series_id, *values.values()))

    def set_occurrence(self, id: int, **values) -> None:
        with self._db() as db:
            db.execute(f"UPDATE occurrences SET {','.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), id))

    def source_label(self, name: str) -> str:
        """What the user calls a source, as their computer said it; empty: it did not."""
        with self._db() as db:
            row = db.execute("SELECT value FROM looks WHERE name=?", (f"label:{name}",)).fetchone()
        return row[0] if row else ""

    def set_source_label(self, name: str, label: str) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO looks VALUES (?, ?)", (f"label:{name}", label))

    def noted(self, name: str):
        """Something small kept under a name; None: nothing."""
        with self._db() as db:
            row = db.execute("SELECT value FROM looks WHERE name=?", (name,)).fetchone()
        return json.loads(row[0]) if row else None

    def note(self, name: str, value) -> None:
        with self._db() as db:
            if value is None:
                db.execute("DELETE FROM looks WHERE name=?", (name,))
            else:
                db.execute("INSERT OR REPLACE INTO looks VALUES (?, ?)", (name, json.dumps(value, ensure_ascii=False)))

    def set_root(self, root: str) -> None:
        """Where the workbench is on the user's computer, for the line to run there."""
        if root and root != self.root():
            with self._db() as db:
                db.execute("INSERT OR REPLACE INTO looks VALUES ('root', ?)", (root,))

    def root(self) -> str:
        with self._db() as db:
            row = db.execute("SELECT value FROM looks WHERE name='root'").fetchone()
        return row[0] if row else ""

    def message_card(self, id: int) -> int | None:
        with self._db() as db:
            return db.execute("SELECT card_id FROM messages WHERE id=?", (id,)).fetchone()[0]

    def message_turn(self, id: int) -> int | None:
        with self._db() as db:
            return db.execute("SELECT turn_id FROM messages WHERE id=?", (id,)).fetchone()[0]

    def message_origin(self, id: int) -> int | None:
        with self._db() as db:
            return db.execute("SELECT origin FROM messages WHERE id=?", (id,)).fetchone()[0]

    def agent_messages_on(self, day: date) -> int:
        with self._db() as db:
            return db.execute(
                "SELECT COUNT(*) FROM messages WHERE source='agent' AND substr(created_at,1,10)=?",
                (day.isoformat(),),
            ).fetchone()[0]

    def finish_message(self, id: int, card_id: int | None) -> None:
        with self._db() as db:
            db.execute("UPDATE messages SET state='done', card_id=? WHERE id=?", (card_id, id))

    def retry_message(self, id: int, not_before: datetime, failed: bool = False) -> None:
        with self._db() as db:
            db.execute(
                "UPDATE messages SET state='queued', not_before=?, attempts=attempts+? WHERE id=?",
                (stamp(not_before), int(failed), id),
            )

    def wake(self) -> None:
        """What waited for the usage limit goes on at once."""
        with self._db() as db:
            db.execute("UPDATE messages SET not_before=NULL WHERE state='queued'")
            db.execute("UPDATE changes SET not_before=NULL WHERE state='building'")

    def running_since(self, card_id: int) -> str | None:
        with self._db() as db:
            row = db.execute("SELECT started_at FROM messages WHERE card_id=? AND state='processing'"
                             " ORDER BY id LIMIT 1", (card_id,)).fetchone()
        return row[0] if row else None

    def conversations(self, now: datetime) -> str:
        """busy: one is being answered or could be. limited: one waits for the usage limit or the computer."""
        with self._db() as db:
            row = db.execute("SELECT MAX(state='processing' OR COALESCE(not_before, '') <= ?) FROM messages"
                             " WHERE state!='done'", (stamp(now),)).fetchone()
        return {None: "", 1: "busy", 0: "limited"}[row[0]]

    def recover(self) -> int:
        with self._db() as db:
            return db.execute(
                "UPDATE messages SET state='queued' WHERE state='processing'"
            ).rowcount

    # cards
    def create_card(self, title: str, created_by: str, kind: str = "talk", parent: int | None = None,
                    status: str = "new") -> int:
        at = stamp()
        with self._db() as db:
            return db.execute(
                "INSERT INTO cards (title, created_by, created_at, updated_at, kind, parent, status) VALUES (?,?,?,?,?,?,?)",
                (title, created_by, at, at, kind, parent, status),
            ).lastrowid

    def turn_into(self, id: int, kind: str, title: str) -> None:
        with self._db() as db:
            db.execute("UPDATE cards SET kind=?, title=? WHERE id=?", (kind, title, id))

    def children(self, id: int) -> list[Card]:
        """Reminders, tracking and improvements that came out of this card."""
        with self._db() as db:
            return [_card(r) for r in db.execute(f"SELECT {CARD} FROM cards WHERE parent=? ORDER BY id", (id,)).fetchall()]

    def get_card(self, id: int) -> Card:
        with self._db() as db:
            row = db.execute(
                f"SELECT {CARD} FROM cards WHERE id=?",
                (id,),
            ).fetchone()
        if row is None:
            raise KeyError(id)
        return _card(row)

    def make_improvement(self, id: int) -> None:
        with self._db() as db:
            db.execute("UPDATE cards SET kind='improve' WHERE id=? AND kind='talk'", (id,))

    def set_status(self, id: int, status: str, actor: str, reason: str = "") -> None:
        """actor is user, system or agent. Only the user closes; agents leave closed cards alone."""
        if status not in STATUSES:
            raise ValueError(status)
        if status == "closed" and actor != "user":
            raise PermissionError("only the user can close a card")
        with self._db() as db:
            changed = db.execute(
                "UPDATE cards SET status=?, reason=?, updated_at=?,"
                " merged_into=CASE WHEN ?='closed' THEN merged_into END"
                " WHERE id=? AND (?!='agent' OR status!='closed')",
                (status, reason, stamp(), status, id, actor),
            ).rowcount
            if changed and status == "closed":  # a reminder the user has seen needs no agent any more
                db.execute("UPDATE cards SET cleared_at=? WHERE id=?", (stamp(), id))
                seen = "card_id=? AND state='queued' AND source='schedule'"
                db.execute("INSERT INTO turns (card_id, role, text, created_at) SELECT card_id, source, text, created_at"
                           f" FROM messages WHERE {seen} AND turn_id IS NULL ORDER BY id", (id,))
                db.execute(f"UPDATE messages SET state='done' WHERE {seen}", (id,))
                for table in ("grants", "proposals"):  # questions left open are answered by that
                    db.execute(f"UPDATE {table} SET state='dropped' WHERE card_id=? AND state='pending'", (id,))
        if not changed:
            self.get_card(id)  # KeyError if there is no such card
            raise PermissionError("card is closed")

    def see(self, id: int) -> None:
        """The user is looking at it now."""
        if self.get_card(id).unread:  # an open page asks every few seconds: write only when it matters
            with self._db() as db:
                db.execute("UPDATE cards SET seen_at=? WHERE id=?", (stamp(), id))

    def set_session(self, id: int, session_id: str | None, epoch: int | None = None) -> None:
        """With epoch: only if no merge or split has changed the card since it was read."""
        with self._db() as db:
            db.execute("UPDATE cards SET session_id=? WHERE id=? AND (? IS NULL OR epoch=?)",
                       (session_id, id, epoch, epoch))

    def follow_merge(self, id: int) -> int:
        with self._db() as db:
            while True:
                row = db.execute("SELECT merged_into FROM cards WHERE id=? AND status='closed'",
                                 (id,)).fetchone()
                if row is None or row[0] is None:
                    return id
                id = row[0]

    def grouped_cards(self) -> list[tuple[str, list[Card]]]:
        cards = self.open_cards(limit=-1)  # newest first
        # what is due now, what went wrong, answers, and last what only needs closing
        cards.sort(key=lambda c: 0 if c.reminder else {"失敗": 1, "": 2, "可關閉": 3}[c.mark])
        return [(name, [c for c in cards if c.state == name]) for name in (YOURS, WORKING)] + [(TODAY, self.closed_today())]

    def open_cards(self, limit: int = 50) -> list[Card]:
        with self._db() as db:
            rows = db.execute(
                f"SELECT {CARD} FROM cards"
                " WHERE status != 'closed' ORDER BY updated_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_card(r) for r in rows]

    def topics(self) -> list[Card]:
        """Where a new message may belong: every card there is, closed and merged ones too, newest first.

        Only what names a card is read. A merged one leads to where it went (follow_merge).
        """
        with self._db() as db:
            rows = db.execute("SELECT id, title, status, reason, session_id, created_by, updated_at FROM cards"
                              " ORDER BY updated_at DESC, id DESC").fetchall()
        return [Card(**r) for r in rows]

    def closed_today(self) -> list[Card]:
        with self._db() as db:
            rows = db.execute(f"SELECT {CARD} FROM cards WHERE status = 'closed' AND merged_into IS NULL"
                              " AND substr(updated_at, 1, 10) = ? ORDER BY updated_at DESC, id DESC", (stamp()[:10],)).fetchall()
        return [_card(r) for r in rows]

    def search_cards(self, words: list[str], exclude: int, limit: int = 10) -> list[tuple[Card, str]]:
        """Cards with these words in the title or the conversation, the best first, each with a piece of it."""
        hits: dict[int, list] = {}
        with self._db() as db:
            for word in {w.strip().lower() for w in words if w.strip()}:
                like = "%" + re.sub(r"([%_\\])", r"\\\1", word) + "%"
                titled = {r[0] for r in db.execute(
                    "SELECT id FROM cards WHERE title LIKE ? ESCAPE '\\'", (like,))}
                said = dict(db.execute("SELECT card_id, text FROM turns WHERE text LIKE ? ESCAPE '\\' ORDER BY id", (like,)).fetchall())
                for id in titled | said.keys():
                    entry = hits.setdefault(id, [0, ""])
                    entry[0] += 3 * (id in titled) + (id in said)
                    if id in said and not entry[1]:
                        text = " ".join(said[id].split())
                        at = max(text.lower().find(word) - 40, 0)
                        entry[1] = text[at: at + 120]
            merged = {r[0] for r in db.execute("SELECT id FROM cards WHERE merged_into IS NOT NULL")}
        found = [(points, self.get_card(id), piece) for id, (points, piece) in hits.items() if id != exclude and id not in merged]
        found.sort(key=lambda f: (f[0], f[1].updated_at), reverse=True)
        return [(card, piece or card.summary) for _, card, piece in found[:limit]]

    def came_due(self) -> list[tuple[Card, str]]:
        """Open reminder and tracking cards that have spoken up, each with the last time it did.

        The time is when it came due, not when the agent got to it. What was closed or stopped since is over.
        """
        with self._db() as db:
            rows = db.execute(
                "SELECT card_id, MAX(at) FROM ("
                "SELECT card_id, created_at AS at FROM turns WHERE role='schedule'"
                " AND id NOT IN (SELECT turn_id FROM messages WHERE turn_id IS NOT NULL) UNION ALL"
                " SELECT card_id, created_at FROM messages WHERE source='schedule')"
                " JOIN cards ON cards.id=card_id WHERE kind IN ('remind','track')"
                " AND status NOT IN ('closed','idle') AND at > COALESCE(cleared_at, '') GROUP BY card_id").fetchall()
        return [(self.get_card(id), at) for id, at in rows]

    def inbox(self) -> list[str]:
        """What has no card yet."""
        with self._db() as db:
            return [r[0] for r in db.execute(
                "SELECT text FROM messages WHERE state != 'done' AND card_id IS NULL ORDER BY id")]

    def pending(self, card_id: int | None = None) -> list[str]:
        """Texts waiting for the worker that are not shown as turns yet."""
        with self._db() as db:
            rows = db.execute(
                "SELECT text FROM messages WHERE state != 'done' AND turn_id IS NULL"
                " AND card_id IS ? ORDER BY id",
                (card_id,),
            ).fetchall()
        return [r[0] for r in rows]

    def agent_cards_on(self, day: date) -> int:
        with self._db() as db:
            return db.execute(
                "SELECT COUNT(*) FROM cards WHERE created_by='agent' AND substr(created_at,1,10)=?",
                (day.isoformat(),),
            ).fetchone()[0]

    # turns
    def add_turn(self, card_id: int, role: str, text: str) -> int:
        at = stamp()
        with self._db() as db:
            db.execute("UPDATE cards SET updated_at=? WHERE id=?", (at, card_id))
            return db.execute(
                "INSERT INTO turns (card_id, role, text, created_at) VALUES (?,?,?,?)",
                (card_id, role, text, at),
            ).lastrowid

    def set_turn(self, id: int, text: str) -> None:
        """Only for what tells how far something is: it is not news again."""
        with self._db() as db:
            db.execute("UPDATE turns SET text=? WHERE id=?", (text, id))

    def turns(self, card_id: int) -> list[Turn]:
        with self._db() as db:
            rows = db.execute(
                "SELECT id, card_id, role, text, created_at FROM turns WHERE card_id=? ORDER BY id",
                (card_id,),
            ).fetchall()
        return [Turn(**r) for r in rows]

    # what the agent asks the user to decide, each with answers to pick from
    def add_asks(self, turn_id: int, questions: list[dict]) -> None:
        """All that is open as of this turn, also when that is nothing."""
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO asks VALUES (?,?)", (turn_id, json.dumps({"open": questions}, ensure_ascii=False)))

    def replaced(self, card_id: int) -> set[int]:
        """Stopped changes to a repo that the card has since taken up another way: nothing is left to decide there."""
        stopped = self.edits("card_id=? AND state='failed'", card_id)
        if not stopped:
            return set()
        later = self.edits("card_id=?", card_id)
        asked = [r for r in self.requests(card_id) if r.scope.startswith("edit")]
        high = self.advanced("card_id=? AND round>0 AND state IN"
                             " ('waiting','working','confirm','write','writing','done')", card_id)
        return {e.id for e in stopped
                if any(x.repo == e.repo and x.id > e.id for x in later)
                or any(r.name == e.repo and r.created_at > e.created_at for r in asked)
                or any(a.created_at > e.created_at and e.repo in (Path(f).name for f in a.folders) for a in high)}

    def _last_asks(self, card_id: int, older_ends_at: str) -> tuple[int, list[dict]]:
        # a list, not {"open": ...}: from before questions were carried on, when any reply put them away
        replaced = self.replaced(card_id)
        with self._db() as db:
            row = db.execute("SELECT turn_id, questions, turns.card_id FROM asks JOIN turns ON turns.id=turn_id"
                             " WHERE card_id=? ORDER BY turn_id DESC LIMIT 1", (card_id,)).fetchone()
            if not row:
                return 0, []
            found = json.loads(row[1])
            if isinstance(found, dict):
                found = found["open"]
            elif db.execute(f"SELECT 1 FROM turns WHERE card_id=? AND id>? AND {older_ends_at}", (card_id, row[0])).fetchone():
                return 0, []
            # what a change stopped for is open only as long as it has stopped
            owners = {r[0]: (r[1], json.loads(r[2] or "{}")) for r in db.execute(
                "SELECT id, state, told FROM changes WHERE card_id=?", (card_id,))}
            stopped = {id for q in found if (id := q.get("change")) in owners and owners[id][0] in DECIDABLE[q.get("kind")]
                       and ("turn" not in q or owners[id][1].get("open") == q["turn"])}
            edits = {r[0] for r in db.execute("SELECT id FROM edits WHERE card_id=? AND state='failed'", (card_id,))} - replaced
            found = [q for q in found if (not q.get("change") or q["change"] in stopped)
                     and (not q.get("edit") or q["edit"] in edits)]
        return (row[0], found) if found else (0, [])

    def open_asks(self, card_id: int) -> list[dict]:
        """For the next reply: what has not been settled."""
        return self._last_asks(card_id, "role='agent'")[1]

    def asks(self, card_id: int) -> tuple[int, list[dict]]:
        """The questions to show: none while the agent has something of this card to answer."""
        with self._db() as db:
            if db.execute("SELECT 1 FROM messages WHERE card_id=? AND state!='done'", (card_id,)).fetchone():
                return 0, []
        return self._last_asks(card_id, "role!='agent'")

    def link(self, turn_id: int, card_id: int, how: str) -> None:
        """how: used (what is in that card was read for this turn) or choose (the user may pick it)."""
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO links VALUES (?,?,?)", (turn_id, card_id, how))

    def links(self, card_id: int) -> list[tuple[int, str, Card]]:
        with self._db() as db:
            rows = db.execute("SELECT turn_id, how, links.card_id FROM links JOIN turns ON turns.id = turn_id"
                              " WHERE turns.card_id=? ORDER BY links.rowid", (card_id,)).fetchall()
        return [(turn, how, self.get_card(self.follow_merge(id))) for turn, how, id in rows]

    # artifacts
    def add_artifact(self, turn_id: int, new) -> int:
        with self._db() as db:
            return db.execute(
                "INSERT INTO artifacts (turn_id, kind, title, body, repo, path, created_at) VALUES (?,?,?,?,?,?,?)",
                (turn_id, new.kind, new.title, new.body, new.repo, new.path, stamp())).lastrowid

    def set_artifact(self, id: int, body: str) -> None:
        with self._db() as db:
            db.execute("UPDATE artifacts SET body=? WHERE id=?", (body, id))

    def artifacts(self, card_id: int) -> list[Artifact]:
        with self._db() as db:
            rows = db.execute("SELECT artifacts.* FROM artifacts JOIN turns ON turns.id = turn_id"
                              " WHERE card_id=? ORDER BY artifacts.id", (card_id,)).fetchall()
        return [Artifact(**r) for r in rows]

    def artifact(self, id: int) -> Artifact:
        with self._db() as db:
            row = db.execute("SELECT * FROM artifacts WHERE id=?", (id,)).fetchone()
        if row is None:
            raise KeyError(id)
        return Artifact(**row)

    # pictures
    def images(self, card_id: int) -> list[Image]:
        with self._db() as db:
            rows = db.execute(
                "SELECT images.id, messages.turn_id, kind, gone FROM images JOIN messages ON messages.id = message_id"
                " LEFT JOIN turns ON turns.id = messages.turn_id"
                " WHERE COALESCE(turns.card_id, messages.card_id)=? ORDER BY images.id", (card_id,)).fetchall()
        return [Image(**r) for r in rows]

    def image_file(self, id: int) -> Path | None:
        with self._db() as db:
            row = db.execute("SELECT kind FROM images WHERE id=? AND gone=0", (id,)).fetchone()
        path = self._images / f"{id}.{row[0]}" if row else None
        return path if path and path.is_file() else None

    def drop_images(self, before: datetime) -> int:
        """Delete older pictures, and let their cards start a new session: the old one remembers them."""
        with self._db() as db:
            old = db.execute("SELECT images.id, kind, COALESCE(turns.card_id, messages.card_id) FROM images"
                             " JOIN messages ON messages.id = message_id LEFT JOIN turns ON turns.id = messages.turn_id"
                             " WHERE gone=0 AND images.created_at < ?", (stamp(before),)).fetchall()
            for id, kind, card_id in old:
                (self._images / f"{id}.{kind}").unlink(missing_ok=True)
                db.execute("UPDATE images SET gone=1 WHERE id=?", (id,))
                db.execute("UPDATE cards SET session_id=NULL, epoch=epoch+1 WHERE id=?", (card_id,))
        return len(old)

    def turn_card(self, turn_id: int) -> int:
        with self._db() as db:
            return db.execute("SELECT card_id FROM turns WHERE id=?", (turn_id,)).fetchone()[0]

    # user corrections
    def merge(self, src: int, dst: int) -> None:
        if src == dst:
            raise ValueError("cannot merge a card into itself")
        title = self.get_card(src).title
        if self.get_card(src).kind != "talk" or self.get_card(dst).kind != "talk":
            raise ValueError("提醒、追蹤、優化卡不能併卡")
        at = stamp()
        with self._db() as db:
            db.execute("UPDATE turns SET card_id=? WHERE card_id=?", (dst, src))
            db.execute("UPDATE schedules SET card_id=? WHERE card_id=?", (dst, src))
            db.execute("UPDATE messages SET card_id=? WHERE card_id=?", (dst, src))
            db.execute("UPDATE grants SET card_id=? WHERE card_id=?", (dst, src))
            db.execute("UPDATE changes SET card_id=? WHERE card_id=?", (dst, src))
            db.execute("UPDATE edits SET card_id=? WHERE card_id=?", (dst, src))
            db.execute("UPDATE advanced SET card_id=? WHERE card_id=?", (dst, src))
            db.execute("UPDATE config_changes SET card_id=? WHERE card_id=?", (dst, src))
            db.execute("UPDATE proposals SET card_id=? WHERE card_id=?", (dst, src))
            db.execute("UPDATE cards SET parent=? WHERE parent=?", (dst, src))
            db.execute("UPDATE cards SET session_id=NULL, epoch=epoch+1, updated_at=? WHERE id IN (?,?)", (at, src, dst))
            db.execute("UPDATE cards SET status='closed', reason=?, merged_into=? WHERE id=?",
                       (f"併入 #{dst}", dst, src))
            self._insert_feedback(db, dst, "merge", f"#{src} {title}")

    def split(self, card_id: int, turn_ids: list[int], title: str) -> int:
        if self.get_card(card_id).kind != "talk":
            raise ValueError("提醒、追蹤、優化卡不能拆卡")
        owned = {t.id for t in self.turns(card_id)}
        if not turn_ids or not set(turn_ids) <= owned:
            raise ValueError("turns must belong to the card")
        with self.transaction(), self._db() as db:
            new = self.create_card(title, "user")
            db.executemany("UPDATE turns SET card_id=? WHERE id=?", [(new, t) for t in turn_ids])
            db.execute("UPDATE cards SET session_id=NULL, epoch=epoch+1, updated_at=? WHERE id=?",
                       (stamp(), card_id))
            self._insert_feedback(db, card_id, "split", f"#{new} {title}")
        return new

    def _insert_feedback(self, db, card_id, kind, note):
        db.execute(
            "INSERT INTO feedback (card_id, kind, note, created_at) VALUES (?,?,?,?)",
            (card_id, kind, note, stamp()),
        )

    def feedback(self, card_id: int) -> list[Feedback]:
        with self._db() as db:
            rows = db.execute(
                "SELECT card_id, kind, note FROM feedback WHERE card_id=? ORDER BY id", (card_id,)
            ).fetchall()
        return [Feedback(**r) for r in rows]

    # reminders and tracking
    def add_schedule(self, mode, text, cron=None, at=None, card_id=None, now=None, parent=None, title="") -> int:
        """Without card_id it gets a card of its own, out of sight until its time."""
        if mode not in ("remind", "track"):
            raise ValueError("mode must be remind or track")
        if bool(cron) == bool(at):
            raise ValueError("give either a cron expression or a time")
        if cron:
            if len(cron.split()) != 5 or not croniter.is_valid(cron):
                raise ValueError("invalid cron expression")
            runs = croniter(cron, (now or datetime.now(TZ)).astimezone(TZ))
            at, following = runs.get_next(datetime), runs.get_next(datetime)
            if following - at < SHORTEST:
                raise ValueError("too often")
        if card_id is None:
            card_id = self.create_card(title or first_line(text), "user", mode, parent, "idle")
        with self._db() as db:
            return db.execute(
                "INSERT INTO schedules (card_id, mode, cron, text, next_run) VALUES (?,?,?,?,?)",
                (card_id, mode, cron, text, stamp(at)),
            ).lastrowid

    def schedules(self, due: datetime | None = None) -> list[Schedule]:
        with self._db() as db:
            rows = db.execute(
                "SELECT id, card_id, mode, cron, text, next_run FROM schedules"
                " WHERE enabled=1 AND (? IS NULL OR next_run <= ?) ORDER BY next_run",
                (stamp(due) if due else None,) * 2,
            ).fetchall()
        return [Schedule(**r) for r in rows]

    def move_schedule(self, id: int, expected: str, next_run: datetime | None) -> bool:
        """Advance (None disables). False when someone else already took this run."""
        with self._db() as db:
            return bool(db.execute(
                "UPDATE schedules SET next_run=COALESCE(?, next_run), enabled=?"
                " WHERE id=? AND next_run=? AND enabled=1",
                (stamp(next_run) if next_run else None, int(next_run is not None), id, expected),
            ).rowcount)

    def count_failure(self, id: int) -> int:
        with self._db() as db:
            return db.execute("UPDATE schedules SET failures=failures+1 WHERE id=? RETURNING failures",
                              (id,)).fetchone()[0]

    def clear_failures(self, id: int) -> None:
        with self._db() as db:
            db.execute("UPDATE schedules SET failures=0 WHERE id=?", (id,))

    def disable_schedule(self, id: int) -> None:
        with self._db() as db:
            db.execute("UPDATE schedules SET enabled=0 WHERE id=?", (id,))
            db.execute("UPDATE cards SET cleared_at=? WHERE id=(SELECT card_id FROM schedules WHERE id=?)", (stamp(), id))
            db.execute("UPDATE cards SET status='closed', updated_at=? WHERE status='idle'"
                       " AND id=(SELECT card_id FROM schedules WHERE id=?)", (stamp(), id))

    def rest(self, card_id: int) -> None:
        """Its schedule goes on after all: out of sight until then."""
        with self._db() as db:
            db.execute("UPDATE cards SET status='idle', reason='' WHERE id=? AND status='closed'", (card_id,))

    def add_check(self, schedule_id: int, text: str) -> None:
        with self._db() as db:
            db.execute("INSERT INTO checks (schedule_id, text, created_at) VALUES (?,?,?)",
                       (schedule_id, text, stamp()))

    def keep_checks(self, id: int, card_id: int) -> None:
        """A tracking at another time still knows what it saw last."""
        with self._db() as db:
            db.execute("UPDATE checks SET schedule_id=? WHERE schedule_id IN (SELECT id FROM schedules WHERE card_id=?)", (id, card_id))

    def checks(self, schedule_id: int, limit: int = 10) -> list[str]:
        with self._db() as db:
            rows = db.execute("SELECT text FROM checks WHERE schedule_id=? ORDER BY id DESC LIMIT ?",
                              (schedule_id, limit)).fetchall()
        return [r[0] for r in rows]

    # memory: pending only until it is written into the notes
    def add_proposal(self, card_id: int | None, text: str, turn_id: int | None = None, replaces: list[str] = ()) -> int:
        with self._db() as db:
            return db.execute("INSERT INTO proposals (card_id, text, created_at, turn_id, replaces) VALUES (?,?,?,?,?)",
                              (card_id, text, stamp(), turn_id, json.dumps(list(replaces), ensure_ascii=False))).lastrowid

    def proposals(self, state: str = "pending") -> list[Proposal]:
        with self._db() as db:
            rows = db.execute("SELECT id, card_id, text, created_at, turn_id, replaces FROM proposals"
                              " WHERE state=? ORDER BY id", (state,)).fetchall()
        return [Proposal(**r) for r in rows]

    def place_proposal(self, id: int, turn_id: int) -> None:
        with self._db() as db:
            db.execute("UPDATE proposals SET turn_id=? WHERE id=?", (turn_id, id))

    def forget_proposals(self, text: str) -> None:
        """No conversation says any more that it is remembered."""
        with self._db() as db:
            for p in self.proposals("approved"):
                if " ".join(p.text.split()) == text:
                    db.execute("UPDATE proposals SET state='forgotten' WHERE id=?", (p.id,))

    def settle_proposal(self, id: int, state: str) -> str | None:
        """Move a pending proposal to state and return its text; None if it was already settled."""
        with self._db() as db:
            row = db.execute("UPDATE proposals SET state=? WHERE id=? AND state='pending' RETURNING text",
                             (state, id)).fetchone()
        return row[0] if row else None

    # what the user's computer may do for the agent
    # grants: improvements (no command), commands to run one time (scope "once", name is the repo), and rules to
    # add to allow (scope "permit", command is the rule).
    # state: pending; approved; ran; done; rejected; revoked; dropped (the card was closed first)
    # how the user's own screen looks, for the pictures of what is to be tried
    def theme(self) -> str:
        with self._db() as db:
            row = db.execute("SELECT value FROM looks WHERE name='theme'").fetchone()
        return row[0] if row else "light"

    def set_theme(self, theme: str) -> None:
        if theme in ("dark", "light") and theme != self.theme():
            with self._db() as db:
                db.execute("INSERT OR REPLACE INTO looks VALUES ('theme', ?)", (theme,))

    def set_lookups(self, offered) -> None:
        """The list as the user's computer has it now."""
        rows = [tuple(x[k][:500] for k in ("name", "about", "command")) for x in offered if isinstance(x, dict)
                and all(isinstance(x.get(k), str) and x[k] for k in ("name", "about", "command"))]
        with self.transaction(), self._db() as db:
            if {tuple(r) for r in db.execute("SELECT name, about, command FROM lookups")} == set(rows):
                return
            db.execute("DELETE FROM lookups")
            db.executemany("INSERT OR IGNORE INTO lookups VALUES (?,?,?)", rows)

    def lookups(self) -> list[Lookup]:
        with self._db() as db:
            rows = db.execute(
                "SELECT name, about, command FROM lookups ORDER BY name").fetchall()
        return [Lookup(**r) for r in rows]

    def set_rules(self, rules) -> None:
        """Which commands may run, as the user's Claude Code settings say now."""
        rules = rules if isinstance(rules, dict) else {}
        kept = {kind: [x[:500] for x in rules.get(kind) or [] if isinstance(x, str) and x.startswith("Bash")][:300]
                for kind in KINDS}
        if kept != self.rules():
            with self._db() as db:
                db.execute("INSERT OR REPLACE INTO looks VALUES ('rules', ?)", (json.dumps(kept, ensure_ascii=False),))

    def rules(self) -> dict[str, list[str]]:
        with self._db() as db:
            row = db.execute("SELECT value FROM looks WHERE name='rules'").fetchone()
        return json.loads(row[0]) if row else {kind: [] for kind in KINDS}

    def agreed_runs(self, card_id: int) -> list[Grant]:
        """Commands and rules the user said yes to that have not been run or written yet."""
        return self._grants("card_id=? AND scope IN ('once','permit') AND state='approved'", card_id)

    def runs_done(self, ran: dict) -> None:
        with self._db() as db:
            db.executemany("UPDATE grants SET state='ran' WHERE id=? AND scope IN ('once','permit')",
                           [(x["yes"],) for x in ran.values() if isinstance(x, dict) and "yes" in x])

    def add_request(self, card_id: int, about: str, why: str, name: str = "", command: str = "",
                    scope: str = "personal", level: int = 0, level_why: str = "") -> None:
        """scope "once": a command, to run one time if the user agrees."""
        with self.transaction(), self._db() as db:
            db.execute("INSERT INTO grants (card_id, name, about, command, why, created_at, scope, level, level_why)"
                       " SELECT ?,?,?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM grants WHERE card_id=? AND name=? AND about=? AND command=? AND scope=? AND state='pending')",
                       (card_id, name, about, command, why, stamp(), scope, level, level_why, card_id, name, about, command, scope))

    # what was looked up for a question, so that the same one again on the same day needs no thinking
    def keep_lookups(self, card_id: int, text: str, day: str, wanted: list[dict]) -> None:
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO repeats VALUES (?,?,?,?)",
                       (card_id, text.strip(), day, json.dumps(wanted, ensure_ascii=False)))

    def kept_lookups(self, card_id: int, text: str, day: str) -> list[dict]:
        with self._db() as db:
            row = db.execute("SELECT wanted FROM repeats WHERE card_id=? AND text=? AND day=?",
                             (card_id, text.strip(), day)).fetchone()
        return json.loads(row[0]) if row else []

    def _grants(self, where: str, *values) -> list[Grant]:
        with self._db() as db:
            rows = db.execute(f"SELECT id, card_id, name, about, command, why, scope, created_at, level, level_why FROM grants WHERE {where} ORDER BY id",
                              values).fetchall()
        return [Grant(**r) for r in rows]

    def requests(self, card_id: int) -> list[Grant]:
        return self._grants("state='pending' AND card_id=?", card_id)

    def wishes(self) -> list[Grant]:
        """Improvements the user has not decided on."""
        return self._grants("state='pending' AND command=''")

    def ask_again(self, card_id: int) -> None:
        """An improvement the user had said no to, or dropped, is open again. So is all that was open when the card was closed."""
        with self._db() as db:
            if db.execute("UPDATE grants SET state='pending' WHERE card_id=? AND state='dropped'", (card_id,)).rowcount:
                return
            db.execute("INSERT INTO grants (card_id, name, about, command, why, created_at, scope, level, level_why)"
                       " SELECT card_id, name, about, command, why, ?, scope, level, level_why FROM grants WHERE id="
                       " (SELECT MAX(id) FROM grants WHERE card_id=?) AND state IN ('dropped','rejected','revoked')",
                       (stamp(), card_id))

    def to_start(self, card_id: int) -> list[Grant]:
        """Agreed to before the workbench could build it."""
        return self._grants("card_id=? AND state='approved' AND command='' AND scope='framework'"
                            " AND id NOT IN (SELECT grant_id FROM changes)", card_id)

    def grant(self, id: int) -> Grant:
        found = self._grants("id=?", id)
        if not found:
            raise KeyError(id)
        return found[0]

    def settle_request(self, id: int, yes: bool) -> None:
        """A yes is for this one, on this card. A card goes on after its last answer."""
        this = self.grant(id)
        with self.transaction(), self._db() as db:
            if not db.execute("UPDATE grants SET state=? WHERE id=? AND state='pending'",
                              ("approved" if yes else "rejected", id)).rowcount:
                return  # answered already
            if this.scope in ("edit", "edit-big"):
                if yes:
                    db.execute("INSERT OR IGNORE INTO edits (grant_id, card_id, repo, task, big, created_at) VALUES (?,?,?,?,?,?)",
                               (id, this.card_id, this.name, this.command, this.scope == "edit-big", stamp()))
            if this.scope == "config":
                if yes:
                    db.execute("INSERT OR IGNORE INTO config_changes (card_id, grant_id, changes, yes, created_at)"
                               " VALUES (?,?,?,1,?)", (this.card_id, id, this.command, stamp()))
                return
            if not this.command:
                card = self.get_card(this.card_id)
                if not yes and card.kind == "improve" and not self._grants(
                        "card_id=? AND state IN ('pending','approved','covered','done')", card.id):  # nothing else is left on it
                    self.set_status(this.card_id, "closed", actor="user")
                elif yes and this.scope == "framework":
                    self.start_change(id)
                elif yes:
                    self._write_out(this.card_id, this.about)
                return
            if not self.requests(this.card_id) and (agreed := self.agreed_runs(this.card_id)):
                said = [word + "、".join(f"`{g.command}`" for g in agreed if g.scope == scope)
                        for scope, word in (("permit", "同意放行："), ("once", "同意執行："))
                        if any(g.scope == scope for g in agreed)]
                self.add_message("grant", "\n".join(said), card_id=this.card_id)

    def _write_out(self, card_id: int, about: str) -> None:
        self.add_message("grant", f"{WRITE_OUT}{about}。請用 config 列出要改哪個設定的哪幾行，由系統寫入；config 改不到的才說明要怎麼做。", card_id=card_id)

    # changes to the user's own settings
    def add_config(self, card_id: int, changes: str) -> None:
        """One that needs no yes."""
        with self._db() as db:
            db.execute("INSERT INTO config_changes (card_id, changes, created_at) VALUES (?,?,?)", (card_id, changes, stamp()))

    def config_changes(self, where: str = "1", *values) -> list[ConfigChange]:
        names = ",".join(ConfigChange.__dataclass_fields__)
        with self._db() as db:
            rows = db.execute(f"SELECT {names} FROM config_changes WHERE {where} ORDER BY id", values).fetchall()
        return [ConfigChange(**r) for r in rows]

    def set_config(self, id: int, **values) -> None:
        with self._db() as db:
            db.execute(f"UPDATE config_changes SET {','.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), id))

    # changes to the user's repos
    def add_precheck(self, grant_id: int, files: list[str]) -> None:
        """A request the user's computer looks at before it can be agreed to."""
        with self._db() as db:
            db.execute("INSERT OR IGNORE INTO prechecks (grant_id, files) VALUES (?,?)",
                       (grant_id, json.dumps(files, ensure_ascii=False)))

    def precheck(self, grant_id: int) -> dict | None:
        with self._db() as db:
            row = db.execute("SELECT files, done, notes FROM prechecks WHERE grant_id=?", (grant_id,)).fetchone()
        return {"files": json.loads(row["files"]), "done": row["done"], "notes": json.loads(row["notes"])} if row else None

    def to_precheck(self) -> Grant | None:
        return next(iter(self._grants("state='pending' AND id IN (SELECT grant_id FROM prechecks WHERE done=0)")), None)

    def prechecked(self, grant_id: int, notes: list[str], big: bool) -> None:
        with self._db() as db:
            db.execute("UPDATE prechecks SET done=1, notes=? WHERE grant_id=?",
                       (json.dumps(notes, ensure_ascii=False), grant_id))
            db.execute("UPDATE grants SET scope=? WHERE id=? AND state='pending'", ("edit-big" if big else "edit", grant_id))

    def blocked(self, grant_id: int, note: str) -> int:
        """It cannot be done: no yes to give, but a change that stopped, to be decided on."""
        this = self.grant(grant_id)
        with self.transaction(), self._db() as db:
            db.execute("UPDATE prechecks SET done=1 WHERE grant_id=?", (grant_id,))
            db.execute("UPDATE grants SET state='blocked' WHERE id=?", (grant_id,))
            return db.execute("INSERT INTO edits (grant_id, card_id, repo, task, big, state, note, created_at)"
                              " VALUES (?,?,?,?,?,'failed',?,?)",
                              (grant_id, this.card_id, this.name, this.command, this.scope == "edit-big", note, stamp())).lastrowid

    def edits(self, where: str = "1", *values) -> list[Edit]:
        names = ",".join(Edit.__dataclass_fields__)
        with self._db() as db:
            rows = db.execute(f"SELECT {names} FROM edits WHERE {where} ORDER BY id", values).fetchall()
        return [Edit(**{**dict(r), "files": json.loads(r["files"])}) for r in rows]

    def set_edit(self, id: int, **values) -> None:
        values = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, list) else v for k, v in values.items()}
        with self._db() as db:
            db.execute(f"UPDATE edits SET {','.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), id))

    # changes to the workbench itself; what may happen when is in app/changes.py
    def start_change(self, grant_id: int) -> None:
        grant = self.grant(grant_id)
        with self.transaction(), self._db() as db:
            if self.changes("card_id=? AND state NOT IN ('live','dropped') AND grant_id!=?", grant.card_id, grant_id):
                own = self.create_card(first_line(grant.about), "agent", "improve", grant.card_id, "waiting")
                self.add_turn(own, "agent", "\n\n".join(filter(None, [grant.about, grant.why])))
                db.execute("UPDATE grants SET card_id=? WHERE id=?", (own, grant_id))
            db.execute("INSERT OR IGNORE INTO changes (grant_id, card_id, about, why, created_at)"
                       " SELECT id, card_id, about, why, ? FROM grants WHERE id=? AND state='approved' AND scope='framework'",
                       (stamp(), grant.id))

    def changes(self, where: str = "1", *values) -> list[Change]:
        names = list(Change.__dataclass_fields__)
        with self._db() as db:
            rows = db.execute(f"""SELECT {','.join(f'"{n}"' for n in names)} FROM changes WHERE {where} ORDER BY id""",
                              values).fetchall()
        lists = ("files", "guarded", "spots", "after", "clash", "told", "was")
        return [Change(**{**dict(r), **{n: json.loads(r[n]) for n in lists}}) for r in rows]

    def change(self, id: int) -> Change:
        found = self.changes("id=?", id)
        if not found:
            raise KeyError(id)
        return found[0]

    def set_change(self, id: int, **values) -> None:
        values = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v for k, v in values.items()}
        with self._db() as db:
            db.execute(f"""UPDATE changes SET {','.join(f'"{k}"=?' for k in values)} WHERE id=?""", (*values.values(), id))

    # what the steps to try look like, until the change is over
    def set_shots(self, change_id: int, shots: list[bytes]) -> None:
        folder = self._images.parent / "shots" / str(int(change_id))
        shutil.rmtree(folder, ignore_errors=True)
        if shots:
            folder.mkdir(parents=True)
        for number, shot in enumerate(shots, 1):
            (folder / f"{number}.png").write_bytes(shot)

    def shot(self, change_id: int, number: int) -> Path | None:
        path = self._images.parent / "shots" / str(int(change_id)) / f"{int(number)}.png"
        return path if path.is_file() else None

    def answered(self, message_id: int) -> bool:
        with self._db() as db:
            row = db.execute("SELECT state FROM messages WHERE id=?", (message_id,)).fetchone()
        return bool(row) and row[0] == "done"

    def end_grant(self, id: int, state: str) -> None:
        with self._db() as db:
            db.execute("UPDATE grants SET state=? WHERE id=?", (state, id))
