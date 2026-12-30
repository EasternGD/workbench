"""A workbench with made-up cards, for trying a changed version: python -m app.sample

Nothing here reaches an agent, a database or another machine, so it opens without a password. The login page still
takes "trial": the steps of a trial are walked through it.
"""
import base64
import hashlib
import hmac
import json
import os
import struct
import tempfile
import time
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import uvicorn
from fastapi import FastAPI, Request

from app import changes, edits, events, sources
from app.artifacts import NewArtifact
from app.files import FileError
from app.lookups import improve
from app.main import start
from app.runclient import RunResult
from app.store import TZ, Store, stamp
from app.web import create_app, hash_password
from app.worker import SIGN_IN

PASSWORD = "trial"
STEPS = {"looks": True, "cannot": ["agent 看不看得懂附件：試用版只有固定回覆"], "steps": [
    {"do": "打開任何一張卡", "see": "輸入框左邊的附件按鈕變大", "wrong": "按鈕蓋到文字，或沒有變"},
    {"do": "按附件按鈕，選一張圖", "see": "輸入框上方出現縮圖", "wrong": "沒有反應，或整頁重新載入"}]}
# what a review found in something live: one question each, under 待決策事項
FOUND = {"found": [
    {"what": "按兩下「送出」會建立兩筆訂單", "example": "手滑連點一下，清單裡就多一筆一樣的", "how": "",
     "options": ["送出後先鎖住按鈕，回應來了才能再按", "送出前多問一次「確定嗎」，會多按一下", "把快速送出整個拿掉，回到原本的流程"]},
    {"what": "網路斷線時看起來像送出成功", "example": "在電梯裡按送出，其實沒有送到", "how": "",
     "options": ["沒送到就顯示失敗，讓你再按一次", "先存起來，連上線後自動補送"]}],
    "known": ["很久沒打開時，第一次送出會多等幾秒"]}
ABILITY = {"looks": False, "can": ["agent 可以自己下關鍵字，搜尋備份主機的 log"],
           "reach": ["備份主機的 ~/app/logs 和子資料夾，只能讀", "碰不到其他資料夾和其他主機"],
           "untested": ["沒有真的連過備份主機", "壓縮過的舊 log 搜不到"], "no_way_back": "",
           "review": {"high": ["關鍵字裡夾帶的指令會被執行"],
                      "known": ["中等：逾時會說成沒有找到", "輕微：一行超過 10,000 字時，只會說在哪裡"], "later": False},
           "check": {"setup": [{"do": "在自己的主機查詢清單加這一項", "paste": '"backup-logs": {"argv": ["ssh", "my-host"], "search": "~/app/logs"}'}],
                     "ask": "在備份主機的 log 搜尋 disk full", "do": "按「驗證」，看 agent 查到什麼", "see": "12 月 3 日 02:10 那一筆"}}


def picture(shade: int) -> bytes:
    """A plain grey one, in place of what the trial looked like."""
    part = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))  # noqa: E731
    return (b"\x89PNG\r\n\x1a\n" + part(b"IHDR", struct.pack(">IIBBBBB", 480, 320, 8, 0, 0, 0, 0))
            + part(b"IDAT", zlib.compress((b"\0" + bytes([shade]) * 480) * 320)) + part(b"IEND", b""))


