"""Changes to the user's own repos: asked for on a card, made by runner/edit.py on the user's computer.

This side keeps track and tells the user. Only the user's own message leads to a request, and only the button on the
card starts it. What the agent is then given is the task as the card showed it, nothing else.
"""
from datetime import datetime, timedelta

from app.actions import _asks, answers_message, clean
from app.store import TZ, Edit, Store, stamp

LATER = timedelta(minutes=10)
# the choices when a change stopped
WORKTREE = "改在另一份 worktree（從最後一次 commit 開始改），你的資料夾不動"
COMMITTED = "我先 commit 好了，再試一次"
SKIP = "跳過不能寫的檔案，其他的照做"
HANDLED = "我處理好了，再試一次"
ANOTHER = "換個做法再試一次"
DROP = "不做了"
BUSY = ("working", "undoing", "writing", "dropping")
QUEUED = {"waiting": "working", "undo": "undoing", "write": "writing", "drop": "dropping"}
RULE = """## 改使用者的 repo
使用者要你改清單上某個 repo 的檔案時（工作台自己的程式不算，那要用 /do），在 actions 加上：
 "edit": {"repo": "/repos 下的資料夾名稱", "task": "要做的事", "big": false, "files": ["打算改的檔案，repo 內的路徑"]}
- files：照你查到的列出要改、要新增的檔案；使用者按同意前，系統用它先檢查會不會被擋
- task 會原樣列在卡片上給使用者看，改的 agent 只拿得到這段：寫清楚改哪裡、改成什麼、相關測試是哪個，1000 字以內
- big：大改動（要先寫設計、分步做的那種）才給 true，改在另一份 worktree，原資料夾不動
- 使用者按同意後系統才動手：先備份、跑相關測試、不 commit、不 push、不部署。回覆裡只說打算怎麼改，不要說已經改了
- repo 有不用問就能跑的指令也可以提：系統改好後會先給使用者看差異，確認才寫入
- 使用者說「退回」系統會自己還原，不用你做"""


def take(store: Store) -> dict | None:
    """The next thing for the user's computer. It asks only when it has nothing, so what was given before was lost."""
    with store.transaction():
        marks = ",".join("?" * len(BUSY))
        found = (store.edits(f"state IN ({marks})", *BUSY)
                 or store.edits("state IN ('waiting','undo','write','drop') AND COALESCE(not_before, '') <= ?", stamp()))
        if not found:
            return None
        edit = found[0]
        state = QUEUED.get(edit.state, edit.state)
        store.set_edit(edit.id, state=state)
        do = {"working": "edit", "undoing": "undo", "writing": "write", "dropping": "drop"}[state]
        task = edit.task + (f"\n\n## 停下來之後使用者決定的\n{edit.wish}" if edit.wish else "")
        return {"id": edit.id, "key": edit.key, "do": do, "repo": edit.repo, "task": task, "big": bool(edit.big)}


def to_check(store: Store) -> dict | None:
    """A request the user has not answered, for the computer to see whether it can be done."""
    if not (grant := store.to_precheck()):
        return None
    return {"id": grant.id, "repo": grant.name, "task": grant.command, "big": grant.scope == "edit-big",
            "files": store.precheck(grant.id)["files"]}


def checked(store: Store, id: int, body: dict) -> None:
    with store.transaction():
        found = store.precheck(id)
        if not found or found["done"] or id not in [g.id for g in store.requests(store.grant(id).card_id)]:
            return
        grant = store.grant(id)
        if blocked := clean(str(body.get("blocked") or ""))[:1000]:
            edit_id = store.blocked(id, blocked)
            turn = store.add_turn(grant.card_id, "agent", f"⚠ {grant.name} 目前改不了：{blocked}\n\n請在下面決定。")
            _ask(store, grant.card_id, edit_id, turn, str(body.get("kind") or ""), grant.scope == "edit-big", [])
            store.set_session(grant.card_id, None)
            store.set_status(grant.card_id, "waiting", actor="system")
        else:
            notes = [clean(str(x))[:300] for x in body.get("notes") or []][:10]
            store.prechecked(id, notes, body.get("big") is True)


def _ask(store: Store, card_id: int, id: int, turn: int, kind: str, big: bool, given) -> None:
    """What to do about a change that stopped, each with answers to pick from."""
    options = {"uncommitted": [COMMITTED] if big else [WORKTREE, COMMITTED], "file": [SKIP, HANDLED],
               "env": [HANDLED]}.get(kind, [ANOTHER])
    asked = [{**q, "options": q["options"][:3]} for q in _asks(given)] or [
        {"question": "這項改動沒做成，接下來怎麼做？", "options": options}]
    asked[0]["options"] = [*asked[0]["options"], DROP]
    left = [q for q in store.open_asks(card_id) if q.get("edit") != id]  # another stopped one keeps its choices
    store.add_asks(turn, [{**q, "edit": id} for q in asked] + left[:9 - len(asked)])


def decided(store: Store, card_id: int, questions: list[dict], picks: dict[int, str], message: str) -> bool:
    """What a change stopped for was decided by picking: it goes on at once, with no other agent in between."""
    # "other", or anything typed along, may say not to: only the agent in the conversation can read that
    if "other" in picks.values() or message != answers_message("", picks, questions):
        return False
    ids = {questions[n].get("edit") for n in picks}
    if len(ids) != 1 or None in ids:
        return False
    id = ids.pop()
    with store.transaction():
        edit = next(iter(store.edits("id=? AND card_id=? AND state='failed'", id, card_id)), None)
        if not edit or any(q.get("edit") == id and n not in picks for n, q in enumerate(questions)):
            return False  # the rest stays open, and the agent in the conversation takes it from there
        chosen = [questions[n]["options"][int(p)] for n, p in picks.items()]
        store.add_turn(card_id, "user", message)
        if DROP in chosen:
            store.set_edit(id, state="dropped")
            store.add_turn(card_id, "agent", f"好，不做了，{edit.repo} 沒有寫入任何東西。")
        else:
            store.set_edit(id, state="waiting", round=edit.round + 1, note="", not_before=None,
                           big=int(edit.big or WORKTREE in chosen), wish="\n\n".join(filter(None, [edit.wish, message])))
        store.set_status(card_id, "waiting", actor="system")
    return True


