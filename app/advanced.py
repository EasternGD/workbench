"""高級模式: until the job is done or the user says stop, on one card, an agent works in folders of the user's choosing without asking at each step.

Only what the user typed or pressed on this page opens it or adds a folder. This side keeps track and tells the user;
runner/advanced.py checks the folders, runs the agent and writes the files.
"""
import re
from app.actions import clean
from app.store import Advanced, Store, stamp

CONTEXT = 60_000  # characters of the card given along to read
OPENING = re.compile(r"\s*(?:(?:請|幫我|那就|那|好)[，,、 ]*)*用\s*高級模式")
# a question, or holding back: then nothing is started, and the agent in the conversation answers
DOUBT = re.compile(r"[?？]|[嗎呢](?=$|[\s，,。.!！])|會不會|能不能|可不可以|是不是|要不要|有沒有風險|有什麼風險"
                   r"|先別|先不要|先不用|還不要|先不動|先等|別開始|不要開始|高級模式\s*(?:的話|會|可以|能)")
YES, NO, STOP = {"可以"}, {"不要", "不用", "不可以"}, {"停", "停止", "先停", "stop"}
RUNNING = ("waiting", "working", "write", "writing")
ASKING = ("choosing", "proposed", "confirm")
OPEN = ("armed", "finding", *ASKING, *RUNNING)  # armed: the button is on, nothing typed yet
QUEUED = {"waiting": "working", "write": "writing", "undo": "undoing"}
DOING = {"working": "work", "writing": "write", "undoing": "undo", "finding": "find"}

RULE = """## 高級模式：要改哪個資料夾
使用者要用高級模式，還沒定下改哪個資料夾。照他打的話、這張卡的內容和 repo 地圖判斷，在 actions 加上：
 "advanced": ["/repos 下的資料夾名稱，或電腦上的完整路徑"]
要新建資料夾就寫它的完整路徑（家目錄底下），系統會建。
只是要改工作台的個人設定時不用資料夾，照「改工作台的個人設定」一節用 config。
回覆用一句話說為什麼是它。系統會列出實際的資料夾問使用者，他回「可以」才開始，你不用另外問。判斷不出來就直接問他，不要加 advanced。"""


def opens(text: str) -> bool:
    """Whether the typed words say to use it, not only speak of it."""
    return bool(OPENING.match(text)) and not DOUBT.search(text.rstrip("。.!！~ "))


def current(store: Store, card_id: int | None = None) -> Advanced | None:
    """The one that is on: there is only one at a time."""
    marks = ",".join("?" * len(OPEN))
    found = store.advanced(f"state IN ({marks})", *OPEN)
    return next((a for a in found if card_id is None or a.card_id == card_id), None)


def _tell(store: Store, card_id: int, text: str) -> int:
    turn = store.add_turn(card_id, "agent", text)
    store.set_session(card_id, None)  # the next answer reads what happened
    store.set_status(card_id, "waiting", actor="system")
    return turn


def _ask(store: Store, id: int, card_id: int, state: str, text: str, **values) -> None:
    """A question only the user's next yes answers: which turn it was is kept."""
    store.set_advanced(id, state=state, asked_at=stamp(), **values)
    store.set_advanced(id, asked_turn=_tell(store, card_id, text))


def _close(store: Store, found: Advanced, why: str, more: str = "") -> None:
    if found.state == "armed":  # nothing was started: there is nothing to tell
        store.set_advanced(found.id, state="off")
        return
    store.set_advanced(found.id, state="stopped", note=why)
    left = "之前已經寫進資料夾的改動還在，要還原就說「退回」。" if found.files else "資料夾沒有被改到。"
    _tell(store, found.card_id, f"高級模式關閉了（{why}）。{left}{more}")


def stop(store: Store, card_id: int, why: str = "你說停") -> bool:
    with store.transaction():
        if not (found := current(store, card_id)):
            return False
        _close(store, found, why)
        return True


def _elsewhere(store: Store, card_id: int) -> Advanced | None:
    """One on another card that is in the way. A button that was only pressed there is turned off instead."""
    other = current(store)
    if other and other.card_id != card_id:
        if other.state != "armed":
            return other
        _close(store, other, "")
    return None


def arm(store: Store, card_id: int) -> str:
    """The button: on, and what is typed next is the job. Returns why not."""
    with store.transaction():
        if other := _elsewhere(store, card_id):
            return f"#{other.card_id} 正在用高級模式，一次只能開一個。到那張卡關掉之後再開。"
        if not current(store, card_id):
            store.add_advanced(card_id, "")
            store.set_advanced(current(store, card_id).id, state="armed")
    return ""


