"""The agent has no write tools: it asks for things in a block at the end of its reply."""
import json
import re
from dataclasses import dataclass, field

from app import configrules
from app.artifacts import NewArtifact, clean

BLOCK = re.compile(r"\n?```actions[ \t]*\n((?:(?!```).)*)\n```\s*\Z", re.S)


@dataclass
class Actions:
    suggest_close: str | None = None
    open: list[str] = field(default_factory=list)
    memory: list[str] = field(default_factory=list)
    outdated: list[str] = field(default_factory=list)  # remembered before, replaced by memory
    news: bool | None = None
    ask: list[dict] = field(default_factory=list)  # what the user has to decide, with answers to pick from
    schedule: list[dict] = field(default_factory=list)  # checked when they are registered
    unschedule: list[int] = field(default_factory=list)
    show: list[NewArtifact] = field(default_factory=list)  # files on the user's computer
    recall: dict = field(default_factory=dict)  # old cards: words to find, numbers to read
    choose: list[int] = field(default_factory=list)  # old cards for the user to pick from
    rework: str | None = None  # what is to be different in the improvement of this card
    cannot: str | None = None  # why no card is opened, when it had said one would be
    undo: int | None = None  # the change to the workbench the user said to take back
    use: str | None = None  # the skill to use now, on what the user typed
    level: int = 0  # suggested for what use starts or offers
    level_why: str = ""
    unclear: str | None = None  # the skill the user named, when it asks first what was meant
    settled: list[int] = field(default_factory=list)  # open questions, by number, that the user's words dealt with
    lookups: list[dict] = field(default_factory=list)  # what it cannot see: a name on the list, or a wish
    edit: dict | None = None  # a change to one of the user's repos, for the user to say yes to
    advanced: list[str] = field(default_factory=list)  # folders for 高級模式, when the user named none
    config: list[dict] = field(default_factory=list)  # lines of the user's own settings, to add or take out
    calendar: list[dict] = field(default_factory=list)  # whether and how early an event opens a conversation
    connect: dict | None = None  # a source to connect, for the user to say yes to


def _strings(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return [clean(v) for v in value if isinstance(v, str) and v.strip()]


def _schedules(value) -> list[dict]:
    found = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
            wanted = {k: v for k in ("mode", "cron", "at", "title") if isinstance(v := item.get(k), str) and v.strip()}
            if "title" in wanted:
                wanted["title"] = clean(" ".join(wanted["title"].split()))[:40]
            found.append({**wanted, "text": clean(" ".join(item["text"].split()))[:300]})
    return found


def _calendar(value) -> list[dict]:
    found = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict) or not (event := _numbers([item.get("event")])):
            continue
        change = {"event": event[0]}
        if isinstance(item.get("open"), bool):
            change["open"] = item["open"]
        for key in ("days", "hours"):
            if type(item.get(key)) is int and 0 <= item[key] < 10_000:
                change[key] = item[key]
        if len(change) > 1:
            found.append(change)
    return found[:10]


def _connect(value) -> dict | None:
    if not isinstance(value, dict) or not isinstance(value.get("source"), str):
        return None
    return {k: clean(v).strip()[:500] for k in ("source", "repo", "tool", "label", "url", "user")
            if isinstance(v := value.get(k), str)}


def _level(value) -> int:
    """How careful the agent suggests to be with an improvement. 0: it did not say."""
    return int(value) if str(value) in ("1", "2", "3") else 0


def _why(value) -> str:
    return clean(" ".join(value.split()))[:80] if isinstance(value, str) else ""