def notebook() -> bytes:
    """Made up, with one of each thing a notebook can show."""
    said = lambda source: {"cell_type": "markdown", "source": source}  # noqa: E731
    ran = lambda source, *outputs: {"cell_type": "code", "source": source, "outputs": list(outputs)}  # noqa: E731
    shown = lambda data: {"output_type": "display_data", "data": data}  # noqa: E731
    heads = "".join(f'<th colspan="2">第 {n} 週 出貨統計</th>' for n in range(1, 7))
    subs = "<th>訂單 件數</th><th>退貨 件數</th>" * 6
    row = "".join(f"<td>{1200 + n * 37}</td><td>{n}</td>" for n in range(6))
    table = ('<style scoped>.dataframe th { color: red }</style><table class="dataframe"><thead>'
             f'<tr><th rowspan="2" valign="top">倉庫</th>{heads}</tr><tr>{subs}</tr></thead>'
             f"<tbody><tr><th>北區倉庫</th>{row}</tr><tr><th>南區倉庫</th>{row}</tr></tbody></table>")
    return json.dumps({"nbformat": 4, "metadata": {"language_info": {"name": "python"}}, "cells": [
        said("# 出貨分析\n\n這份是**虛構**的範例。\n\n## 資料\n\n- 兩個倉庫\n- 六週"),
        ran('import pandas as pd\n\n# 讀入範例資料\ndef load(path="orders.csv"):\n    return pd.read_csv(path, nrows=100)',
            {"output_type": "stream", "name": "stdout", "text": "讀到 100 列\n"},
            {"output_type": "stream", "name": "stderr", "text": "FutureWarning: 這是範例警告\n"}),
        ran("summary(df)", shown({"text/markdown": "### 小計\n\n| 倉庫 | 件數 |\n|---|---:|\n| 北區 | 1,200 |\n| 南區 | 980 |",
                                 "text/plain": "<IPython.core.display.Markdown object>"})),
        ran("df.head()", shown({"text/html": table, "text/plain": "純文字版"})),
        ran("plot(df)", shown({"image/png": base64.b64encode(picture(170)).decode(), "text/plain": "<Figure>"})),
    ]}).encode()


NOTE = """---
title: 最大回撤
tags:
  - 風險
  - 指標
aliases: [MDD, Max Drawdown]
updated: 2026-01-15
sources:
  - 虛構的投資入門書 第 3 章
  - "[[讀書筆記/風險管理]]"
related: "[[波動度]]"
---
# 最大回撤

這是**虛構的示範筆記**。最大回撤是淨值從高點跌到之後低點的最大跌幅，常和 [[夏普比率]]、[[風險指標/波動度|波動度]] 一起看。

## 怎麼算

1. 記下到目前為止的最高淨值
2. 算出現在比最高點低多少
3. 取整段期間最大的那個值

```python
drawdown = value / value.cummax() - 1  # 虛構範例
```

| 期間 | 高點 | 低點 | 回撤 |
|---|---:|---:|---:|
| 第一段 | 120 | 96 | -20% |
| 第二段 | 150 | 135 | -10% |

> 回撤 50% 之後，要漲 100% 才回得來。
"""
SCRIPT = """# 虛構的範例檔案
import csv

def total(path="orders.csv"):
    with open(path) as file:
        return sum(int(row["count"]) for row in csv.DictReader(file) if row["count"])
"""
CODE = """三種語言各一段，最後一段沒有標語言：

```python
def total(rows):  # 加總件數
    return sum(r["count"] for r in rows if r["count"] > 0)
```

```sql
SELECT warehouse, SUM(count) AS total FROM orders WHERE day >= '2026-01-01' GROUP BY warehouse;
```

```bash
for name in *.csv; do echo "處理 $name"; done  # 逐一處理
```

```
沒有標語言的區塊不上色
```"""
FILES = {("sample", "analysis.ipynb"): notebook, ("sample", "wiki/max-drawdown.md"): NOTE.encode,
         ("sample", "total.py"): SCRIPT.encode}


def read(repo: str, path: str) -> bytes:
    """The only files there are in the trial."""
    if (repo, path) not in FILES:
        raise FileError("missing")
    return FILES[repo, path]()


