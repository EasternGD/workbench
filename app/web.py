"""The workbench page: cards on the left, one conversation on the right."""
import hashlib
import hmac
import json
import os
import re
import time
import traceback
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from app import advanced, agenda, changes, configrules, edits, events, skills, talk, userconfig
from app.accounts import Accounts
from app.actions import CODE, answers_message
from app.artifacts import FRAME, KINDS, is_page, label, mark, to_html
from app.broker import Broker
from app.files import FileError, Files
from app.highlight import coloured
from app.images import DAYS, MAX_BYTES, MAX_COUNT, NO_TEXT, TYPES
from app.images import kind as image_kind
from app.memory import forget, keep, remembered
from app.render import render
from app.store import KIND, TZ, Card, Schedule, Store, first_line, stamp
from app.when import ago, every, moment
from app.worker import SIGN_IN

HERE = Path(__file__).parent
# one day over a year: renewed at most once a day, so a year without use is still covered. Browsers keep 400 days at most
SESSION_SECONDS = 366 * 24 * 3600
RENEW_SECONDS = 24 * 3600
CSP = "default-src 'self'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; frame-src 'self'; base-uri 'none'"
# for pages the agent or a file supplied: nothing runs, loads, submits or navigates
CLOSED = ("sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; form-action 'none';"
          " base-uri 'none'; frame-ancestors 'self'")
FRESH = {"Cache-Control": "no-store"}  # a file is read again each time, and never kept

TOO_BIG = f"圖片太大，每張上限 {MAX_BYTES // 1_000_000} MB"
WHY = {"offline": "電腦沒有連線，連上後才能打開這個檔案。", "missing": "找不到這個檔案，可能已經移動或刪除。",
       "hidden": "已遮住：這個檔案含有或可能含有憑證。", "too_big": "檔案太大（上限 10 MB），請直接在電腦上打開。",
       "busy": "電腦正在忙，請稍後再試一次。", "failed": "讀取時出錯，請看電腦端的紀錄。"}


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{digest.hex()}"


def version(questions: list[dict]) -> str:
    """Which questions and options a page showed. Empty: none."""
    return hashlib.sha256(json.dumps(questions).encode()).hexdigest()[:16] if questions else ""


