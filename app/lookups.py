"""What the user's computer runs for the agent: commands, by the rules of the user's own Claude Code settings, and searches
of the folders on a list. Both are files on that computer; the agent can read neither, and changes nothing in them."""
from dataclasses import replace

from app.actions import parse_actions
from app.changes import known, open_change
from app.permits import decide, grantable
from app.recall import RULE as RECALL
from app.recall import look
from app.runclient import Run, RunResult
from app.store import Store, first_line

MAX_ROUNDS = 5  # answers per message, so that an agent cannot go on asking
MAX_SEARCHES = 5  # of one folder in one round
MAX_ANSWER_SEARCHES = 10  # for one answer: at 30 KB each (runner/worker.py), 300 KB in all
RULE = """## 跑指令與主機查詢
你自己沒有終端機，也連不到別的主機。需要時由系統在使用者的電腦上代跑，再把結果交給你回答一次。
不要叫使用者自己跑指令再貼回來，也不要只說查不到。在 actions 加上：
 "lookups": [{{"run": "tools/host.py ro status", "in": "repo 名稱", "why": "一句話說明為什麼需要"}}]
- in 是 /repos 下的資料夾名稱，指令在那個 repo 裡跑。先讀那個工具的說明或程式，確定有這個用法再寫
- 一次一個完整指令，不經過 shell：不能有 ; | & < > ` $() 或換行。一次最多 5 個，回答一則訊息合計最多 10 個
- 能不能跑，看使用者的 Claude Code 權限設定：
{rules}
  允許的，系統直接跑。要問的和沒寫到的，系統會在卡片上問使用者，同意只算那一次；回覆裡先寫目前查到的和缺什麼，不要說已經同意。
  禁止的不會跑，不要換個寫法再試。使用者不在場（到時間的提醒或追蹤）只能跑允許的
- 放權（以後都不用問）只有一種做法：使用者要求、或同一類指令一直要問時，在 lookups 附上
  {{"permit": "Bash(tools/host.py ro *)", "why": "一句話說明放行後能做什麼"}}
  一條一項，範圍越小越好；卡片上會原樣列出，使用者按同意後，系統寫進權限設定的 allow。
  不要叫使用者自己改設定，也不要說你已經寫好；寫入的結果系統會交給你。「要問」和「禁止」的規則比 allow 優先，這個做法改不了它們
- 能唯讀就用唯讀的。會改變狀態的指令，只有使用者在本次訊息裡要求時才提出
另外有這些可以直接查的項目，用 "name" 點名：
{list}
- 說明寫「可搜尋」的項目：同一個物件再附 "find"（要找的字，照字面比對、不是正規式，不分大小寫；多個用 | 隔開，有一個就算）和 "files"（只比對檔名，例如 *job*；不給就是全部），
  子資料夾一起找。一次最多 5 組，回答一則訊息合計最多 10 組；只搜說明裡列的檔案類型；找不到或太多就換關鍵字、縮小檔名再查。
  結果照檔案的修改時間由舊到新；太長時留下最新的，所以找「最近一次」看最後面就好，不用再查一次
  憑證檔和含私鑰的檔案不搜；認得出含密碼的行不列出
- 要系統去查或跑時，只要附上 lookups，其他動作留到看過結果再做
- 上面都做不到，或工作台缺功能：系統會問使用者要不要做，不要在回覆裡重寫一次內容。寫成：
 "lookups": [{{"want": "需要的能力，範圍越小越好", "why": "…", "scope": "personal", "here": true}}]
  scope 只有兩種。personal：改使用者自己的設定就做得到（repo 清單、個人用語、固定查詢、repo 說明、非密碼的設定這五種直接照「改工作台的個人設定」用 config，不用 want）；只是要多跑一種指令時用 run 提出，要放權用 permit。
  scope 是 framework 時一定附 "level" 和 "level_why"：依預計改到的地方建議實作等級，照最嚴的那一級。
  1：放權、登入、密碼、背景程式、部署、資料庫、把內容變成網頁的程式；3：只改樣式或畫面上的文字；2：其他。
  level_why 用一句白話寫原因，例如「只改畫面文字」
  here 一定要寫。true：使用者自己開口要這項功能或改善（例如「可以加…嗎」「能不能…」），直接在這張卡做。
  false：使用者問的是別的事，是你回答時才發現缺這個，系統會另開一張卡
  framework：非改工作台的程式不可，例如工作台沒有的功能或畫面，會影響所有使用的人。先想個人設定做不做得到，做不到才用 framework
- 使用者說過不要的：除非他這次改口，不要再提"""
MORE = """你要的資料在這則訊息最後。用它回答原本的問題；使用者看不到你上一則回覆。
第一句就直接回答，再引用最關鍵的幾行。不要說明查詢過程；只有會改變答案的不確定才寫，一句就好。
如果結果顯示查詢失敗，就照實說失敗的原因。"""