def finish(store: Store, id: int, body: dict) -> None:
    said = lambda name, size: clean(str(body.get(name) or ""))[:size]  # noqa: E731
    listed = lambda name: [clean(str(x))[:300] for x in body.get(name) or []][:20]  # noqa: E731
    with store.transaction():
        edit = next(iter(store.edits("id=?", id)), None)
        if not edit or edit.state not in BUSY:
            return  # sent again
        state, note = body.get("state"), said("note", 1000)
        if state == "later":
            back = {v: k for k, v in QUEUED.items()}[edit.state]
            store.set_edit(id, state=back, not_before=stamp(datetime.now(TZ) + LATER))
            return
        kept = {}
        if state in ("done", "review"):
            files = [{"path": clean(str(f.get("path")))[:300], "how": clean(str(f.get("how")))[:10]}
                     for f in body.get("files") or [] if isinstance(f, dict)][:100]
            kept = {"summary": said("summary", 2000), "tests": said("tests", 2000), "files": files,
                    "diff": said("diff", 250_000), "tree": said("where", 500)}
        skipped = "、".join(listed("skipped"))
        skipped = f"\n\n太大、沒有寫回的新檔案：{skipped}" if skipped else ""
        asks = None
        if edit.state == "undoing":
            state = "undone" if state == "undone" else "done"
            turn = (f"✓ 已退回，{edit.repo} 裡這次改的檔案放回原樣了。" if state == "undone"
                    else f"⚠ 沒有退回：{note}")
            store.set_edit(id, state=state, note="" if state == "undone" else note)
        elif edit.state == "dropping":
            turn = f"好，沒有寫入 {edit.repo}。"
            store.set_edit(id, state="dropped", note="")
        elif state == "done":
            store.set_edit(id, state="done", note=skipped.strip(), **kept)
            turn = f"✓ 改好了（{edit.repo}），沒有 commit：{said('summary', 2000)}{skipped}\n\n改了什麼點「改 {edit.repo}」那一行看；要還原就說「退回」。"
        elif state == "review" and edit.state == "working":
            risky = "、".join(listed("risky"))
            why = f"這些檔案可能被不用問就能跑的指令執行到：{risky}" if risky else ""
            store.set_edit(id, state="review", note="\n".join(filter(None, [why, skipped.strip()])), **kept)
            turn = f"改好了，還沒寫進 {edit.repo}：{said('summary', 2000)}\n\n請看下面的程式差異，按「確認寫入」才會寫。"
        else:
            store.set_edit(id, state="failed", note=note)
            turn = f"⚠ {edit.repo} 沒有改成：{note}\n\n請在下面決定。"
            asks = (str(body.get("kind") or ""), bool(edit.big), body.get("ask"))
        turn_id = store.add_turn(edit.card_id, "agent", turn)
        if asks:
            _ask(store, edit.card_id, id, turn_id, *asks)
        store.set_session(edit.card_id, None)  # the next answer reads what happened
        store.set_status(edit.card_id, "waiting", actor="system")


def answer(store: Store, id: int, key: str | None, yes: bool) -> bool:
    """The second yes, or no, to the differences on the card. key: of the version that was on the page."""
    with store.transaction():
        edit = next(iter(store.edits("id=? AND state='review'", id)), None)
        if not edit or yes and key != edit.key:
            return False
        store.add_turn(edit.card_id, "user", "確認寫入" if yes else "不寫入")
        store.set_edit(id, state="write" if yes else "drop", not_before=None)
        return True


def can_undo(edit: Edit) -> bool:
    return edit.state == "done"


def undo(store: Store, id: int) -> bool:
    with store.transaction():
        edit = next(iter(store.edits("id=?", id)), None)
        if not edit or not can_undo(edit):
            return False
        store.set_edit(id, state="undo", note="", not_before=None)
        return True


def said_undo(store: Store, card_id: int, text: str) -> bool:
    """The user typed the word: the newest change of this card goes back, with no agent in between."""
    if text.rstrip("。.!！ ") != "退回":
        return False
    with store.transaction():
        found = store.edits("card_id=? AND state='done'", card_id)
        if not found:
            return False
        store.add_turn(card_id, "user", text)
        return undo(store, found[-1].id)


def progress(store: Store, card_id: int) -> str:
    """For the agent that answers on this card."""
    states = {"waiting": "排隊中", "working": "正在改", "done": "改好了（沒有 commit）", "failed": "沒改成",
              "review": "改好了，等使用者確認才寫入", "write": "正在寫入", "writing": "正在寫入", "drop": "不寫入",
              "dropping": "不寫入", "dropped": "沒有寫入", "undo": "正在退回", "undoing": "正在退回", "undone": "已退回"}
    listed = [f"- {e.repo}：{e.task}\n  {states[e.state]}。{e.summary} {e.note}".rstrip() for e in store.edits("card_id=?", card_id)]
    return "## 這張卡改 repo 的紀錄\n" + "\n".join(listed) if listed else ""
