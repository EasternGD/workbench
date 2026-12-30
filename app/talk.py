"""Where the things on a card are shown. At its foot: only what is running and what waits for the user, with one line
that says which. What is over is one line where it happened. All of it is worked out when the page is drawn, so old
records go the same way.
"""
import re

from app import advanced
from app.store import Card, Store, Turn

EDIT = {"waiting": "排隊中", "working": "正在改", "done": "改好了", "failed": "沒改成", "review": "改好了，等你確認才寫入",
        "write": "正在寫入", "writing": "正在寫入", "drop": "不寫入", "dropping": "不寫入", "dropped": "沒有寫入",
        "undo": "正在退回", "undoing": "正在退回", "undone": "已退回"}
# what the workbench says when one is over: its line goes right after that
EDIT_SAID = ("✓ 改好了（{0}）", "⚠ {0} 沒有改成", "好，沒有寫入 {0}", "✓ 已退回，{0} ", "⚠ {0} 目前改不了", "好，不做了，{0} ")
CONFIG_SAID = ("✓ 個人設定改好了", "⚠ 個人設定沒有改", "✓ 已退回，個人設定", "⚠ 沒有退回")
ADVANCED_SAID = ("✓ 做完了", "⚠ 沒有做成", "高級模式關閉了", "✓ 已退回，這次改的檔案", "⚠ 沒有退回", "⚠ 高級模式沒有開")
DECIDE = re.compile(r"(，)?請在下面決定。")
NOTHING = "你不用做任何事"


def _after(turns: list[Turn], start: str, until: str | None, said: tuple) -> int:
    """The turn that the line of something follows. 0: before them all."""
    found = [t for t in turns if t.role == "agent" and t.created_at >= start and (not until or t.created_at < until)
             and t.text.startswith(said)]
    if found:
        return found[-1].id
    return max((t.id for t in turns if t.created_at <= start), default=0)


def open_edits(store: Store, card_id: int) -> set[int]:
    """The stopped changes that still have choices to pick from."""
    return {q["edit"] for q in store.open_asks(card_id) if q.get("edit")}


def past(store: Store, card_id: int) -> dict[int, list[tuple[str, object]]]:
    """Turn -> what is over and goes after it: ("edit", Edit), ("advanced", Advanced) or ("config", ConfigChange)."""
    turns, waiting = store.turns(card_id), open_edits(store, card_id)
    found: dict[int, list] = {}
    every = store.edits("card_id=?", card_id)
    for e in every:
        if e.state in ("done", "dropped", "undone") or e.state == "failed" and e.id not in waiting:
            until = next((x.created_at for x in every if x.repo == e.repo and x.id > e.id), None)
            said = tuple(x.format(e.repo) for x in EDIT_SAID) + ("⚠ 沒有退回",)
            found.setdefault(_after(turns, e.created_at, until, said), []).append(("edit", e))
    every = store.advanced("card_id=? AND state NOT IN ('armed','off')", card_id)
    for n, a in enumerate(every):
        if a.state in ("done", "stopped", "failed", "undone"):
            until = every[n + 1].created_at if n + 1 < len(every) else None
            found.setdefault(_after(turns, a.created_at, until, ADVANCED_SAID), []).append(("advanced", a))
    every = store.config_changes("card_id=?", card_id)
    for n, c in enumerate(every):
        if c.state in ("done", "failed", "undone"):
            until = every[n + 1].created_at if n + 1 < len(every) else None
            found.setdefault(_after(turns, c.created_at, until, CONFIG_SAID), []).append(("config", c))
    return found


def without_deciding(texts: list[tuple], asking: bool) -> list[tuple]:
    """"Decide below" is said only where there is something below to pick: once, by the newest reply that says it."""
    last = max((t.id for t, text, *_ in texts if asking and t.role == "agent" and DECIDE.search(text)), default=None)
    return [(t, DECIDE.sub(lambda m: "。" if m[1] else "", text).rstrip() if t.role == "agent" and t.id != last else text,
             *rest) for t, text, *rest in texts]