def fill(store: Store) -> None:
    def card(title: str, status: str, *said: tuple[str, str], reason: str = "") -> tuple[int, int]:
        id = store.create_card(title, "user")
        for role, text in said:
            turn = store.add_turn(id, role, text)
        store.set_status(id, status, "user", reason)
        return id, turn

    card("整理讀書筆記的標籤", "closed", ("user", "幫我整理"), ("agent", "已整理完 12 個標籤。"))
    card("示範：還沒登入帳號", "waiting", ("user", "我有哪些專案？"), ("agent", SIGN_IN))
    card("備份工作失敗", "failed", ("user", "每晚備份"), ("agent", "備份在 02:10 中斷：目的地磁碟空間不足。"), reason="磁碟空間不足")
    card("替範例專案補上測試", "suggest_close", ("user", "補測試"), ("agent", "新增 8 個測試，全部通過。"), reason="測試都過了")
    id, turn = card("比較三種壓縮格式", "waiting", ("user", "用範例檔案比較三種壓縮格式，該用哪一種？"), ("agent", """**用 B 就好**：不是最小，但快很多。

| 格式 | 大小 | 花費時間 |
|---|---:|---:|
| A | 9.1 MB | 24.8 秒 |
| B | 9.8 MB | 3.2 秒 |

```
python compare.py --formats A,B
```"""))
    store.add_artifact(turn, NewArtifact("csv", "每個檔案的結果", "檔案,A,B\n1,3.5,4.1\n2,5.6,5.7"))
    store.add_artifact(turn, NewArtifact("html", "比較報告", "<h1>比較報告</h1><p>用 B 就好。</p>"))
    store.add_artifact(turn, NewArtifact("file", "範例分析", repo="sample", path="analysis.ipynb"))
    store.set_rules({"allow": ["Bash(tools/host.py ro *)"], "ask": ["Bash(tools/host.py rw *)"]})
    store.add_request(id, "在 sample 跑這個指令", "上次的備份停在一半", "sample", "tools/host.py rw backup start", scope="once")
    store.add_proposal(id, "比較結果先寫結論", turn)
    failed, _ = card("找出備份失敗的原因", "waiting", ("user", "log 裡有沒有寫為什麼失敗"), ("agent", "要搜尋主機上的 log 才知道。"))
    command = "搜尋 ~/app/logs（含子資料夾，只搜 *.log；關鍵字和檔名由 agent 指定）：ssh my-host"
    about = "備份主機上的 log（可搜尋 *.log：附 find 與 files）"
    store.set_lookups([{"name": "backup-logs", "about": about, "command": command}])
    store.add_request(failed, "在 sample 跑這個指令", "原因只寫在主機的紀錄裡", "sample", "ssh my-host journalctl -n 200", scope="once")
    old, turn = card("會議室的預訂規則", "closed", ("user", "會議室怎麼訂"), ("agent", "超過 10 人要提前三天預訂。"))
    plan, turn = card("整理下週的會議資料", "waiting", ("user", "之前查過會議室的規定，找一下"), ("agent", "找到兩張，要用哪一張？"))
    for other in (old, card("換會議室的流程", "closed", ("user", "臨時要換"), ("agent", "當天更換要打分機。"))[0]):
        store.link(turn, other, "choose")
    # reminders and tracking: one that is due, one with news, one that waits for its time
    for mode, text, cron, said in (("remind", "看產業新聞並整理重點", "0 8 * * *", "**今天有兩則值得看**：\n\n1. 某廠公布下季展望\n2. 某標準改版，明年生效"),
                                   ("track", "某套件有沒有新版", "30 7 * * *", "3.2 版昨天發布，修了兩個安全問題。"),
                                   ("remind", "檢查憑證到期日", "0 9 * * 1", "")):
        store.add_schedule(mode, text, cron=cron, parent=plan)
        if said:
            own = store.children(plan)[-1].id
            store.add_turn(own, "schedule", f"{'提醒' if mode == 'remind' else '追蹤有新消息'}：{text}")
            store.add_turn(own, "agent", said)
            store.set_status(own, "waiting", "system")
    # one that is only on its date, for the calendar
    store.add_schedule("remind", "回覆場地報價", at=datetime.now(TZ) + timedelta(days=1), parent=plan)
    improve(store, id, "每張卡顯示花了多久", "看得出哪件事最久", "framework", level=2, level_why="要多記一個時間，是一般功能")
    # several under way at a time; no computer is connected here, so they stay as they are
    for about, more in (("附件按鈕放大", {"state": "ready", "slot": 1, "shown": "c1", "url": "http://127.0.0.1:8781"}),
                        ("列表可以用鍵盤選", {"state": "ready"}),
                        ("匯出成文字檔", {"doing": "building", "started_at": stamp()}),
                        ("附件按鈕換位置", {"after": [1]}),
                        ("搜尋備份主機的 log", {"state": "ready", "looks": 0, "told": ABILITY, "guarded": ["app/lookups.py"]}),
                        ("查主機可以多等一下", {"state": "unproven", "looks": 0, "told": ABILITY, "guarded": ["app/lookups.py"], "up": "c1",
                                        "live_at": stamp()}),
                        ("訂單加快速送出", {"state": "live", "looks": 0, "told": FOUND, "live_at": stamp()})):
        improve(store, id, about, "用起來比較順手", "framework")
        own = store.children(id)[-1].id
        store.settle_request(store.requests(own)[0].id, True)
        [change] = store.changes("card_id=?", own)
        turn = store.add_turn(own, "agent", "**已上線，等你確認**" if more.get("up") else "**上線後的審查找到問題。**請在下面決定。" if more.get("told") is FOUND else "**改好了，請看下面再決定。**") if more.get("state") else None
        diff = store.add_artifact(turn, NewArtifact("text", "程式差異", "+ 範例")) if turn else None
        store.set_change(change.id, planned=1, commit_id="c1", files=["app/static/style.css"], diff_id=diff, **{"told": STEPS, **more})
        if turn:
            store.set_shots(change.id, [picture(225), picture(205)] if more.get("looks", 1) else [])
            store.set_status(own, "waiting", "system")
            changes.ask_found(store, store.change(change.id), turn)  # nothing unless the review found something
    _, turn = card("示範：待決策事項", "waiting", ("user", "幫我安排每週的整理"), ("agent", "可以，有兩件事要你決定。"))
    store.add_asks(turn, [{"question": "整理哪一本行事曆？", "options": ["工作", "家庭"]},
                          {"question": "多久整理一次？", "options": ["每週", "每天"]}])
    _, turn = card("示範：閱讀 Markdown 筆記", "waiting", ("user", "讓我看看筆記打開的樣子"), ("agent", "這是一份虛構的筆記，點下面打開。"))
    store.add_artifact(turn, NewArtifact("file", "最大回撤筆記", repo="sample", path="wiki/max-drawdown.md"))
    _, turn = card("示範：程式碼上色", "waiting", ("user", "給我看幾段程式"), ("agent", CODE))
    store.add_artifact(turn, NewArtifact("file", "加總件數的程式", repo="sample", path="total.py"))
    settings(store)
    outside(store)
    calendar(store)
    edited(store)
    high(store)
    asked, turn = card("示範：另外開的卡", "waiting", ("user", "順便整理一下閱讀清單"), ("agent", "好，這件事另外開一張卡做。"))
    store.link(turn, store.create_card("整理閱讀清單", "agent", parent=asked), "opened")
    card("/do 這個 skill 有作用嗎？", "waiting", ("user", "/do 這個 skill 有作用嗎？"),
         ("agent", "有。打 /do 是請我考慮改工作台；像這句是在問問題，我直接回答，不開優化卡。"))
    memory = Path(os.environ.get("DATA_DIR") or ".") / "memory"
    if memory.is_dir():
        (memory / "notes.md").write_text("- 範例資料放在 sample 資料夾\n", encoding="utf-8")