def rule(store: Store) -> str:
    listed, rules = [f"- {x.name}：{x.about}" for x in store.lookups()], store.rules()
    said = [f"  {name}：{'、'.join(rules[kind]) or '（沒有）'}" for kind, name in (("allow", "允許"), ("ask", "要問"), ("deny", "禁止"))]
    return RULE.format(list="\n".join(listed) or "（目前沒有）", rules="\n".join(said)) + known(store) + "\n\n" + RECALL


def ask(store: Store, run: Run, prompt: str, session_id: str | None = None,
        first: dict[str, str] | None = None, images: list[str] = (), card_id: int = 0,
        used: list[int] | None = None, asked: list[dict] | None = None, no_run: bool = False) -> RunResult:
    """Run the agent, and again with the results whenever it names something it may have.

    used: gets the old cards that were read. asked: gets what was looked up last.
    no_run: only what is on the list, not commands of its own, whatever the permission settings allow.
    """
    more = {"images": images} if images else {}
    result = run(prompt, session_id=session_id, **more, **({"lookups": first} if first else {}))
    ran = [result.ran]
    last = first or {}
    searches = MAX_ANSWER_SEARCHES - _count(first or {})  # still to be had
    for _ in range(MAX_ROUNDS - 1):
        if not result.ok:
            break
        found = parse_actions(result.text)[1]
        ready = _ready(store, [x for x in found.lookups if not (no_run and "run" in x)], searches,
                       # just agreed to: the computer has not reported its rules since
                       [x["permit"] for x in (first or {}).values() if _permits(x)])
        searches -= _count(ready)
        if not ready and not found.recall:
            break
        again = MORE if result.session_id else f"{prompt}\n\n{MORE}"
        if found.recall:
            old, read = look(store, card_id, found.recall)
            again += "\n\n" + old
            if used is not None:
                used += [id for id in read if id not in used]
        result = run(again, session_id=result.session_id, **more, **({"lookups": ready} if ready else {}))
        ran.append(result.ran)
        last = ready or last
    if asked is not None:
        asked[:] = [query for name, x in last.items() for query in (
            [] if _permits(x) else
            [{"run": x["run"], "in": x["in"]}] if _runs(x) else
            [{"name": name, **q} for q in (x["queries"] if isinstance(x, dict) else [{}])])]
    return replace(result, ran="".join(ran).strip())


def _runs(value) -> bool:
    return isinstance(value, dict) and "run" in value


def _permits(value) -> bool:
    return isinstance(value, dict) and "permit" in value


def _count(ready: dict) -> int:
    return sum(1 if _runs(x) else len(x["queries"]) for x in ready.values() if isinstance(x, dict) and not _permits(x))


def agreed(store: Store, card_id: int) -> dict:
    """The commands and rules the user just said yes to. That holds for one time: the computer keeps count by the number."""
    # rules first: a command agreed to along with them does not depend on them, one asked for later may
    return {f"放行 {g.command}" if g.scope == "permit" else _title(g.name, g.command):
            {"permit": g.command, "yes": g.id} if g.scope == "permit" else {"run": g.command, "in": g.name, "yes": g.id}
            for g in sorted(store.agreed_runs(card_id), key=lambda g: g.scope != "permit")}


def _title(repo: str, command: str) -> str:
    return f"{repo}$ {command}"


