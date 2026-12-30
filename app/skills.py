"""Skills: what the user can name with "/name". Every one goes through here, and a new one only has to be listed below.

Naming one does not run it. The agent that answers reads the words first and says whether it is to be used; this side
decides what that may do: only the user's own typed words count, what runs gets those words and nothing the agent wrote,
and one that changes things is offered for a yes when the user did not name it.
"""
import re
from collections.abc import Callable
from dataclasses import dataclass

from app import changes
from app.lookups import improve
from app.store import Store, first_line


@dataclass(frozen=True)
class Skill:
    name: str
    about: str  # for the agent: what it is for
    changes: bool  # changes something, goes live or sends data out
    run: Callable[[Store, int, list[str]], str]  # card, what the user typed; says what is to be added to the reply
    check: Callable[[str], object] = lambda rest: None  # raises NotNow for what can be refused at once
    ready: Callable[[list[str]], bool] = lambda said: True  # is there enough to go on with
    offer: Callable[[Store, int, str], None] | None = None  # asks for a yes; one that changes things needs it


COMMAND = re.compile(r"/(?:workbench:)?([a-z][\w-]*)(?:\s+(.*))?", re.S)
MARK = re.compile(r"^↳ 說清楚後就直接用 /[\w-]+，不會再問一次。$", re.M)


def mark(name: str) -> str:
    """Under a reply that asks what was meant: the answer to it needs no further yes."""
    return f"↳ 說清楚後就直接用 /{name}，不會再問一次。"


def called(text: str) -> tuple[Skill, str] | None:
    """The skill the message names, and the rest of it."""
    found = COMMAND.fullmatch(text.strip())
    return (SKILLS[found[1]], (found[2] or "").strip()) if found and found[1] in SKILLS else None


def pending(store: Store, card_id: int, turn_id: int, text: str) -> list[str]:
    """What the user typed for the skill named now, or named before and still being made clear. Empty: none was."""
    said, turns = [text], [t for t in store.turns(card_id) if t.id < turn_id]
    while not called(said[0]):
        if not (len(turns) >= 2 and turns[-1].role == "agent" and MARK.search(turns[-1].text) and turns[-2].role == "user"):
            return []
        said.insert(0, turns[-2].text)
        turns = turns[:-2]
    return said


def rule(said: list[str]) -> str:
    listed = "\n".join(f"- {s.name}：{s.about}{'（會改東西）' if s.changes else ''}" for s in SKILLS.values())
    now = (f"使用者{'這次' if len(said) == 1 else '先前'}打了 /{called(said[0])[0].name}"
           f"{'' if len(said) == 1 else '，你問清楚後，這是回答'}。" if said else "使用者這次沒有打 /名稱。")
    return f"""## Skill
{listed}
打 /名稱 只代表優先考慮用它。先看文字想做什麼，再決定：
- 是問題：直接在對話裡回答，不加 use，也不要用 want 提出改善
- 看不出要做什麼：先問清楚。使用者打了 /名稱 時，在 actions 加 "unclear": "名稱"
- 確定要用：在 actions 加 "use": "名稱"，回覆一句話就好，不要再問一次。系統用使用者打的原文開始做，你不用改寫任務
- 用 do 時（包括下面的建議使用），一起附 "level" 和 "level_why"（一句白話原因，例如「只改畫面文字」）：依預計改到的地方，
  1 是放權、登入、密碼、背景程式、部署、資料庫、把內容變成網頁的程式；3 是只改樣式或畫面文字；其他是 2
- 別的 skill 比較適合：說明原因，"use" 那一個
- 沒打 /名稱但明顯適合：可以加 "use"。會改東西的，系統會先問使用者，你不要自己再問
{now}"""


def _asked(said: list[str]) -> tuple[int, str]:
    """The level and the task, over all the user typed for it."""
    level, tasks = 0, []
    for text in said:
        rest = found[1] if (found := called(text)) else text.strip()
        if found:
            given, rest = changes.level_and_task(rest)
            level = given or level
        tasks.append(rest)
    return level, "\n\n".join(filter(None, tasks))


def _do(store: Store, card_id: int, said: list[str], suggest: tuple[int, str]) -> str:
    level, task = _asked(said)
    # a conversation about nothing else becomes the card of it, under the task's name
    if store.get_card(card_id).kind == "talk" and sum(t.role == "user" for t in store.turns(card_id)) == len(said):
        store.turn_into(card_id, "improve", first_line(task))
    return "" if changes.order(store, level, task, card_id, said=True, suggest=suggest) == card_id else "✓ 另開了一張優化卡在做。"


def _offer_do(store: Store, card_id: int, text: str, suggest: tuple[int, str]) -> None:
    improve(store, card_id, " ".join(text.split())[:200], text, "framework", here=True,  # with a 「開始做」 button
            level=suggest[0], level_why=suggest[1])


SKILLS = {s.name: s for s in [
    Skill("do", "改工作台這個程式本身（功能、畫面、文字）。可寫成 /do 3 要做什麼，數字是使用者指定的等級", changes=True,
          run=_do, check=changes.level_and_task, ready=lambda said: bool(_asked(said)[1]), offer=_offer_do),
]}


def act(store: Store, card_id: int, text: str, said: list[str], use: str | None,
        suggest: tuple[int, str] = (0, "")) -> str | None:
    """What the agent said to use, and the level it suggests. None: there is not enough to go on with."""
    if not (skill := SKILLS.get(use or "")):
        return ""
    if skill.changes and not said:
        skill.offer(store, card_id, text, suggest)
        return ""
    said = said or [text]
    return skill.run(store, card_id, said, suggest) if skill.ready(said) else None