def create_app(store: Store, password_hash: str, secret: str, memory: Path = Path("/memory"),
               broker: Broker | None = None, worker_token: str = "", files: Files | None = None,
               accounts: Accounts | None = None) -> FastAPI:
    if memory.is_dir():
        try:
            keep(store, memory)  # what was still being asked about
        except Exception:
            traceback.print_exc()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["render"] = render
    templates.env.filters.update(ago=ago, every=every, moment=moment)
    templates.env.filters["config_lines"] = lambda text: configrules.lines(json.loads(text))
    templates.env.globals["label"] = label
    templates.env.globals["IMAGE_DAYS"] = DAYS
    templates.env.globals["KIND"] = KIND
    templates.env.globals["SIGN_IN"] = SIGN_IN
    templates.env.filters["connect_lines"] = lambda text, name: events.connect_lines(name, text)
    templates.env.globals["SCOPE"] = {"personal": "個人設定", "framework": "框架"}
    templates.env.globals["suggested"] = changes.suggested
    templates.env.globals["LEVELS"] = changes.LEVELS
    templates.env.globals["ROLE"] = {"user": "你", "agent": "工作台", "schedule": "排程", "grant": "你", "advanced": "工作台",
                                     "external": "外部訊息"}
    # part of the address of our own files, so that no browser mixes versions
    templates.env.globals["VERSION"] = hashlib.sha256(
        b"".join(p.read_bytes() for p in sorted((HERE / "static").iterdir()))).hexdigest()[:12]

    def sign(expires: str) -> str:
        return hmac.new(secret.encode(), expires.encode(), hashlib.sha256).hexdigest()

    def login_left(request: Request) -> float:
        """Seconds the login of this browser still lasts; 0 when it has none."""
        expires, _, signature = request.cookies.get("wb", "").partition(".")
        if not expires.isdigit() or not hmac.compare_digest(signature, sign(expires)):
            return 0
        return max(int(expires) - time.time(), 0)

    def remember(response: Response) -> None:
        expires = str(int(time.time()) + SESSION_SECONDS)
        response.set_cookie("wb", f"{expires}.{sign(expires)}", httponly=True,
                            samesite="strict", max_age=SESSION_SECONDS)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        path = request.url.path
        if path.startswith("/worker/"):  # the user's computer, not a browser
            given = request.headers.get("Authorization", "")
            if not worker_token or not hmac.compare_digest(given.encode(), f"Bearer {worker_token}".encode()):
                return Response(status_code=401)
            return await call_next(request)
        # another page on this host shares our cookie, whatever its port: only our own pages may change anything
        origin = request.headers.get("Origin")
        if request.method != "GET" and origin and urlsplit(origin).netloc != request.headers.get("Host"):
            return Response(status_code=403)
        open_to_all = path == "/login" or path.startswith("/static/")
        left = 0 if open_to_all else login_left(request)
        if not open_to_all and not left:
            return RedirectResponse("/login", status_code=303)
        if int(request.headers.get("Content-Length") or 0) > (MAX_COUNT + 1) * MAX_BYTES:
            return JSONResponse({"detail": TOO_BIG}, 413)
        response = await call_next(request)
        if left and left < SESSION_SECONDS - RENEW_SECONDS:  # in use: the login starts over
            remember(response)
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"  # with less, browsers leave out the Origin checked above
        return response

    def go(path: str) -> RedirectResponse:
        return RedirectResponse(path, status_code=303)

    def card_or_404(card_id: int):
        try:
            return store.get_card(card_id)
        except KeyError:
            raise HTTPException(404) from None

    def required(value: str) -> str:
        if not value.strip():
            raise HTTPException(400, "內容不可空白")
        return value.strip()

    def pictures(files: list[UploadFile]) -> list[tuple[str, bytes]]:
        if len(files) > MAX_COUNT:
            raise HTTPException(400, f"一次最多 {MAX_COUNT} 張圖片")
        found = []
        for file in files:
            data = file.file.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise HTTPException(413, TOO_BIG)
            if not (kind := image_kind(data)):
                raise HTTPException(400, "只收 PNG、JPG、GIF、WebP 圖片")
            found.append((kind, data))
        return found

    def turns(card_id: int) -> list[tuple]:
        """Each turn with its pictures and its artifacts, which are shown as buttons instead of the marks in the text."""
        owned = {}
        for artifact in store.artifacts(card_id):
            owned.setdefault(artifact.turn_id, []).append(artifact)
        images = store.images(card_id)
        found = []
        for turn in store.turns(card_id):
            marks = {mark(a.title) for a in owned.get(turn.id, [])}
            text = "\n".join(line for line in turn.text.split("\n") if line not in marks)
            found.append((turn, text, [i for i in images if i.turn_id == turn.id], owned.get(turn.id, [])))
        return found

    def artifact_or_404(artifact_id: int):
        try:
            return store.artifact(artifact_id)
        except KeyError:
            raise HTTPException(404) from None

    def when(schedule: Schedule) -> str:
        return (f"{every(schedule.cron)}，下次 " if schedule.cron else "") + moment(schedule.next_run)

    def standing(card: Card) -> str:
        """How far a card is, for the card it came from."""
        if card.kind == "talk":
            return card.mark or card.state
        if card.kind != "improve":
            return next((when(s) for s in store.schedules() if s.card_id == card.id), "已停止")
        if store.requests(card.id):
            return "等你決定"
        found = store.changes("card_id=?", card.id)
        if found:
            if found[-1].state == "ready":
                return "可以試用" if found[-1].looks else "等你核准"
            return {"building": "正在改", "opening": "正在準備試用", "keeping": "正在上線", "live": "已上線", "dropping": "正在丟棄",
                    "dropped": "已丟棄", "failed": "沒做成，等你決定", "unproven": "已上線，等你確認", "undoing": "正在退回",
                    "undone": "已退回，等你決定"}[found[-1].state]
        return "等你處理"

    def just_registered() -> list[tuple[Card, str]]:
        """Their cards are out of sight at once: say for a while that it worked."""
        since = stamp(datetime.now(TZ) - timedelta(minutes=10))
        cards = [(store.get_card(s.card_id), when(s)) for s in store.schedules()]
        return [(c, text) for c, text in cards if c.status == "idle" and c.updated_at > since]

    def page(request: Request, card=None, new=False, settings=False, month=None):
        store.set_theme(request.headers.get("x-theme", ""))
        groups, inbox = store.grouped_cards(), {"處理中": store.inbox()}
        own = next((s for s in store.schedules() if card and s.card_id == card.id), None)
        links = store.links(card.id) if card else []
        mode, undoable = advanced.shown(store, card.id) if card else (None, False)
        return templates.TemplateResponse(request, "index.html", {
            **(foot(card, mode, links, request.url) if card else {}),
            "undo_advanced": mode.id if undoable else None,
            "EDIT": talk.EDIT,
            "bolt": advanced.current(store, card.id) if card else None,
            "advanced": mode, "advanced_on": bool(mode and mode.state in advanced.OPEN), "coloured": highlighted,
            "groups": groups, "cards": [c for c in store.open_cards() if c.kind == "talk"], "waiting": len(groups[0][1]),
            "found": broker.shown() if broker and card and store.running_since(card.id) else "",
            "inbox": inbox, "card": card, "new": new, "settings": settings, "month": month,
            "parent": store.get_card(store.follow_merge(card.parent)) if card and card.parent else None,
            "when": when(own) if own else "", "children": [(c, standing(c)) for c in store.children(card.id) if c.status != "closed"] if card else [],
            "used": [(turn, c) for turn, how, c in links if how == "used"],
            "choices": [(turn, c) for turn, how, c in links if how == "choose"],
            "opened": [(turn, how, c) for turn, how, c in links if how in ("opened", "joined")],
            "just": just_registered() if not card and not settings and not month else [],
            "pending": store.pending(card.id) if card else [],
            "waiting_images": [i for i in store.images(card.id) if i.turn_id is None] if card else [],
            "kept": kept() if card else {},
            "seen": version(store.asks(card.id)[1]) if card else "",
            "said": max((t.id for t in store.turns(card.id) if t.role == "user"), default=0) if card else 0,
            "undecided": bool(card and changes.open_change(store, card.id)),
            "fix": {c.id: "繼續修，修好自動上線" if changes.by_itself(c) else "繼續修，修好請你決定"
                    for c in store.changes("card_id=?", card.id)} if card else {},
            **(running() if settings else {}),
            "sources": events.shown(store) if settings else [],
            "claude": accounts.shown() if accounts else None,
            "offline": broker is not None and not broker.online(),
        })

    def highlighted(diff: str) -> Markup | str:
        return Markup(coloured(diff, "diff")) if diff else ""

    def nearby(change, at) -> str:
        """A trial is beside the center: under the address this page was opened with, which may be another one than ours."""
        url = urlsplit(change.url)
        if not change.slot or not url.port or at.port != url.port - change.slot:
            return change.url  # reached some other way, where the ports beside it say nothing
        return url._replace(netloc=f"{at.netloc.rpartition(':')[0]}:{url.port}").geturl()

    def foot(card: Card, mode, links: list, at) -> dict:
        """The conversation and what is under it: see app/talk.py."""
        requests, to_start = store.requests(card.id), store.to_start(card.id)
        prechecks = {r.id: store.precheck(r.id) for r in requests}
        every = store.edits("card_id=?", card.id)
        asks, waiting = store.asks(card.id), talk.open_edits(store, card.id)
        pending, said = store.pending(card.id), turns(card.id)
        tried = {c.url: nearby(c, at) for c in store.changes("card_id=? AND slot IS NOT NULL", card.id) if c.url}
        for ours, theirs in tried.items():
            said = [(t, text.replace(ours, theirs), *rest) for t, text, *rest in said]
        last = max((t.id for t, *_ in said), default=0)
        choices = [(turn, c) for turn, how, c in links if how == "choose" and turn == last and not pending]
        found = [(replace(c, url=tried.get(c.url, c.url)), changes.says(store, c), changes.clashing(store, c),
                  {"proving": changes.proving(store, c), "prove": changes.to_prove(store, c)})
                 for c in store.changes("card_id=? AND state!='dropped'", card.id) if c.state != "live" or c.told.get("found") or c.told.get("known")]
        shown = dict(requests=requests, to_start=to_start, edits=every, mode=mode)
        return {
            "turns": talk.without_deciding(said, bool(asks[1])), "past": talk.past(store, card.id),
            "choices": choices, "requests": requests, "prechecks": prechecks, "to_start": to_start,
            "edits": [e for e in every if e.state not in ("done", "dropped", "undone")
                      and (e.state != "failed" or e.id in waiting)],
            # taking these back throws the work away: the page asks once more
            "gone": {c.id for c, *_ in found if not changes.can_undo(store, c)},
            "stopped": {q["edit"] for q in asks[1] if q.get("edit")}, "changes": found, "asks": asks,
            "folded": talk.folded(store, card.id, changes=[c for c, *_ in found], asks=asks, **shown),
            # a button only pressed is in no record shown, but the line says it is on
            "status": talk.line(store, card, answering=store.running_since(card.id), prechecks=prechecks, asks=asks[1],
                                choices=choices, glance=changes.glance(store, card.id),
                                change=changes.open_change(store, card.id),
                                **shown | ({"mode": on} if (on := advanced.current(store, card.id)) and on.state == "armed" else {})),
        }

    def kept() -> dict[int, list[str]]:
        """What each reply made the workbench remember, as long as it still does."""
        notes, found = set(remembered(memory)), {}
        for p in store.proposals("approved"):
            if (text := " ".join(p.text.split())) in notes:
                found.setdefault(p.turn_id, []).append(text)
        return found

    def running() -> dict:
        """What goes on by itself or was agreed to for good, each to be turned off."""
        said = {" ".join(p.text.split()): p for p in store.proposals("approved")}
        return {"schedules": [(s, store.get_card(s.card_id), when(s), store.checks(s.id, 1)) for s in store.schedules()],
                "rules": store.rules(), "lookups": store.lookups(), "memories": [(text, said.get(text)) for text in remembered(memory)]}

    if broker:
        @app.post("/worker/next")
        def next_job(body: dict | None = None):
            if isinstance(offered := (body or {}).get("lookups"), list):
                store.set_lookups(offered)
                store.set_rules((body or {}).get("rules"))
            return broker.take() or Response(status_code=204)

        @app.post("/worker/beat")
        def beat(body: dict):
            return {"wanted": broker.beat(body.get("job"))}

        @app.post("/worker/found/{job_id}")
        def found(job_id: str, body: dict):
            broker.found(job_id, str(body.get("text") or "")[:400_000])

        @app.post("/worker/result/{job_id}")
        def result(job_id: str, body: dict):
            broker.finish(job_id, body)

        @app.get("/worker/image/{image_id}")
        def worker_image(image_id: int):
            if not (path := store.image_file(image_id)):
                return Response(status_code=404)
            return FileResponse(path)

        @app.get("/worker/made/{change_id}/{number}")
        def worker_made(change_id: int, number: int):
            """What an improvement changed: 0 is the differences, the others are its pictures."""
            if number:
                return FileResponse(path) if (path := store.shot(change_id, number)) else Response(status_code=404)
            try:
                return Response(store.artifact(store.change(change_id).diff_id or 0).body, media_type="text/plain")
            except KeyError:
                return Response(status_code=404)

    @app.post("/worker/change/next")
    def next_change(body: dict | None = None):
        if not body:  # an older version there, which does one thing at a time
            return Response(status_code=204)
        job = changes.take(store, base=str(body["base"]), busy={int(k): str(v) for k, v in body["busy"].items()},
                           at_once=int(body["at_once"]), room=bool(body["room"]), clashes=body["clashes"], stale=body.get("stale") or [])
        return job or Response(status_code=204)

    @app.post("/worker/edit/next")
    def next_edit():
        return edits.take(store) or Response(status_code=204)

    @app.post("/worker/edit/result/{edit_id}")
    def edit_result(edit_id: int, body: dict):
        edits.finish(store, edit_id, body)

    @app.post("/worker/edit/check/next")
    def next_check():
        return edits.to_check(store) or Response(status_code=204)

    @app.post("/worker/edit/check/result/{grant_id}")
    def check_result(grant_id: int, body: dict):
        edits.checked(store, grant_id, body)

    @app.post("/worker/config/next")
    def next_config():
        return userconfig.take(store) or Response(status_code=204)

    @app.post("/worker/config/result/{config_id}")
    def config_result(config_id: int, body: dict):
        userconfig.finish(store, config_id, body, memory)

    @app.post("/config/{config_id}/undo")
    def undo_config(config_id: int):
        if not (found := store.config_changes("id=?", config_id)):
            raise HTTPException(404)
        if not userconfig.undo(store, config_id):
            raise HTTPException(409, "現在不能退回，請重新整理看一下")
        return go(f"/cards/{found[0].card_id}")

    @app.post("/worker/advanced/next")
    def next_advanced():
        return advanced.take(store) or Response(status_code=204)

    @app.post("/worker/advanced/beat/{advanced_id}")
    def advanced_beat(advanced_id: int):
        return {"wanted": advanced.wanted(store, advanced_id)}

    @app.post("/worker/advanced/result/{advanced_id}")
    def advanced_result(advanced_id: int, body: dict):
        advanced.finish(store, advanced_id, body)

    def advanced_or_404(advanced_id: int):
        if not (found := store.advanced("id=?", advanced_id)):
            raise HTTPException(404)
        return found[0]

    @app.post("/cards/{card_id}/advanced")
    def start_advanced(card_id: int):
        card_or_404(card_id)
        if why := advanced.arm(store, card_id):
            raise HTTPException(409, why)
        return go(f"/cards/{card_id}")

    @app.post("/advanced/{advanced_id}/stop")
    def stop_advanced(advanced_id: int):
        card_id = advanced_or_404(advanced_id).card_id
        advanced.stop(store, card_id, "你按了停止")
        return go(f"/cards/{card_id}")

    @app.post("/advanced/{advanced_id}/undo")
    def undo_advanced(advanced_id: int):
        card_id = advanced_or_404(advanced_id).card_id
        if not advanced.undo(store, advanced_id):
            raise HTTPException(409, "現在不能退回，請重新整理看一下")
        return go(f"/cards/{card_id}")

    def answer_edit(edit_id: int, key: str | None, yes: bool) -> RedirectResponse:
        if not (found := store.edits("id=?", edit_id)):
            raise HTTPException(404)
        if not edits.answer(store, edit_id, key, yes):
            raise HTTPException(409, "這項改動剛更新過，請重新整理看一下")
        return go(f"/cards/{found[0].card_id}")

    @app.post("/edits/{edit_id}/confirm")
    def confirm_edit(edit_id: int, key: str = Form("")):
        return answer_edit(edit_id, key, True)

    @app.post("/edits/{edit_id}/reject")
    def reject_edit(edit_id: int):
        return answer_edit(edit_id, None, False)

    @app.post("/edits/{edit_id}/undo")
    def undo_edit(edit_id: int):
        if not (found := store.edits("id=?", edit_id)):
            raise HTTPException(404)
        if not edits.undo(store, edit_id):
            raise HTTPException(409, "現在不能退回，請重新整理看一下")
        return go(f"/cards/{found[0].card_id}")

    @app.post("/worker/change/order")
    def order_change(body: dict):
        """The same command, given on the user's computer."""
        text = ("/do " + str(body.get("said") or "")).strip()
        command(text, [])
        with store.transaction():
            card_id = store.create_card(first_line(text), "user")
            store.add_message("user", text, card_id=card_id)
        return {"card": card_id}

    @app.post("/worker/change/live/{change_id}")
    def may_go_live(change_id: int):
        return {"answer": changes.may_go_live(store, change_id, talking=bool(broker and broker.busy()))}

    @app.post("/worker/change/fell/{change_id}")
    def change_fell(change_id: int, body: dict):
        try:
            changes.fell(store, change_id, str(body.get("why") or ""))
        except KeyError:
            pass  # nothing to take back
        return {}

    @app.post("/worker/change/result/{change_id}")
    def change_result(change_id: int, body: dict):
        changes.finish(store, change_id, body)
        if accounts and body.get("state") in ("later", "planned", "ready"):
            accounts.limited("limit" if body["state"] == "later" else "")

    def known(name: str, what, *values):
        try:
            return what(store, name, *values)
        except KeyError:
            raise HTTPException(404) from None

    @app.post("/worker/sources")
    def source_report(body: dict):
        return events.report(store, body)

    @app.post("/worker/sources/{name}/preview")
    def source_preview(name: str, body: dict):
        return {"state": known(name, events.preview, body.get("events"), str(body.get("asked") or ""))}

    @app.post("/worker/events/{name}")
    def source_events(name: str, body: dict):
        return {"on": known(name, events.receive, body.get("events"))}

    @app.post("/worker/calendar/{name}")
    def source_calendar(name: str, body: dict):
        return {"on": known(name, events.snapshot, body)}

    @app.post("/worker/sources/{name}/failed")
    def source_failed(name: str, body: dict):
        known(name, events.failed, str(body.get("asked") or ""), str(body.get("why") or ""), body.get("password") is True)

    @app.post("/sources/{name}/connect")
    async def connect_source(request: Request, name: str):
        given = {k: str(v) for k, v in (await request.form()).items()}
        if "pick" in given:  # "repo tool": neither has a space in it
            given["repo"], _, given["tool"] = given["pick"].partition(" ")
        try:
            events.ask_connect(store, name, known(name, events.connect_fields, given))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return go("/settings")

    @app.post("/sources/{name}/enable")
    def enable_source(name: str, include: list[str] = Form([])):
        events.enable(store, name, include)
        return go("/settings")

    @app.post("/sources/{name}/disable")
    def disable_source(name: str):
        events.disable(store, name)
        return go("/settings")

    if accounts:
        @app.post("/worker/accounts")
        def next_order(body: dict):
            if accounts.tell(body):
                store.wake()
            return accounts.take() or Response(status_code=204)

        def ordered(**order) -> RedirectResponse:
            if not accounts.order(**order):
                raise HTTPException(503, "電腦沒有回應，請確認它有開機再試一次")
            return go("/settings")

        @app.post("/accounts/add")
        def add_account():
            return ordered(do="add")

        @app.post("/accounts/cancel")
        def cancel_account():
            return ordered(do="cancel")

        @app.post("/accounts/code")
        def account_code(code: str = Form()):
            return ordered(do="code", code=required(code)[:2000])

        @app.post("/accounts/{id}/use")
        def use_account(id: str):
            return ordered(do="use", id=id)

        @app.post("/accounts/{id}/remove")
        def remove_account(id: str):
            return ordered(do="remove", id=id)

    if files:
        @app.post("/worker/file/next")
        def next_file():
            return files.take() or Response(status_code=204)

        @app.post("/worker/file/result/{file_id}")
        def file_result(file_id: str, body: dict):
            files.finish(file_id, body)

    @app.get("/login", response_class=HTMLResponse)
    def login_form(request: Request, next: str = ""):
        return templates.TemplateResponse(request, "login.html", {"next": next})

    @app.post("/login")
    def login(password: str = Form(""), next: str = Form("")):
        salt = bytes.fromhex(password_hash.partition(":")[0])
        if not hmac.compare_digest(hash_password(password, salt), password_hash):
            time.sleep(1)
            raise HTTPException(401, "密碼錯誤")
        # only a plain path on this site
        response = go(next if re.fullmatch(r"(/[\w-]+)+", next, re.A) else "/")
        remember(response)
        return response

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return page(request)

    @app.get("/cards/{card_id}", response_class=HTMLResponse)
    def show(request: Request, card_id: int):
        card_or_404(card_id)
        if "x-hidden" not in request.headers:  # a page in a background tab refreshes itself unseen
            store.see(card_id)
        return page(request, card_or_404(card_id))

    def content(artifact) -> bytes:
        if artifact.kind != "file":
            return artifact.body.encode()
        if not files:
            raise FileError("offline")
        return files.get(artifact.repo, artifact.path)

    def shown(artifact) -> str:
        try:
            return to_html(artifact.kind, artifact.path, content(artifact))[0]
        except FileError as exc:
            frame = FRAME if is_page(artifact.kind, artifact.path) else ""
            return f'{frame}<p class="note">{WHY[exc.reason]}</p>'

    def artifact_page(request: Request, artifact_id: int, template: str):
        artifact = artifact_or_404(artifact_id)
        isolated = is_page(artifact.kind, artifact.path)
        return templates.TemplateResponse(request, template, {
            "artifact": artifact, "isolated": isolated, "html": None if isolated else Markup(shown(artifact)),
            "card_id": store.turn_card(artifact.turn_id)}, headers=FRESH)

    @app.get("/artifacts/{artifact_id}", response_class=HTMLResponse)
    def show_artifact(request: Request, artifact_id: int):
        return artifact_page(request, artifact_id, "artifact.html")

    @app.get("/artifacts/{artifact_id}/part", response_class=HTMLResponse)
    def artifact_part(request: Request, artifact_id: int):
        return artifact_page(request, artifact_id, "_panel.html")

    @app.get("/artifacts/{artifact_id}/view")
    def artifact_view(artifact_id: int):
        artifact = artifact_or_404(artifact_id)
        return HTMLResponse(shown(artifact), headers={"Content-Security-Policy": CLOSED, **FRESH})

    @app.get("/artifacts/{artifact_id}/raw")
    def artifact_raw(artifact_id: int):
        artifact = artifact_or_404(artifact_id)
        try:
            data = content(artifact)
        except FileError as exc:
            raise HTTPException(404 if exc.reason in ("missing", "hidden") else 503, WHY[exc.reason]) from None
        name = (artifact.path.rsplit("/", 1)[-1] if artifact.kind == "file"
                else f"{artifact.title}.{KINDS[artifact.kind]}")
        return Response(data, media_type="application/octet-stream", headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}", **FRESH})

    def command(text: str, images: list) -> bool:
        """Does the message name a skill. What can be refused at once is; the rest is for the agent to read."""
        if not (found := skills.called(text)):
            return False
        try:
            if images:
                raise changes.NotNow("這個指令還不能附圖片，請用文字說明")
            found[0].check(found[1])
        except changes.NotNow as exc:
            raise HTTPException(400, str(exc)) from None
        return True

    def no_pictures(text: str, images: list, card_id: int | None = None) -> None:
        armed = card_id is not None and (on := advanced.current(store, card_id)) and on.state == "armed"
        if (armed or advanced.opens(text)) and any(i.filename for i in images):
            raise HTTPException(400, "高級模式還不能附圖片，請用文字說明")

    @app.post("/messages")
    def new_message(text: str = Form(""), images: list[UploadFile] = File([])):
        # nothing to sort it by; and a command is not sorted into another card
        if images and not text.strip() or skills.called(text) or advanced.opens(text):
            return new_card(text, images)
        store.add_message("user", required(text), images=pictures(images), typed=text.strip())
        return go("/")

    @app.get("/images/{image_id}")
    def image(image_id: int):
        if not (path := store.image_file(image_id)):
            raise HTTPException(404)
        return FileResponse(path, media_type=TYPES[path.suffix[1:]], headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/new")
    def new_page(request: Request):
        return page(request, new=True)

    def calendar_page(request: Request, first: date):
        now = datetime.now(TZ)
        weeks = agenda.month(store, first, now)
        return page(request, month={
            "first": first, "today": now.date(), "weeks": weeks, "any": any(e for week in weeks for _, e in week),
            "before": f"{first - timedelta(days=1):%Y-%m}", "after": f"{first + timedelta(days=31):%Y-%m}"})

    @app.get("/calendar")
    def this_month(request: Request):
        return calendar_page(request, datetime.now(TZ).date().replace(day=1))

    @app.get("/calendar/{named}")
    def a_month(request: Request, named: str):
        # in the path, not the query: the page refreshes itself from its path
        if not (found := re.fullmatch(r"(20\d\d)-(0[1-9]|1[0-2])", named, re.A)):
            raise HTTPException(404)
        return calendar_page(request, date(int(found[1]), int(found[2]), 1))

    @app.post("/cards")
    def new_card(text: str = Form(""), images: list[UploadFile] = File([])):
        """A conversation of its own: unlike /messages, never sorted into another card."""
        command(text, images)
        no_pictures(text, images)
        typed = text.strip()
        text, found = required(typed or (NO_TEXT if images else "")), pictures(images)
        with store.transaction():
            card_id = store.create_card(first_line(text), "user")
            if advanced.opens(typed):
                advanced.heard(store, card_id, typed)
            else:
                store.add_message("user", text, card_id=card_id, images=found, typed=typed or None)
        return go(f"/cards/{card_id}")

    @app.get("/settings", response_class=HTMLResponse)
    def settings_page(request: Request):
        return page(request, settings=True)

    @app.post("/schedules/{schedule_id}/disable")
    def disable_schedule(schedule_id: int):
        store.disable_schedule(schedule_id)
        return go("/settings")

    def grant_or_404(grant_id: int):
        try:
            return store.grant(grant_id)
        except KeyError:
            raise HTTPException(404) from None

    @app.post("/requests/{grant_id}/approve")
    def approve_request(grant_id: int, level: str = Form("")):
        card_id = grant_or_404(grant_id).card_id
        if (found := store.precheck(grant_id)) and not found["done"]:
            raise HTTPException(409, "還在確認這個改動做不做得到，請稍等一下")
        if level not in ("", *map(str, changes.LEVELS)):
            raise HTTPException(400, "等級只有 1、2、3；不選就照建議的做")
        if grant_or_404(grant_id).scope == "connect":
            events.agreed(store, grant_id)
        else:
            changes.approve(store, grant_id, int(level or 0))
        return go(f"/cards/{card_id}")

    @app.post("/requests/{grant_id}/reject")
    def reject_request(grant_id: int):
        card_id = grant_or_404(grant_id).card_id
        store.settle_request(grant_id, False)
        return go(f"/cards/{card_id}")

    @app.post("/grants/{grant_id}/start")
    def start(grant_id: int):
        card_id = grant_or_404(grant_id).card_id
        changes.start(store, grant_id)
        return go(f"/cards/{card_id}")

    def decide(change_id: int, what, *values) -> RedirectResponse:
        try:
            what(store, change_id, *values)
            return go(f"/cards/{store.change(change_id).card_id}")
        except KeyError:
            raise HTTPException(404) from None
        except changes.NotNow as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/changes/{change_id}/keep")
    def keep_change(change_id: int, commit: str = Form(""), approved: str = Form("")):
        said_yes = hmac.compare_digest(approved.encode(), yes(change_id, commit).encode())
        try:
            return decide(change_id, changes.keep, commit, said_yes)
        except HTTPException as exc:
            if said_yes and exc.status_code == 409:  # it followed the newest version while the page was open
                return go(f"/changes/{change_id}/approve?changed=1")
            raise

    def yes(change_id: int, commit: str) -> str:
        """Only on the page with the whole explanation, so that no other page can ask for this one."""
        return sign(f"approve {change_id} {commit}")

    @app.get("/changes/{change_id}/approve", response_class=HTMLResponse)
    def approve_page(request: Request, change_id: int, changed: int = 0):
        try:
            change = store.change(change_id)
        except KeyError:
            raise HTTPException(404) from None
        if change.state != "ready" or not change.ability or not change.told or change.looks and not (change.slot and change.shown):
            return go(f"/cards/{change.card_id}")
        diff = store.artifact(change.diff_id) if change.diff_id else None
        return templates.TemplateResponse(request, "approve.html", {
            "c": change, "diff": Markup(coloured(diff.body, "diff")) if diff else "", "yes": yes(change_id, change.commit_id), "changed": changed})

    @app.post("/changes/{change_id}/prove")
    def prove_change(change_id: int):
        return decide(change_id, changes.prove)

    @app.post("/changes/{change_id}/confirm")
    def confirm_change(change_id: int):
        return decide(change_id, changes.confirm)

    @app.post("/changes/{change_id}/undo")
    def undo_change(change_id: int):
        return decide(change_id, changes.undo)

    @app.get("/changes/{change_id}/shot/{number}")
    def shot(change_id: int, number: int):
        if not (path := store.shot(change_id, number)):
            raise HTTPException(404)
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=3600"})

    @app.post("/changes/{change_id}/mend")
    def mend_change(change_id: int):
        return decide(change_id, changes.mend)

    @app.post("/changes/{change_id}/try")
    def try_change(change_id: int):
        return decide(change_id, changes.open_trial)

    @app.post("/changes/{change_id}/shut")
    def shut_change(change_id: int):
        return decide(change_id, changes.shut_trial)

    @app.post("/changes/{change_id}/go")
    def do_not_wait(change_id: int):
        return decide(change_id, changes.do_not_wait)

    @app.post("/changes/{change_id}/drop")
    def drop_change(change_id: int):
        return decide(change_id, changes.drop)

    @app.post("/changes/{change_id}/again")
    def change_again(change_id: int, wish: str = Form("")):
        if wish.strip():
            return decide(change_id, changes.again, wish.strip())
        return decide(change_id, changes.fix)

    @app.post("/memory/forget")
    def forget_memory(text: str = Form(""), turn: int | None = Form(None)):
        forget(memory, text)
        store.forget_proposals(text)
        try:
            return go(f"/cards/{store.turn_card(turn)}" if turn is not None else "/settings")
        except TypeError:  # no such turn any more
            return go("/")

    @app.post("/cards/{card_id}/reply")
    async def reply(request: Request, card_id: int, text: str = Form(""), seen: str = Form(""),
                    images: list[UploadFile] = File([])):
        """What was typed, pictures, and the answers marked above the box (pick0, pick1…), as one message."""
        card_or_404(card_id)
        form = await request.form()
        questions = store.asks(card_id)[1]
        picks = {int(name[4:]): str(value) for name, value in form.multi_items() if re.fullmatch(r"pick\d", name)}
        text = text.strip()
        # "用 #8 …" is the button of an old card: its words are a title, not the user's
        typed = "" if re.match(r"用 #\d", text) else text
        no_pictures(typed, images, card_id)
        if not picks and not any(i.filename for i in images) and userconfig.said_undo(store, card_id, typed):
            return go(f"/cards/{card_id}")
        if not picks and typed and not any(i.filename for i in images) and advanced.heard(store, card_id, typed):
            return go(f"/cards/{card_id}")
        if not picks and not any(i.filename for i in images) and edits.said_undo(store, card_id, text):
            return go(f"/cards/{card_id}")
        if not picks:
            command(text, images)
            plain = not any(i.filename for i in images)
            if plain and (changes.said_undo(store, card_id, text) or changes.said_stop(store, card_id, text)):
                return go(f"/cards/{card_id}")
        message = answers_message(text, {}, questions)
        # a letter means what it stood for on the page where it was marked or typed, and nothing else
        coded = bool(CODE.match(text))
        if (picks or coded and (questions or seen)) and seen != version(questions):
            raise HTTPException(409, "待決策事項剛更新過，代號可能對到別的選項，請看一下再送出")
        if picks:
            if any(n >= len(questions) or not (
                    v == "other" or v.isdecimal() and int(v) < len(questions[n]["options"])) for n, v in picks.items()):
                raise HTTPException(400, "選的答案不在題目裡，請重新整理")
            review = {n for n, q in enumerate(questions) if q.get("kind") == "found"}
            if review & picks.keys() and not review <= picks.keys():
                raise HTTPException(409, "審查的題目要全部選完才能送出")
            message = answers_message(text, picks, questions)
        message = required(message or (NO_TEXT if images else ""))
        # "other" without a word on it says nothing yet: the agent in the conversation asks
        if picks and (text or "other" not in picks.values()) and not any(i.filename for i in images):
            try:
                done = changes.decided(store, card_id, questions, picks, message)
            except changes.NotNow as exc:
                raise HTTPException(409, str(exc)) from None
            if done or edits.decided(store, card_id, questions, picks, message):
                return go(f"/cards/{card_id}")
        store.add_message("user", message, card_id=card_id, images=pictures(images), typed=typed or None)
        return go(f"/cards/{card_id}")

    @app.post("/cards/{card_id}/close")
    def close(card_id: int):
        card_or_404(card_id)
        if changes.open_change(store, card_id):
            raise HTTPException(409, "這項優化還沒結束，先在下面決定要留下、退回或丟棄")
        advanced.stop(store, card_id, "你關閉了對話")
        store.set_status(card_id, "closed", actor="user")
        return go("/")

    @app.post("/cards/{card_id}/reopen")
    def reopen(card_id: int):
        card = card_or_404(card_id)
        store.set_status(card_id, "waiting", actor="user")
        if card.kind == "improve":
            store.ask_again(card_id)
        return go(f"/cards/{card_id}")

    @app.post("/cards/{card_id}/merge")
    def merge(card_id: int, into: int = Form(...)):
        card_or_404(card_id), card_or_404(into)
        if card_id == into:
            raise HTTPException(400, "不能併入自己")
        try:
            store.merge(card_id, into)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return go(f"/cards/{into}")

    @app.post("/cards/{card_id}/split")
    def split(card_id: int, title: str = Form(""), turn_ids: list[int] = Form([])):
        card_or_404(card_id)
        try:
            new = store.split(card_id, turn_ids, required(title))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return go(f"/cards/{new}")

    return app