def _choose(store: Store, id: int, card_id: int, why: str, **values) -> None:
    """The agent in the conversation thinks of the folder, having read what was typed."""
    store.set_advanced(id, state="choosing", asked_at=stamp(), **values)
    store.set_session(card_id, None)
    store.add_message("advanced", why, card_id=card_id)


def heard(store: Store, card_id: int, text: str) -> bool:
    """What the user typed on a card. True: dealt with here, and no other agent is asked.

    Only the page calls this: nothing from outside, a schedule or an agent comes this way.
    """
    word = text.strip().rstrip("。.!！ ")
    with store.transaction():
        found = current(store, card_id)
        if opens(text):
            other = _elsewhere(store, card_id)
            found = current(store, card_id)
            store.add_typed(card_id, text)
            if other:
                _tell(store, card_id, f"#{other.card_id} 正在用高級模式，一次只能開一個。到那張卡說「停」之後再開。")
            elif found and found.state in ("working", "write", "writing", "confirm"):
                _tell(store, card_id, "這一步還沒做完。做完或說「停」之後，再加資料夾。")
            elif found:  # also a folder to add, or the first after the button
                store.set_advanced(found.id, state="finding", text=text, wanted=[])
            else:
                store.add_advanced(card_id, text)
            return True
        if found and found.state == "armed" and word == "退回":
            _close(store, found, "")
            found = None
        if (word == "退回" and not found and (last := _undoable(store, card_id))
                and not store.edits("card_id=? AND state='done' AND created_at>?", card_id, last.created_at)):
            store.add_typed(card_id, text)
            store.set_advanced(last.id, state="undo", note="")
            return True
        if not found:
            return False
        if word in STOP:
            store.add_typed(card_id, text)
            _close(store, found, "你說停")
        elif found.state == "armed" and word in NO:
            store.add_typed(card_id, text)
            _close(store, found, "你說不要")
        elif found.state == "armed":
            if text.startswith("/"):  # a command of its own
                return False
            store.add_typed(card_id, text)
            _choose(store, found.id, card_id, "按了閃電開高級模式，由 agent 判斷要改哪個資料夾。")
        elif word in YES and found.state in ("proposed", "confirm") and found.asked_turn != max(
                (t.id for t in store.turns(card_id) if t.role != "user"), default=0):
            store.add_typed(card_id, text)  # something else spoke since: that yes may have been meant for it
            _again(store, found, "剛才中間有別的回覆，所以這個「可以」不算。")
        elif word in YES and found.state == "proposed":
            store.add_typed(card_id, text)
            added = [p for p in found.wanted if p not in found.folders]
            _start(store, found, [*found.folders, *added])
        elif word in YES and found.state == "confirm":
            store.add_typed(card_id, text)
            store.set_advanced(found.id, state="write")
        elif word in NO and found.state in ASKING:
            store.add_typed(card_id, text)
            if found.state == "proposed" and found.folders:  # goes on without it
                _start(store, found, found.folders)
            else:
                _close(store, found, "你說不要")
        elif found.state in RUNNING:  # read by the agent when the step in hand is done
            store.add_typed(card_id, text)
        elif found.state in ("proposed", "confirm"):  # no other agent speaks until this is answered
            store.add_typed(card_id, text)
            _again(store, found, "高級模式還在等你回答，想聊別的請先回答或打「停」。")
        else:
            return False
        return True


def _again(store: Store, found: Advanced, why: str) -> None:
    if found.state == "confirm":
        what = "回「可以」就寫入上面列的改動，回「不要」就不寫。"
    else:
        folders = "\n".join(f"- `{p}`" for p in found.wanted)
        what = f"要改下面的資料夾嗎？\n\n{folders}\n\n回「可以」就開始，回「不要」就不改它。"
    _ask(store, found.id, found.card_id, found.state, f"{why}\n\n{what}")


def _start(store: Store, found: Advanced, folders: list[str]) -> None:
    store.set_advanced(found.id, state="waiting", folders=folders, wanted=[], round=found.round + 1)


def _started(store: Store, card_id: int) -> list[Advanced]:
    """Those of the card, but for a button pressed with nothing typed after it: that hides nothing."""
    return store.advanced("card_id=? AND state NOT IN ('armed','off')", card_id)


def _undoable(store: Store, card_id: int) -> Advanced | None:
    found = _started(store, card_id)
    return found[-1] if found and found[-1].files and found[-1].state in ("done", "stopped", "failed") else None