def again(store: Store, card_id: int, text: str, day: str) -> dict:
    """The same question on the same card and day: what was looked up for it, as far as it is still allowed."""
    return _ready(store, store.kept_lookups(card_id, text, day), MAX_ANSWER_SEARCHES)


def _ready(store: Store, wanted: list[dict], searches: int, permitted: list[str] = ()) -> dict:
    """What can go to the computer now; for a search also what to look for."""
    ready: dict = {}
    allowed, rules, runs = {x.name: x.command for x in store.lookups()}, store.rules(), 0
    rules = {**rules, "allow": [*rules["allow"], *permitted]}
    for item in wanted:
        if command := item.get("run"):
            # one that is forbidden or no plain command goes along too: the computer says why it does not run it
            title = _title(item.get("in", ""), command)
            if title not in ready and runs < MAX_SEARCHES and searches > 0 and decide(command, rules) != "ask":
                ready[title] = {"run": command, "in": item.get("in", "")}
                runs, searches = runs + 1, searches - 1
            continue
        if (name := item.get("name")) not in allowed:
            continue
        if query := {k: item[k] for k in ("find", "files") if k in item}:
            if not isinstance(ready.get(name), dict):
                ready[name] = {"command": allowed[name], "queries": []}
            if len(ready[name]["queries"]) < MAX_SEARCHES and searches > 0:
                ready[name]["queries"].append(query)
                searches -= 1
            else:
                ready[name]["skipped"] = ready[name].get("skipped", 0) + 1
        else:
            ready.setdefault(name, allowed[name])
    return ready


def request(store: Store, card_id: int, wanted: list[dict], by_user: bool, present: bool = False) -> None:
    """Put on the card what the user has to decide. present: the user said something or agreed to something just now."""
    offered, rules = {x.name for x in store.lookups()}, store.rules()
    asked: set[str] = set()
    for item in wanted:
        if len(asked) >= 5 and not item.get("want"):  # a card that was said to be opened is never left out
            continue
        if rule := item.get("permit"):
            if rule not in asked and (by_user or present) and grantable(rule) and rule not in rules["allow"]:
                asked.add(rule)
                store.add_request(card_id, "以後直接跑符合這條規則的指令，不再問你", item.get("why", ""), "", rule, scope="permit")
        elif command := item.get("run"):
            title = _title(item.get("in", ""), command)
            if title not in asked and (by_user or present) and decide(command, rules) == "ask":
                asked.add(title)
                store.add_request(card_id, f"在 {item.get('in') or '（沒有寫 repo）'} 跑這個指令", item.get("why", ""),
                                  item.get("in", ""), command, scope="once")
        elif item.get("name") in offered:
            continue
        elif item.get("want"):
            asked.add(item["want"])
            improve(store, card_id, item["want"], item.get("why", ""),
                     "framework" if item.get("scope") == "framework" else "personal", here=by_user and "here" in item,
                    level=item.get("level", 0), level_why=item.get("level_why", ""))


def improve(store: Store, card_id: int, about: str, why: str, scope: str, here: bool = False,
            level: int = 0, level_why: str = "") -> None:
    """An improvement gets a card of its own, unless this is one with nothing left to decide.

    here: the user asked for it in this conversation, which becomes the card of all of these. Only one at a time is built."""
    there = [w.card_id for w in store.wishes() if (w.about, w.scope) == (about, scope)]
    if scope == "framework":
        there += [c.card_id for c in store.changes("state NOT IN ('live','dropped')") if c.about == about]
    if there:  # not opened twice: a link under the reply leads to the one there is
        replies = [t.id for t in store.turns(card_id) if t.role == "agent"]
        if replies and there[0] != card_id:
            store.link(replies[-1], there[0], "joined")
        return
    if here and store.get_card(card_id).kind == "talk":
        store.make_improvement(card_id)
    if store.get_card(card_id).kind != "improve" or store.requests(card_id) and not here or open_change(store, card_id):
        card_id = store.create_card(first_line(about), "agent", "improve", card_id)
        store.add_turn(card_id, "agent", "\n\n".join(filter(None, [about, why])))
        store.set_status(card_id, "waiting", actor="system")
    store.add_request(card_id, about, why, scope=scope, level=level, level_why=level_why)