def edited(store: Store) -> None:
    """A change to a repo that is done, and one that waits for a yes."""
    done = store.create_card("範例：改匯出的欄位", "user")
    store.add_turn(done, "user", "匯出的檔案加上日期欄位")
    store.add_request(done, "改 repo：sample", "", "sample", "在 total.py 的匯出加上日期欄位，跑 tests/test_total.py", scope="edit")
    store.settle_request(store.requests(done)[0].id, True)
    store.set_edit(store.edits("card_id=?", done)[0].id, state="done", summary="匯出多了一欄日期。",
                   tests="tests/test_total.py 共 3 項，全部通過", files=[{"path": "total.py", "how": "改"}],
                   diff="--- a/total.py\n+++ b/total.py\n@@ -1 +1 @@\n-columns = ['count']\n+columns = ['date', 'count']\n")
    store.add_turn(done, "agent", "✓ 改好了（sample），沒有 commit：匯出多了一欄日期。")
    store.set_status(done, "waiting", "system")
    asked = store.create_card("範例：改報表標題", "user")
    store.add_turn(asked, "user", "報表標題改成「每週出貨」")
    store.add_turn(asked, "agent", "只要改一個檔案，按同意就開始。")
    store.add_request(asked, "改 repo：sample", "", "sample", "把報表標題改成「每週出貨」，跑相關測試", scope="edit")
    store.set_status(asked, "waiting", "system")
    [request] = store.requests(asked)
    store.add_precheck(request.id, ["report.py"])
    store.prechecked(request.id, ["這個 repo 有不用問就能跑的指令：改好後先給你看程式差異，按確認才寫入"], False)
    review = store.create_card("範例：確認後寫入", "user")
    store.add_turn(review, "user", "加總時略過空白列")
    store.add_request(review, "改 repo：sample", "", "sample", "在 total.py 加總時略過空白列", scope="edit")
    store.settle_request(store.requests(review)[0].id, True)
    edits.take(store)
    [edit] = store.edits("card_id=?", review)
    edits.finish(store, edit.id, {"state": "review", "summary": "加總時會略過空白列。", "tests": "共 4 項，全部通過",
                                  "files": [{"path": "total.py", "how": "改"}], "risky": ["total.py"],
                                  "diff": "--- a/total.py\n+++ b/total.py\n@@ -1 +1 @@\n-total = sum(rows)\n+total = sum(r for r in rows if r)\n"})
    stopped = store.create_card("範例：沒改成時的選項", "user")
    store.add_turn(stopped, "user", "匯出的檔名加上月份")
    store.add_request(stopped, "改 repo：sample", "", "sample", "在 export.py 的檔名加上月份", scope="edit")
    [request] = store.requests(stopped)
    store.add_precheck(request.id, ["export.py"])
    edits.checked(store, request.id, {"blocked": "export.py 整個還沒 commit，改它不會寫回", "kind": "uncommitted"})