def folded(store: Store, card_id: int, *, requests, to_start, edits, mode, changes, asks) -> set[str]:
    """Of several that wait for the user, all but the newest: each is then one line.

    asks: (turn, questions). Choices that belong to a change go with that change."""
    times = {f"request-{r.id}": r.created_at for r in requests}
    times |= {f"start-{g.id}": g.created_at for g in to_start}
    waiting = open_edits(store, card_id)
    times |= {f"edit-{e.id}": e.created_at for e in edits if e.state == "review" or e.id in waiting}
    if mode and mode.state in advanced.ASKING:
        times["advanced"] = mode.asked_at or mode.created_at
    times |= {f"change-{c.id}": c.asked_at or c.created_at for c in changes if not c.working}
    turn, questions = asks
    if questions:
        times["ask"] = next((t.created_at for t in store.turns(card_id) if t.id == turn), "")
        owners = [key for q in questions for kind in ("edit", "change") if (key := f"{kind}-{q.get(kind)}") in times]
        if owners:
            times[max(owners, key=times.get)] = times["ask"]
    newest = max(times.values(), default="")
    return {key for key, at in times.items() if at < newest}


def line(store: Store, card: Card, *, answering, requests, prechecks, to_start, edits, mode, asks, choices,
         glance, change) -> dict | None:
    """One line: what goes on now and what the user has to do. None: nothing runs and nothing waits."""
    if card.status == "closed":
        return None
    wait = _waiting(store, card.id, requests, prechecks, to_start, edits, mode, asks, choices)
    said = lambda now, todo=None, since=None: {"now": now, "todo": todo or NOTHING, "since": since}  # noqa: E731
    if answering:
        return said("處理中", wait and wait[1], answering)
    if glance:
        return said(*glance, since=change.started_at if change and change.working and change.doing else None)
    run = _running(edits, mode)
    if not run and store.config_changes("card_id=? AND state IN ('waiting','writing','undo','undoing')", card.id):
        run = ("正在改個人設定", None)
    if not run and not wait and store.waiting_on(card.id, 0):
        run = ("排隊中", None)
    if run:
        return said(run[0], wait and wait[1], run[1])
    return said(*wait) if wait else None


def _running(edits, mode) -> tuple[str, str | None] | None:
    """What the user's computer is at, and since when if that is known."""
    for e in edits:
        if e.state == "working":
            return f"正在改 {e.repo}", e.created_at
        if e.state == "waiting":
            return f"改 {e.repo} 排隊中", None
        if e.state in ("write", "writing", "drop", "dropping", "undo", "undoing"):
            return f"{EDIT[e.state]}（{e.repo}）", None
    if mode and mode.state == "working":
        return "高級模式正在做", mode.created_at
    names = {"finding": "正在確認資料夾", "waiting": "高級模式排隊中", "write": "高級模式正在寫入",
             "writing": "高級模式正在寫入", "undo": "高級模式正在退回", "undoing": "高級模式正在退回"}
    return (names[mode.state], None) if mode and mode.state in names else None


def _waiting(store, card_id, requests, prechecks, to_start, edits, mode, asks, choices) -> tuple[str, str | None] | None:
    if mode and mode.state == "proposed":
        return "高級模式等你回答", "回「可以」或「不要」"
    if mode and mode.state == "confirm":
        return "高級模式寫入前等你回答", "回「可以」或「不要」"
    if mode and mode.state == "armed":
        return "高級模式開著", "直接打要做什麼，不用選資料夾；再按一次閃電就關掉"
    if any(e.state == "review" for e in edits):
        return "改好了，還沒寫入", "在上面按「確認寫入」或「不寫入」"
    if requests:
        if all((found := prechecks.get(r.id)) and not found["done"] for r in requests):
            return "正在確認做不做得到", None
        return "等你決定要不要做", "在上面按同意或不要"
    if to_start:
        return "還沒開始做", "按「開始做」"
    if asks:
        stopped = any(q.get("edit") for q in asks)
        return "沒改成" if stopped else "等你決定", "在上面的待決策事項選一個"
    if choices:
        return "等你選一張卡", "在上面選一張，或直接打字"
    return None
