"""The month view: what is dated and still to be done, day by day."""
from datetime import date, datetime, timedelta

from app.agenda import month
from app.schedule import tick
from app.store import TZ
from tests.browser import files, page_at, site, store  # noqa: F401
from tests.test_web import anon, client  # noqa: F401

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=TZ)


def at(day: int, hour: int = 9) -> datetime:
    return datetime(2026, 3, day, hour, 0, tzinfo=TZ)


def days(store, first=date(2026, 3, 1), now=NOW) -> dict:
    return {day.day: [(e.card.title, e.time, e.due) for e in entries]
            for week in month(store, first, now) for day, entries in week if day and entries}


def test_once_and_repeated_schedules_show_on_their_days(store):
    store.add_schedule("remind", "回電話", at=at(20, 15), now=NOW)
    store.add_schedule("track", "查新版", cron="30 7 * * 1", now=NOW)
    assert days(store) == {16: [("查新版", "07:30", False)], 20: [("回電話", "15:00", False)],
                           23: [("查新版", "07:30", False)], 30: [("查新版", "07:30", False)]}
    assert list(days(store, date(2026, 4, 1))) == [6, 13, 20, 27]
    assert days(store, date(2026, 2, 1)) == {}  # nothing is made up for the past


def test_many_times_a_day_is_one_line(store):
    store.add_schedule("remind", "喝水", cron="0 * * * *", now=NOW)
    found = days(store)
    assert min(found) == 10 and len(found) == 22
    assert found[10] == [("喝水", "13:00 起", False)] and found[11] == [("喝水", "00:00 起", False)]


def test_what_came_due_stays_until_closed(store):
    store.add_schedule("remind", "繳費", at=at(5), now=at(1))
    [schedule] = store.schedules()
    store.move_schedule(schedule.id, schedule.next_run, None)  # sent: a single one is over
    turn = store.add_turn(schedule.card_id, "schedule", "提醒：繳費")
    with store._db() as db:
        db.execute("UPDATE turns SET created_at=? WHERE id=?", (at(5).isoformat(), turn))
    store.set_status(schedule.card_id, "waiting", "system")
    assert days(store) == {5: [("繳費", "09:00", True)]}
    store.set_status(schedule.card_id, "closed", "user")
    assert days(store) == {}


def test_stopped_schedules_are_gone(store):
    store.add_schedule("remind", "停掉的", cron="0 9 * * *", now=NOW)
    store.disable_schedule(store.schedules()[0].id)
    assert days(store) == {}


def fire(store, now: datetime, said_at: datetime | None = None) -> int:
    """What is due speaks up, stamped as if at that time; the card it spoke on."""
    [schedule] = store.schedules()
    tick(store, None, now)
    with store._db() as db:
        db.execute("UPDATE messages SET created_at=? WHERE source='schedule'", ((said_at or now).isoformat(),))
    return schedule.card_id


def test_stopping_after_it_spoke_takes_it_off(client, store):
    store.add_schedule("remind", "繳費", cron="0 9 * * *", now=at(4))
    card = fire(store, at(5))
    store.set_status(card, "waiting", "system")
    client.post(f"/schedules/{store.schedules()[0].id}/disable")
    assert days(store) == {}


def test_a_closed_run_does_not_come_back_with_new_talk(store):
    store.add_schedule("remind", "繳費", cron="0 9 1 * *", now=datetime(2026, 2, 20, tzinfo=TZ))
    card = fire(store, at(1))
    store.set_status(card, "closed", "user")
    store.add_message("user", "上次繳了多少", card_id=card)
    assert days(store) == {}


def test_handled_late_it_stays_on_its_day(store):
    store.add_schedule("remind", "繳費", at=at(7), now=at(1))
    card = fire(store, at(7))
    assert days(store) == {7: [("繳費", "09:00", True)]}
    message = store.claim_message(datetime.now(TZ))
    store.attach_message(message.id, card)  # the computer is back, days later
    assert days(store) == {7: [("繳費", "09:00", True)]}


def test_a_later_run_the_same_day_still_shows(store):
    store.add_schedule("remind", "吃藥", cron="0 9,18 * * *", now=at(10, 8))
    fire(store, at(10))
    found = days(store)
    assert found[10] == [("吃藥", "09:00、18:00", True)] and found[11] == [("吃藥", "09:00 起", False)]


def test_page_links_to_the_cards(client, store):
    store.add_schedule("remind", "回電話", at=datetime.now(TZ) + timedelta(minutes=1))
    [schedule] = store.schedules()
    soon = schedule.next_run[:7]
    page = client.get(f"/calendar/{soon}").text
    assert f'href="/cards/{schedule.card_id}"' in page and "回電話" in page
    assert client.get("/calendar").status_code == 200
    assert client.get("/calendar/2026-13").status_code == 404
    assert client.get("/calendar/abc").status_code == 404
    assert 'href="/calendar"' in client.get("/").text


def test_calendar_needs_login(anon):
    assert anon.get("/calendar").headers["location"] == "/login"


def test_from_the_list_to_a_card(page_at, store):
    store.add_schedule("remind", "回電話", at=datetime.now(TZ) + timedelta(minutes=1))
    [schedule] = store.schedules()
    page = page_at(1393)
    page.click("#list >> text=Calendar")
    page.wait_for_url("**/calendar")
    if schedule.next_run[:7] != datetime.now(TZ).isoformat()[:7]:  # the last minute of a month
        page.click("a[aria-label=下個月]")
    page.click("#calendar >> text=回電話")
    page.wait_for_url(f"**/cards/{schedule.card_id}")


def test_on_a_phone_nothing_sticks_out(page_at, store):
    store.add_schedule("remind", "很長的提醒" * 20, cron="0 9 * * *")
    page = page_at(390)
    page.click("#talk header a[aria-label=Calendar]")
    page.click("a[aria-label=下個月]")
    assert page.locator("#calendar .day a").first.is_visible()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
