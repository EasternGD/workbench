"""Changes to the user's own settings: listed by the agent, agreed to on a card, written by runner/userconfig.py.

This side keeps track and tells the user. Only what the user typed, or agreed to, leads to one.
"""
import json
from pathlib import Path

from app import advanced, configrules
from app.actions import clean
from app.store import Store, stamp

SCOPE = "config"
BUSY = {"waiting": "writing", "undo": "undoing"}
RULE = """## 改工作台的個人設定
使用者要你「幫我加」「幫我改」「幫我拿掉」可讀的 repo、個人用語、固定查詢、repo 說明或設定時，不要叫他自己貼指令、也不要開卡，在 actions 加上：
 "config": [{"file": "repos.txt", "add": ["名稱 ~/資料夾"], "remove": ["名稱"]}]
file 只有五個，add、remove 一個元素是一行：
- repos.txt（可讀的 repo 清單）：add「名稱 資料夾路徑」（同名就換掉），remove 寫名稱
- personal-words.txt（個人用語）：add、remove 寫那個詞
- lookups.json（固定查詢）：add「"名稱": {"about": "說明", "argv": ["ssh", "my-host", "uptime"]}」（可另加 search、types；同名就換掉），remove 寫名稱
- repo-map.md（repo 說明）：add、remove 寫整行
- settings.env（非密碼的設定）：add「KEY=值」，remove 寫 KEY
系統會把這幾行列給使用者看，他按同意才寫入（高級模式中，不會讓你看到或做到更多的可以直接寫）；寫入前備份，不正常會自動還原，使用者說「退回」可以還原。
回覆只說打算改什麼，不要說已經改了。只有使用者在本次訊息裡自己要求時才提出。密碼、金鑰、工作台的程式、整個家目錄一律不行。"""


def propose(store: Store, card_id: int, value, direct: bool) -> tuple[str, bool]:
    """direct: what shows the agent no more needs no yes. Returns what to add to the reply, and whether it goes on."""
    changes = configrules.normalize(value)
    if not changes:
        return "", False
    if why := configrules.wrong(changes):
        return f"\n\n⚠ 個人設定沒有改：{why}。", False
    text = json.dumps(changes, ensure_ascii=False)
    if direct and not configrules.more(changes):
        store.add_config(card_id, text)
        return "", True
    store.add_request(card_id, "改個人設定", "", "", text, scope=SCOPE)
    return "", True


def take(store: Store) -> dict | None:
    """The next thing for the user's computer. It asks only when it has nothing, so what was given before was lost."""
    with store.transaction():
        found = (store.config_changes("state IN ('writing','undoing')")
                 or store.config_changes("state IN ('waiting','undo')"))
        if not found:
            return None
        one = found[0]
        state = BUSY.get(one.state, one.state)
        store.set_config(one.id, state=state)
        return {"id": one.id, "key": one.key, "do": "undo" if state == "undoing" else "write",
                "changes": json.loads(one.changes), "yes": bool(one.yes)}


def _listed(changes: str) -> str:
    return "\n".join(f"- {name}｜{how}：`{line}`" for name, how, line in configrules.lines(json.loads(changes)))


def finish(store: Store, id: int, body: dict, memory: Path) -> None:
    with store.transaction():
        one = next(iter(store.config_changes("id=?", id)), None)
        if not one or one.state not in BUSY.values():
            return  # sent again
        state, note = body.get("state"), clean(str(body.get("note") or ""))[:1000]
        if one.state == "undoing":
            done = state == "undone"
            store.set_config(id, state="undone" if done else "done", note="" if done else note)
            turn = "✓ 已退回，個人設定放回原樣了。" if done else f"⚠ 沒有退回：{note}"
        elif state == "done":
            store.set_config(id, state="done", note=note, done_at=stamp())
            turn = (f"✓ 個人設定改好了：\n\n{_listed(one.changes)}\n\n{note}{chr(10) * 2 if note else ''}"
                    "改之前的內容有備份，要還原就說「退回」。")
        else:
            state = "failed"
            store.set_config(id, state=state, note=note)
            turn = f"⚠ 個人設定沒有改：{note}"
        if state in ("done", "undone"):  # what the agent reads is the center's copy
            if isinstance(body.get("map"), str) and memory.is_dir():
                (memory / "repo-map.md").write_text(body["map"][:200_000], encoding="utf-8")
            if isinstance(body.get("lookups"), list):
                store.set_lookups(body["lookups"])
        store.add_turn(one.card_id, "agent", turn)
        store.set_session(one.card_id, None)  # the next answer reads what happened
        store.set_status(one.card_id, "waiting", actor="system")


def undo(store: Store, id: int) -> bool:
    with store.transaction():
        if not store.config_changes("id=? AND state='done'", id):
            return False
        store.set_config(id, state="undo", note="")
        return True


def said_undo(store: Store, card_id: int, text: str) -> bool:
    """「退回」 typed on a card where a change to the settings is the newest thing that can go back."""
    if text.strip().rstrip("。.!！ ") != "退回":
        return False
    with store.transaction():
        found = store.config_changes("card_id=? AND state='done'", card_id)
        if not found or (on := advanced.current(store, card_id)) and on.state != "armed":
            return False
        last = max(found, key=lambda c: c.done_at)
        later = (store.edits("card_id=? AND state='done' AND created_at>?", card_id, last.done_at)
                 or store.advanced("card_id=? AND created_at>? AND files!='[]'", card_id, last.done_at)
                 or store.changes("card_id=? AND live_at>?", card_id, last.done_at))
        if later:
            return False
        store.add_typed(card_id, text)
        return undo(store, last.id)


def progress(store: Store, card_id: int) -> str:
    """For the agent that answers on this card."""
    states = {"waiting": "排隊中", "writing": "正在寫入", "done": "寫好了", "failed": "沒寫成", "undo": "正在退回",
              "undoing": "正在退回", "undone": "已退回"}
    listed = [f"{_listed(c.changes)}\n  {states[c.state]}。{c.note}".rstrip() for c in store.config_changes("card_id=?", card_id)]
    return "## 這張卡改個人設定的紀錄\n" + "\n".join(listed) if listed else ""