def undo(store: Store, id: int) -> bool:
    with store.transaction():
        found = next(iter(store.advanced("id=?", id)), None)
        if not found or _undoable(store, found.card_id) != found:
            return False
        if on := current(store, found.card_id):
            if on.state != "armed":
                return False
            _close(store, on, "")
        store.set_advanced(id, state="undo", note="")
        return True


def propose(store: Store, card_id: int, folders: list[str]) -> None:
    """Folders the agent in the conversation thinks of: checked, then asked about. It cannot open anything."""
    with store.transaction():
        found = current(store, card_id)
        if found and found.state == "choosing" and folders:
            store.set_advanced(found.id, state="finding", wanted=folders)


def take(store: Store) -> dict | None:
    """The next thing for the user's computer. It asks only when it has nothing, so what was given before was lost."""
    with store.transaction():
        states = ("finding", "working", "writing", "undoing", *QUEUED)
        found = store.advanced(f"state IN ({','.join('?' * len(states))})", *states)
        if not found:
            return None
        one = found[0]
        state = QUEUED.get(one.state, one.state)
        if state != one.state:
            heard_to = store.typed(one.card_id)[-1:]
            store.set_advanced(one.id, state=state, **({"heard": heard_to[0][0] if heard_to else 0} if state == "working" else {}))
        return {"id": one.id, "key": one.key, "do": DOING[state], "round": one.round, "folders": one.folders,
                "wanted": one.wanted, "text": one.text, "said": [text for _, text in store.typed(one.card_id)][-60:]} | (
                    {"card": context(store, one.card_id)} if state == "working" else {})


def context(store: Store, card_id: int) -> dict:
    """The talk and what was made on this card, for the agent to read what a "yes" is about. Never the user's words
    as far as folders go: those are "said" alone. The newest is kept when there is too much."""
    room = CONTEXT

    def cut(text: str) -> str:
        nonlocal room
        text = text[:room]
        room -= len(text)
        return text

    made = []
    for a in reversed(store.artifacts(card_id)):
        if room:
            made.append({"title": a.title, "text": cut(a.body)} if a.kind != "file" else
                        {"title": a.title, "file": f"{a.repo}/{a.path}"})
    talk = []
    for t in reversed(store.turns(card_id)):
        if room:
            talk.append({"who": t.role, "text": cut(t.text)})
    return {"talk": talk[::-1], "made": made[::-1]}


def wanted(store: Store, id: int) -> bool:
    return bool(store.advanced("id=? AND state IN ('finding','working','writing','undoing')", id))


def _listed(folders: list[dict]) -> str:
    lines = []
    for f in folders:
        dirty = f["dirty"]
        note = f"（有還沒 commit 的修改：{'、'.join(dirty[:5])}{'…' if len(dirty) > 5 else ''}，可能會改到）" if dirty else ""
        lines.append(f"- `{f['path']}`{'（還沒有這個資料夾，開始時會新建）' if f['new'] else ''}{note}")
    return "\n".join(lines)


def _folders(value) -> list[dict]:
    return [{"path": clean(str(f.get("path")))[:500], "dirty": [clean(str(x))[:200] for x in f.get("dirty") or []][:50],
             "new": bool(f.get("new"))}
            for f in value or [] if isinstance(f, dict) and f.get("path")][:10]


def finish(store: Store, id: int, body: dict) -> None:
    said = lambda name, size: clean(str(body.get(name) or ""))[:size]  # noqa: E731
    with store.transaction():
        one = next(iter(store.advanced("id=?", id)), None)
        if not one or one.state not in ("finding", "working", "writing", "undoing"):
            return  # sent again, or stopped meanwhile
        if one.state == "finding":
            _found(store, one, _folders(body.get("folders")), said("error", 500), body.get("ask") is True)
        elif one.state == "undoing":
            done = body.get("state") == "undone"
            store.set_advanced(id, state="undone" if done else "done", note="" if done else said("note", 1000))
            _tell(store, one.card_id, "✓ 已退回，這次改的檔案放回原樣了。" if done else f"⚠ 沒有退回：{said('note', 1000)}")
        else:
            _worked(store, one, body, said)


