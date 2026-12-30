"""Whether the version in use can go on with what a changed one leaves behind: going back does not take the data back.

    olddata.py <folder of the changed version> <folder of the version in use>      prints what is wrong, or nothing
"""
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

FILL = "from app.store import Store; from app.sample import fill; fill(Store(sys.argv[1]))"
EMPTY = "from app.store import Store; Store(sys.argv[1])"
READ = ("from app.store import Store; s = Store(sys.argv[1]); [s.turns(c.id) for c in s.open_cards()];"
        " s.changes(); s.wishes(); s.lookups(); s.schedules()")
WRITE = FILL.replace("fill(Store(sys.argv[1]))", "s = Store(sys.argv[1]); fill(s)") + """
from datetime import datetime
from app.store import TZ
n = s.add_message('user', 'x'); assert n, 'a new message is lost'
while (m := s.claim_message(datetime.now(TZ))) and m.id != n: s.finish_message(m.id, None)
c = s.create_card('x', 'user'); assert m and s.add_turn(c, 'agent', 'x'); s.finish_message(n, c)
"""


def run(where: Path, code: str, database: Path) -> str:
    done = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, '.'); {code}", str(database)], cwd=where,
                          capture_output=True, text=True, timeout=120)
    return done.stderr.strip()[-1200:] if done.returncode else ""


def tables(database: Path) -> dict:
    with sqlite3.connect(database) as db:
        found = {}
        for name, sql in db.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
            columns = {r[1]: r[2:] for r in db.execute(f'PRAGMA table_info("{name}")')}
            unique = {tuple(c[2] for c in db.execute(f'PRAGMA index_info("{i[1]}")')) for i in db.execute(f'PRAGMA index_list("{name}")') if i[2]}
            found[name] = columns, unique, sql.upper().count("CHECK")
        found[""] = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    return found


def differs(old: Path, new: Path) -> str:
    """What the old version does not know about and would trip over."""
    before, after = tables(old), tables(new)
    if more := after.pop("") - before.pop(""):
        return f"多了 trigger：{'、'.join(sorted(more))}"
    for name, (columns, unique, checks) in before.items():
        if name not in after:
            return f"少了資料表 {name}"
        now, more, limits = after[name]
        for column, kind in columns.items():
            if now.get(column) != kind:
                return f"{name}.{column} 被拿掉或改過"
        for column in now.keys() - columns.keys():
            _, needed, default, _ = now[column]
            if needed and default is None:
                return f"{name}.{column} 是新的必填欄位，又沒有預設值"
        if more - unique or limits > checks:
            return f"{name} 多了限制"
    return ""


def problem(new: Path, old: Path) -> str:
    with tempfile.TemporaryDirectory() as folder:
        filled, empty, before = (Path(folder) / n / "w.db" for n in ("filled", "empty", "before"))
        for database in (filled, empty, before):
            database.parent.mkdir()
        return (run(new, FILL, filled) or run(new, EMPTY, empty) or run(old, EMPTY, before) or differs(before, empty)
                or run(old, READ, filled) or run(old, WRITE, empty))


if __name__ == "__main__":
    print(problem(Path(sys.argv[1]), Path(sys.argv[2])))