def high(store: Store) -> None:
    """高級模式: one that is done, one stopped because the agent was stuck, and one that waits for a yes.
    No computer is connected, so they stay."""
    done = store.create_card("範例：高級模式做完了", "user")
    store.add_typed(done, "用高級模式 ~/sample 讓加總略過空白列")
    store.add_advanced(done, "用高級模式 ~/sample")
    store.set_advanced(store.advanced("card_id=?", done)[-1].id, state="done", folders=["/home/demo/sample"],
                       summary="加總時會略過空白列。", tests="共 4 項，全部通過",
                       files=[{"path": "/home/demo/sample/total.py", "how": "改"}],
                       diff="--- total.py\n+++ total.py\n@@ -1 +1 @@\n-total = sum(rows)\n+total = sum(r for r in rows if r)\n")
    store.add_turn(done, "agent", "✓ 做完了：加總時會略過空白列。\n\n改了什麼看下面；要還原就說「退回」。高級模式已關閉。")
    store.set_status(done, "waiting", "system")
    stuck = store.create_card("範例：高級模式卡住停下", "user")
    store.add_typed(stuck, "用高級模式 ~/sample 把報表改成按月加總")
    store.add_advanced(stuck, "用高級模式 ~/sample")
    store.set_advanced(store.advanced("card_id=?", stuck)[-1].id, state="stopped", folders=["/home/demo/sample"],
                       note="agent 連續 15 分鐘沒有任何動作",
                       diff="（以下是停下前改到一半、沒有寫進資料夾的部分）\n--- report.py\n+++ report.py\n@@ -1 +1 @@\n"
                            "-rows = load()\n+rows = by_month(load())\n")
    store.add_turn(stuck, "agent", "高級模式關閉了（agent 連續 15 分鐘沒有任何動作）。資料夾沒有被改到。"
                                   "停下前改到一半的部分沒有寫進資料夾，可以在下面的「看程式差異」看。")
    store.set_status(stuck, "waiting", "system")
    asked = store.create_card("範例：高級模式問你", "user")
    store.add_typed(asked, "用高級模式把匯出修好")
    store.add_advanced(asked, "用高級模式把匯出修好")
    turn = store.add_turn(asked, "agent", "要用高級模式改下面的資料夾嗎？\n\n- `/home/demo/sample`\n\n回「可以」就開始。")
    store.set_advanced(store.advanced("card_id=?", asked)[-1].id, state="proposed", wanted=["/home/demo/sample"],
                       asked_turn=turn)
    store.set_status(asked, "waiting", "system")