def _lookups(value) -> list[dict]:
    found = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, dict):
            raw, here = item, item.get("here") is True
            item = {k: clean(" ".join(v.split()))[:200] for k in ("name", "want", "why", "scope")
                    if isinstance(v := item.get(k), str) and v.strip()} | {
                    k: clean(v)[:200] for k in ("find", "files")  # searched for as written, spaces and all
                    if isinstance(v := item.get(k), str) and v.strip()}
            if isinstance(v := raw.get("run"), str) and v.strip():  # as written: never cut short, or it would be another command
                item |= {"run": clean(v.strip()), "in": clean(str(raw.get("in") or "")).strip()[:100]}
            if "want" in item and (level := _level(raw.get("level"))):
                item |= {"level": level, "level_why": _why(raw.get("level_why"))}
            if isinstance(v := raw.get("permit"), str) and v.strip():  # as written, like a command; nothing else with it
                item = {"permit": v.strip(), "why": item.get("why", "")}
            if "name" in item or "want" in item or "run" in item or "permit" in item:
                found.append(item | ({"here": True} if here else {}))
    # searches are counted apart, so that they push nothing else out; over the limit of a round the agent is told
    searches = [x for x in found if "find" in x][:100]
    others = [x for x in found if "find" not in x][:20]
    return [x for x in found if x in searches or x in others]


# numbering is the workbench's: what the agent wrote of its own is taken off
NUMBERED = re.compile(r"^(?:[(（]?\d{1,2}[.、)）](?!\d)|[(（]?[a-eA-E](?:[)）]|[.、](?=\s|[^\x00-\x7f])))\s*")
OTHER = re.compile(r"其[它他](?:$|[，,（(：:、])")


def _unnumbered(text: str) -> str:
    return NUMBERED.sub("", " ".join(text.split()))


def _asks(value) -> list[dict]:
    found = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, dict) and isinstance(q := item.get("question"), str) and q.strip():
            options = [o for o in (_unnumbered(o)[:200] for o in _strings(item.get("options")))
                       if o and not OTHER.match(o)]
            if options := list(dict.fromkeys(options))[:4]:
                # an answer picked starts with the question: it must not read as a command of the user
                found.append({"question": clean(_unnumbered(q)).lstrip("/ \n")[:300], "options": options})
    return found[:4]


# 「1c. …」 at the start of a line, or several bare codes on one: the number of a question and the letter of an answer
CODE = re.compile(r"(\d)([a-z])(?![a-z0-9])[ \t]*[.．。、,，:：)）]?[ \t]*", re.I)


def _typed(text: str, questions: list[dict]) -> dict[int, list[str]]:
    """Question -> what was typed for it by number and letter. Empty: the text is something else."""
    answers: dict[int, list[str]] = {}
    last = None
    for line in text.splitlines():
        rest = line.strip()
        if not CODE.match(rest):
            if last is None:
                return {}
            answers[last].append(line)
        while found := CODE.match(rest):
            n, pick = int(found[1]) - 1, ord(found[2].lower()) - ord("a")
            if not (0 <= n < len(questions) and pick <= len(questions[n]["options"])):
                return {}
            options, rest, last = questions[n]["options"], rest[found.end():], n
            said = answers.setdefault(n, [])
            if pick < len(options):
                said.append(options[pick])
            if not CODE.match(rest):
                if rest:
                    said.append(rest)
                break
    return answers


def _told(question: dict, answer: str) -> str:
    return f"{question['question']}\n→ {answer}"


def answers_message(text: str, picks: dict[int, str], questions: list[dict]) -> str:
    """One message out of what was marked and what was typed. picks: question -> number of the option, or "other"."""
    typed = _typed(text, questions)
    told = []
    for n, pick in picks.items():
        if n in typed:
            continue  # typed for the same question: that is what was meant
        options = questions[n]["options"]
        other = "其它（見下面的說明）" if text and not typed else "其它（還沒說明）"
        told.append(_told(questions[n], other if pick == "other" else options[int(pick)]))
    told += [_told(questions[n], "\n".join(said).strip() or "其它（還沒說明）") for n, said in typed.items()]
    return "\n\n".join(told + ([text] if text and not typed else []))


