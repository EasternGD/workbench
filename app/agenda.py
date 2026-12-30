"""The month view: reminders and tracking by date, both what has come due and what is coming, and the events of
calendar sources."""
import calendar
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from croniter import croniter

from app import events, sources
from app.store import TZ, Card, Occurrence, Store


@dataclass
class Entry:
    card: Card
    at: datetime
    due: bool = False  # its time has come and the user has not closed it
    again: bool = False  # more than once that day
    later: datetime | None = None  # the next run that day, after the one that is due

    @property
    def title(self) -> str:
        return self.card.title

    @property
    def time(self) -> str:
        later = f"、{self.later:%H:%M}" if self.later else ""
        return f"{self.at:%H:%M}{later}" + (" 起" if self.again else "")


@dataclass
class Event:
    """One time of an event of a calendar source. card: its conversation, once that was opened."""
    one: Occurrence
    at: datetime
    card: Card | None = None
    source: str = ""
    due: bool = False

    @property
    def title(self) -> str:
        return self.one.title

    @property
    def time(self) -> str:
        return "整天" if self.one.all_day else f"{self.at:%H:%M}"


def _events(store: Store, start: datetime, end: datetime):
    for source in (s for s in sources.listed() if s.get("kind") == events.CALENDAR):
        if (store.source(source["id"]) or {}).get("state") != "on":
            continue
        for one in store.occurrences("source=? AND gone=0", source["id"]):
            day = events.day_of(one.start, one.all_day)
            if not start.date() <= day < end.date():
                continue
            at = (datetime.combine(day, time(), TZ) if one.all_day
                  else datetime.fromisoformat(one.start).astimezone(TZ))
            card = one.opened and store.thread(one.source, one.event_id)
            yield Event(one, at, store.get_card(store.follow_merge(card)) if card else None, events.label(store, source["id"]))


def _coming(cron: str | None, first: datetime, since: datetime, start: datetime, end: datetime):
    """The first run of each day between start and end, and whether there are more that day.

    first is the run that is waiting; the ones after it are counted from since, as the schedule does.
    """
    if start <= first < end:
        yield first, bool(cron) and croniter(cron, first).get_next(datetime).date() == first.date()
    if not cron:
        return
    after = max(first, since, start - timedelta(seconds=1))
    while (run := croniter(cron, after).get_next(datetime)) < end:
        yield run, croniter(cron, run).get_next(datetime).date() == run.date()
        after = datetime.combine(run.date() + timedelta(days=1), time(), TZ) - timedelta(seconds=1)


def month(store: Store, first: date, now: datetime) -> list[list[tuple[date | None, list[Entry | Event]]]]:
    """The weeks of the month, Sunday first; days of other months are None."""
    start = datetime.combine(first.replace(day=1), time(), TZ)
    end = datetime.combine((start + timedelta(days=31)).date().replace(day=1), time(), TZ)
    found: dict[tuple[date, int], Entry] = {}
    for card, at in store.came_due():
        at = datetime.fromisoformat(at).astimezone(TZ)
        if start <= at < end:
            found[at.date(), card.id] = Entry(card, at, due=True)
    for s in store.schedules():
        card = None
        next_run = datetime.fromisoformat(s.next_run).astimezone(TZ)
        for at, again in _coming(s.cron, next_run, now.astimezone(TZ), start, end):
            card = card or store.get_card(s.card_id)
            entry = found.setdefault((at.date(), card.id), Entry(card, at, again=again))
            if entry.due and at > entry.at:
                entry.later, entry.again = at, again
    days: dict[date, list[Entry | Event]] = {}
    everything = [*found.values(), *_events(store, start, end)]
    for entry in sorted(everything, key=lambda e: (e.at, e.card.id if e.card else 0)):
        days.setdefault(entry.at.date(), []).append(entry)
    return [[(day, days.get(day, [])) if day.month == start.month else (None, []) for day in week]
            for week in calendar.Calendar(firstweekday=6).monthdatescalendar(start.year, start.month)]