def settings(store: Store) -> None:
    """Changes to the user's own settings: one waiting for a yes, one written."""
    asked = store.create_card("範例：幫我加一個固定查詢", "user")
    store.add_turn(asked, "user", "幫我加一個查 my-host 硬碟空間的固定查詢")
    store.add_turn(asked, "agent", "打算加下面這一行，按同意後寫入。")
    store.add_request(asked, "改個人設定", "", "", json.dumps([{"file": "lookups.json", "remove": [], "add": [
        '"disk": {"about": "my-host 的硬碟空間", "argv": ["ssh", "my-host", "df", "-h"]}']}], ensure_ascii=False), scope="config")
    store.set_status(asked, "waiting", "system")
    done = store.create_card("範例：個人用語改好了", "user")
    store.add_turn(done, "user", "幫我記一個用語：小綠就是範例專案")
    store.add_config(done, json.dumps([{"file": "personal-words.txt", "add": ["小綠"], "remove": []}], ensure_ascii=False))
    store.set_config(store.config_changes("card_id=?", done)[-1].id, state="done", done_at=stamp())
    store.add_turn(done, "agent", "✓ 個人設定改好了。改之前的內容有備份，要還原就說「退回」。")
    store.set_status(done, "waiting", "system")


def outside(store: Store) -> None:
    """A source waiting to be turned on, and a conversation one of its messages opened."""
    made_up = json.loads((sources.HERE / "airflow" / "sample.json").read_text(encoding="utf-8"))
    for days, event in zip((2, 1, 4), made_up):  # within the past month, whenever this runs
        event["time"] = (datetime.now(TZ) - timedelta(days=days)).isoformat()
    store.set_root("/srv/workbench")
    events.preview(store, "airflow", made_up)
    link = "http://airflow.example:8080/dags/nightly_export"
    first = events.clean_event(made_up[0] | {"key": "nightly_export", "title": "nightly_export 執行失敗", "link": link})
    card = store.create_card("nightly_export 匯出失敗", "user")
    store.add_turn(card, "external", events.text_of("airflow", first))
    store.add_turn(card, "agent", "**原因**：來源資料少了 `amount` 欄位，匯出到一半就停了。\n\n**建議**：改成缺欄位時補 0，再重跑一次。")
    store.add_turn(card, "agent", "✓ 已恢復\n\n" + events.text_of("airflow", events.clean_event(
        made_up[1] | {"key": "nightly_export", "title": "nightly_export 已恢復", "body": "", "status": "resolved",
                      "link": link})))
    store.set_status(card, "suggest_close", "system", "已恢復")