def still_open(before: list[dict], message: str, settled: list[int], new: list[dict]) -> list[dict]:
    """What is still to be decided: an option picked, or settled by number, ends a question; nothing else does."""
    left = {q["question"]: q for n, q in enumerate(before, 1) if n not in settled and not any(
        re.search(re.escape(_told(q, o)) + r"(?=\n|\Z)", message) for o in q["options"])}
    left.update((q["question"], q) for q in new)  # asked again: in the same place
    return list(left.values())[:9]  # a code has one digit


def _name(value) -> str | None:
    return value.strip().lstrip("/") or None if isinstance(value, str) else None


def _numbers(value) -> list[int]:
    return list(dict.fromkeys(i for i in value if type(i) is int and 0 < i < 2**63)) if isinstance(value, list) else []


def _recall(value) -> dict:
    if not isinstance(value, dict):
        return {}
    found = {"find": [w[:60] for w in _strings(value.get("find"))][:8], "read": _numbers(value.get("read"))}
    return {k: v for k, v in found.items() if v}


def _files(value) -> list[NewArtifact]:
    found = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        repo, path, title = (item.get(k) for k in ("repo", "path", "title"))
        if not (isinstance(repo, str) and isinstance(path, str) and repo.strip() and path.strip()):
            continue
        repo, path = clean(repo), clean(path)
        path = path.removeprefix(f"/repos/{repo}/")  # where the agent sees it
        title = clean(" ".join(title.split()))[:100] if isinstance(title, str) else ""
        found.append(NewArtifact("file", title or path.rsplit("/", 1)[-1], repo=repo, path=path))
    return found


def _edit(value) -> dict | None:
    """The task is shown and then done as it is written: never cut short."""
    if not isinstance(value, dict):
        return None
    repo, task = value.get("repo"), value.get("task")
    if not (isinstance(repo, str) and isinstance(task, str) and repo.strip() and task.strip()):
        return None
    repo, task = clean(repo).strip(), clean(task).strip()
    if len(repo) > 100 or len(task) > 1000:
        return None
    files = [f for f in _strings(value.get("files")) if len(f) <= 300][:20]  # only for checking beforehand
    return {"repo": repo, "task": task, "big": value.get("big") is True} | ({"files": files} if files else {})


def parse_actions(reply: str) -> tuple[str, Actions]:
    reply = clean(reply)
    found = BLOCK.search(reply)
    if not found:
        return reply, Actions()
    try:
        data = json.loads(found.group(1))
    except (ValueError, RecursionError):
        return reply, Actions()
    if not isinstance(data, dict):
        return reply, Actions()
    close, news, cancel = data.get("suggest_close"), data.get("news"), data.get("unschedule")
    rework = data.get("rework")
    return reply[: found.start()].strip(), Actions(
        suggest_close=clean(close) if isinstance(close, str) and close.strip() else None,
        open=_strings(data.get("open")),
        memory=_strings(data.get("memory")),
        outdated=_strings(data.get("outdated")),
        ask=_asks(data.get("ask")),
        use=_name(data.get("use")),
        level=_level(data.get("level")),
        level_why=_why(data.get("level_why")),
        cannot=clean(" ".join(cannot.split()))[:200] or None if isinstance(cannot := data.get("cannot"), str) else None,
        unclear=_name(data.get("unclear")),
        settled=_numbers(data.get("settled")),
        news=news if isinstance(news, bool) else None,
        show=_files(data.get("show")),
        lookups=_lookups(data.get("lookups")) or _lookups([data]),  # agents forget the list around it
        edit=_edit(data.get("edit")),
        config=configrules.normalize(data.get("config")),
        advanced=[x[:300] for x in _strings(data.get("advanced"))][:5],
        schedule=_schedules(data.get("schedule")),
        calendar=_calendar(data.get("calendar")),
        connect=_connect(data.get("connect")),
        recall=_recall(data.get("recall")),
        choose=_numbers(data.get("choose"))[:5],
        undo=next(iter(_numbers([data.get("undo")])), None),
        rework=clean(rework).strip()[:1000] or None if isinstance(rework, str) else None,
        unschedule=[i for i in cancel if type(i) is int] if isinstance(cancel, list) else [],
    )