def _found(store: Store, one: Advanced, folders: list[dict], error: str, unsure: bool = False) -> None:
    """unsure: the name of a new folder may have taken in words after it, so it is asked about first."""
    proposed = bool(one.wanted) or unsure and bool(folders)
    if error:
        store.set_advanced(one.id, state="stopped", note=error)
        _tell(store, one.card_id, f"⚠ 高級模式沒有開：{error}")
    elif not folders:
        if proposed:
            _close(store, one, "沒有找到可以改的資料夾")
        elif one.folders:
            _start(store, one, one.folders)
        else:
            _choose(store, one.id, one.card_id, "沒有寫要改哪個資料夾，由 agent 判斷。")
    elif proposed:
        _ask(store, one.id, one.card_id, "proposed", f"要用高級模式改下面的資料夾嗎？\n\n{_listed(folders)}\n\n回「可以」就開始。",
             wanted=[f["path"] for f in folders])
    else:
        added = [f for f in folders if f["path"] not in one.folders]
        _start(store, one, [*one.folders, *(f["path"] for f in added)])
        _tell(store, one.card_id, f"開始用高級模式，會改：\n\n{_listed(folders)}\n\n"
                                  f"先備份再改，不 commit、不 push、不部署。做完自動關閉；要中途停，打「停」或再按一次閃電。")


def _worked(store: Store, one: Advanced, body: dict, said) -> None:
    state = body.get("state")
    if state == "done" and body.get("config"):
        from app import userconfig  # it asks this module what is on

        # this agent has read files and the web: whatever it lists, the user says yes to it
        if note := userconfig.propose(store, one.card_id, body["config"], direct=False)[0]:
            _tell(store, one.card_id, note.strip())
    files = [{"path": clean(str(f.get("path")))[:500], "how": clean(str(f.get("how")))[:10]}
             for f in body.get("files") or [] if isinstance(f, dict)][:200]
    listed = lambda name: [clean(str(x))[:500] for x in body.get(name) or []][:20]  # noqa: E731
    kept = {"files": files or one.files, "diff": said("diff", 250_000) or one.diff}
    notes = []
    if listed("touched"):
        notes.append("改到了你還沒 commit 的內容：" + "、".join(listed("touched")))
    if listed("skipped"):
        notes.append("沒有寫進資料夾（密碼檔、git 或太大）：" + "、".join(listed("skipped")))
    notes = "".join(f"\n\n⚠ {x}" for x in notes)
    if state == "done":
        summary, tests = said("summary", 2000), said("tests", 2000)
        store.set_advanced(one.id, summary=summary, tests=tests, **kept)
        more = [id for id, _ in store.typed(one.card_id) if id > one.heard]
        report = f"{summary}\n\n測試：{tests or '沒有回報'}{notes}"
        if more:  # said while it worked
            _start(store, one, one.folders)
            _tell(store, one.card_id, f"這一步做好了：{report}\n\n接著看你剛才說的。")
        else:
            store.set_advanced(one.id, state="done")
            undoable = "改了什麼點「高級模式」那一行看；要還原就說「退回」。" if kept["files"] else "沒有改到檔案。"
            _tell(store, one.card_id, f"✓ 做完了：{report}\n\n{undoable}高級模式已關閉。")
    elif state == "need" and (folders := _folders(body.get("need"))):
        why = said("why", 300)
        _ask(store, one.id, one.card_id, "proposed", f"還需要改下面的資料夾：\n\n{_listed(folders)}\n\n"
             + (f"agent 說的原因：{why}\n\n" if why else "") + f"回「可以」就加進來接著做。{notes}",
             wanted=[f["path"] for f in folders], **kept)
    elif state == "confirm":
        why = [clean(str(x)) for x in body.get("why") or []]  # all of it: the yes is for what is shown
        _ask(store, one.id, one.card_id, "confirm", "寫進資料夾之前要先問你：\n\n" + "\n".join(f"- {x}" for x in why)
             + "\n\n程式差異在下面。回「可以」就寫入，回「不要」就不寫。", files=one.files, diff=said("diff", 250_000))
    elif state == "stopped":
        more = ""
        if half := said("unwritten", 250_000):  # to be looked at: none of it is in the folders
            before = f"{one.diff}\n" if one.diff else ""
            store.set_advanced(one.id, diff=f"{before}（以下是停下前改到一半、沒有寫進資料夾的部分）\n{half}")
            more = "停下前改到一半的部分沒有寫進資料夾，可以在下面的「看程式差異」看。"
        _close(store, one, said("note", 500) or "連線中斷", more)
    elif state == "later":
        _close(store, one, "Claude 的額度用完了")
    else:
        store.set_advanced(one.id, state="failed", note=said("note", 1000))
        _tell(store, one.card_id, f"⚠ 沒有做成：{said('note', 1000)}\n\n高級模式已關閉。")


def shown(store: Store, card_id: int) -> tuple[Advanced | None, bool]:
    """The newest of the card, and whether it can be taken back."""
    found = _started(store, card_id)
    return (found[-1] if found else None), bool(found and _undoable(store, card_id))