def calendar(store: Store) -> None:
    """Events of a calendar source: a past one, today's (only shown), a repeating one, and one whose conversation is open."""
    made_up = json.loads((sources.HERE / "calendar" / "sample.json").read_text(encoding="utf-8"))
    now = datetime.now(TZ)
    today = now.astimezone(events.TAIPEI)
    items = []
    for event in made_up:
        day = (today + timedelta(days=event["days"])).date().isoformat()
        all_day = event.get("all_day", False)
        items.append(event | {"start": day if all_day else f"{day}T{event['time']}:00+08:00", "all_day": all_day})
    store.save_source("calendar", state="on", enabled_at=stamp())
    events.snapshot(store, "calendar", {"from": today.date().replace(day=1).isoformat(), "label": "範例行事曆", "items": items}, now)
    dentist = store.occurrences("event_id='sample-dentist'")[0]
    events.rule(store, [{"event": dentist.series_id, "days": 7}])
    store.note("found:calendar", [{"repo": "my-calendar", "tool": "my-calendar"}])
    asked = store.create_card("範例：接上我的行事曆", "user")
    store.add_turn(asked, "user", "接上我的行事曆")
    store.add_turn(asked, "agent", "找到一個行事曆工具，要填的內容如下。")
    events.propose(store, asked, {"source": "calendar", "repo": "my-calendar", "tool": "my-calendar", "label": "範例行事曆"})
    store.set_status(asked, "waiting", "system")
    for message, card in events.due(store, now):
        store.add_turn(card, "agent", "出發前準備好健保卡；診所要提早 10 分鐘報到。")
        store.finish_message(message, card)
        store.set_status(card, "waiting", "system")


def answer(prompt: str, session_id=None, **_) -> RunResult:
    time.sleep(2)  # long enough to see that it is working
    if "只輸出 JSON" in prompt:  # which card a message belongs to: a new one
        return RunResult(True, "{}")
    images = prompt.count("\n/images/")
    typed = prompt.partition("## 本次訊息（來源：user）\n")[2].split("\n\n")[0]
    if typed.startswith("/do "):  # no judgement here: a question mark makes it a question
        if typed.rstrip().endswith(("?", "？")):
            return RunResult(True, "這是試用版的固定回覆：這句是問題，直接回答，不開優化卡。", "trial")
        return RunResult(True, '好，開始做。\n\n```actions\n{"use": "do"}\n```', "trial")
    return RunResult(True, f"這是試用版的固定回覆，沒有真的 agent。{f'收到 {images} 張圖片。' if images else ''}", "trial")


def trial_app(store: Store, data: Path) -> FastAPI:
    """The page with every request taken as logged in. Only here: app/web.py asks as it always does."""
    secret = os.urandom(32).hex()
    app = create_app(store, hash_password(PASSWORD), secret, memory=data / "memory", files=SimpleNamespace(get=read))

    @app.middleware("http")
    async def logged_in(request: Request, call_next):
        expires = str(int(time.time()) + 60)
        signature = hmac.new(secret.encode(), expires.encode(), hashlib.sha256).hexdigest()
        # added after what the browser sent: the last of a name counts
        sent = request.headers.get("cookie", "")
        request.scope["headers"] = [(k, v) for k, v in request.scope["headers"] if k != b"cookie"] + [
            (b"cookie", f"{sent}; wb={expires}.{signature}".encode("latin-1"))]
        return await call_next(request)

    return app


def main() -> None:
    data = Path(os.environ.get("DATA_DIR") or tempfile.mkdtemp())
    (data / "memory").mkdir(parents=True, exist_ok=True)
    store = Store(str(data / "workbench.db"))
    if not store.open_cards():
        fill(store)
    start(store, SimpleNamespace(online=lambda: True, run=answer), data / "backup")
    app = trial_app(store, data)
    # a socket file where there is no network, with app/gate.py in front
    where = {"uds": os.environ["SOCKET"]} if os.environ.get("SOCKET") else {"host": "127.0.0.1", "port": 8000}
    uvicorn.run(app, access_log=False, **where)


if __name__ == "__main__":
    main()
