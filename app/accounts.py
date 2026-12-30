"""The Claude accounts as the user's computer has them. Orders wait here until it fetches them; nothing is written down."""
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from app.store import TZ

RESETS = re.compile(r"resets (\d{1,2})(?::(\d\d))?\s*([ap])m \(UTC\)", re.I)
SOON = 3 * 24 * 3600


def _number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _used(limits: dict, window: str, now: float) -> tuple[int, float] | None:
    """How much is used, in percent, and when it starts anew."""
    used, reset = _number(limits.get(f"{window}-utilization")), _number(limits.get(f"{window}-reset"))
    if used is None or reset is None:
        return None
    return (0, 0) if reset <= now else (min(100, int(used * 100)), reset)


class Accounts:
    def __init__(self, poll: float = 25, wait: float = 150):
        self._poll, self._wait = poll, wait
        self._change = threading.Condition()
        self._order: dict | None = None
        self._state: dict = {}
        self._seen = float("-inf")
        self._at_it = False  # an order was fetched and its outcome is not known yet
        self._limited = ""

    # called by the worker, through the web app
    def tell(self, state: dict) -> bool:
        """True: another account is in use since the last time."""
        now = lambda s: next((a.get("id") for a in s.get("accounts", []) if a.get("current")), None)  # noqa: E731
        with self._change:
            changed = bool(self._state) and now(self._state) != now(state)
            self._state, self._seen = state, time.monotonic()
            self._at_it = False
            if changed:
                self._limited = ""
            self._change.notify_all()
        return changed

    def take(self) -> dict | None:
        with self._change:
            self._change.wait_for(lambda: self._order, self._poll)
            order, self._order = self._order, None
            self._seen, self._at_it = time.monotonic(), bool(order)
            return order

    def limited(self, error: str) -> None:
        """What the agent said when it ran into the limit; empty once it answers again."""
        with self._change:
            self._limited = error

    # called by the page
    def order(self, **order) -> bool:
        """False: the computer is away or did not answer."""
        with self._change:
            if not self.online():
                return False
            self._order = order
            self._change.notify_all()
            if done := self._change.wait_for(lambda: self._order is not order and not self._at_it, self._wait):
                return done
            if self._order is order:
                self._order = None  # must not happen later, when nobody expects it
            return False

    def online(self) -> bool:
        return time.monotonic() - self._seen < self._poll + self._wait + 40

    def shown(self) -> dict:
        now, found = time.time(), []
        with self._change:
            state, limited, online = self._state, self._limited, self.online()
        for a in state.get("accounts", []):
            week, hours = (_used(a.get("limits") or {}, w, now) for w in ("7d", "5h"))
            anew = [_time(part[1]) if part else "" for part in (hours, week)]
            full = next((reset for used, reset in filter(None, (week, hours)) if used >= 100), 0)
            ends = a.get("ends") or 0
            found.append({"id": a["id"], "current": a["current"], "name": a.get("email") or "原本的登入", "plan": a.get("plan") or "",
                          "week": week and week[0], "hours": hours and hours[0], "anew": anew, "again": _time(full), "full": bool(full),
                          "ends": _time(ends), "lost": bool(a.get("lost")), "soon": bool(ends) and ends - now < SOON})
        found.sort(key=lambda a: not a["current"])
        others = sorted((a for a in found if not a["current"] and a["id"] != "first"), key=lambda a: (a["full"], a["week"] or 0))
        return {"accounts": found, "others": others, "login": state.get("login"), "error": state.get("error") or "", "online": online,
                "limited": bool(limited), "again": next((a["again"] for a in found if a["current"] and a["full"]), "") or _said(limited),
                "lost": next((a for a in found if a["current"] and a["lost"]), None), "ending": [a for a in found if a["soon"]]}


def in_words(shown: dict) -> str:
    """For the agent, which is asked how much is left."""
    lines = []
    for a in shown["accounts"]:
        parts = [f"{name}已用 {used}%" + (f"（{anew} 重算）" if anew else "")
                 for name, used, anew in zip(("5 小時", "本週"), (a["hours"], a["week"]), a["anew"]) if used is not None]
        lines.append(f"- {a['name'].split('@')[0]}{'（使用中）' if a['current'] else ''}：{'，'.join(parts) or '用量不明'}")
    return "## Claude 額度（幾分鐘內的數字；問到才說。換帳號由使用者在左下角按）\n\n" + "\n".join(lines) if lines else ""


def _time(at: float) -> str:
    return f"{datetime.fromtimestamp(at, TZ):%m-%d %H:%M}" if at else ""


def _said(error: str) -> str:
    if not (found := RESETS.search(error)):
        return ""
    now = datetime.now(timezone.utc)
    at = now.replace(hour=int(found[1]) % 12 + 12 * (found[3].lower() == "p"), minute=int(found[2] or 0), second=0)
    return _time((at + timedelta(days=at < now)).timestamp())
