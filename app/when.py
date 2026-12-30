"""Times in words, for people and for the agent."""
from datetime import datetime

from app.store import TZ

DAYS = "日一二三四五六日"  # cron counts Sunday as 0 and as 7


def _clock(moment: datetime, day: str) -> str:
    return f"{day} {moment:%H:%M}"


def weekday(moment: datetime) -> str:
    return "週" + DAYS[moment.isoweekday()]


def ago(stamp: str, now: datetime | None = None) -> str:
    """When something happened, the way people say it."""
    now, then = now or datetime.now(TZ), datetime.fromisoformat(stamp).astimezone(TZ)
    minutes, days = (now - then).total_seconds() / 60, (now.date() - then.date()).days
    if minutes < 60:
        return f"{int(minutes)} 分鐘前" if minutes >= 1 else "剛剛"
    if days < 2:
        return _clock(then, "昨天" if days else "今天")
    return f"{then:%m-%d %H:%M}" if then.year == now.year else f"{then:%Y-%m-%d %H:%M}"


def moment(stamp: str, now: datetime | None = None) -> str:
    """When something will happen."""
    now, then = now or datetime.now(TZ), datetime.fromisoformat(stamp).astimezone(TZ)
    days = (then.date() - now.date()).days
    if days in (0, 1):
        return _clock(then, "明天" if days else "今天")
    return _clock(then, f"{then:%m-%d}（{weekday(then)}）" if then.year == now.year else f"{then:%Y-%m-%d}（{weekday(then)}）")


def every(cron: str) -> str:
    """How often, in words. The patterns people ask for; anything else is only called regular."""
    minute, hour, day, month, week = cron.split()
    if month != "*":
        return "定期"
    if hour == day == week == "*":
        if minute == "0":
            return "每小時"
        return f"每 {minute[2:]} 分鐘" if minute.startswith("*/") and minute[2:].isdigit() else "定期"
    hours = hour.split(",")
    if not minute.isdigit() or not all(h.isdigit() for h in hours):
        return "定期"
    if day == week == "*":
        days = "每天"
    elif day == "*" and week == "1-5":
        days = "每週一到週五"
    elif day == "*" and all(w.isdigit() and int(w) < 8 for w in week.split(",")):
        days = "每" + "、".join("週" + DAYS[int(w)] for w in week.split(","))
    elif week == "*" and day.isdigit():
        days = f"每月 {int(day)} 日"
    else:
        return "定期"
    return f"{days} " + "、".join(f"{int(h):02}:{int(minute):02}" for h in hours)
