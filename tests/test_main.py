from datetime import datetime, timedelta

from app.main import remind, work
from app.store import TZ, Store
from tests.fakes import FakeRun, new_card


def test_a_round_fires_schedules_processes_and_backs_up_daily(tmp_path):
    store = Store(str(tmp_path / "w.db"))
    start = datetime(2026, 12, 28, 8, 0, tzinfo=TZ)
    store.add_schedule("remind", "早會", at=start, now=start)
    run = FakeRun(new_card(), "ok")
    remind(store, start, tmp_path / "backup")
    assert work(store, run, start) is True
    assert [c.status for c in store.open_cards()] == ["waiting"]
    assert len(list((tmp_path / "backup").iterdir())) == 1
    assert work(store, FakeRun(), start + timedelta(minutes=1)) is False
