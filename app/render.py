"""Markdown to safe HTML. Raw HTML and images stay text, so showing a reply loads nothing."""
import re
from datetime import datetime

from markdown_it import MarkdownIt
from markupsafe import Markup, escape

from app.highlight import Budget

COPY = '<button class="copy" type="button" data-icon="copy" aria-label="複製" title="複製"></button>'


def _link_open(self, tokens, i, options, env):
    return f'<a href="{escape(tokens[i].attrGet("href"))}" target="_blank" rel="noopener noreferrer">'


def _link_close(self, tokens, i, options, env):
    opened = i - 1
    while tokens[opened].type != "link_open":
        opened -= 1
    href, title = tokens[opened].attrGet("href"), tokens[opened].attrGet("title")
    text = "".join(t.content for t in tokens[opened + 1:i])
    # always show where it goes: an address may carry private data
    return ("" if text == href else f"（{escape(href)}）") + "</a>" + (f"「{escape(title)}」" if title else "")


def _image(self, tokens, i, options, env):
    return f"{escape(tokens[i].content)}（圖片：{escape(tokens[i].attrGet('src'))}）"


def code_box(html: str) -> str:
    """A block of code, already escaped, with its copy button."""
    return f'<div class="box">{COPY}<pre><code>{html}</code></pre></div>'


def _code(self, tokens, i, options, env):
    named = tokens[i].info.split()  # the language, and whatever else was written after the fence
    budget = env.setdefault("budget", Budget())
    return code_box(budget.coloured(tokens[i].content, named[0] if named else "")) + "\n"


def _cell(self, tokens, i, options, env):
    right = "right" in (tokens[i].attrGet("style") or "")
    return f'<{tokens[i].tag}{" class=" + chr(34) + "right" + chr(34) if right else ""}>'


STOP = "\\s，。、；：！？（）「」『』【】《》〈〉"
ADDRESS = re.compile(f"(https?://[^{STOP}]+)(?=[{STOP[2:]}])")


def _end_addresses(state) -> None:
    """Chinese punctuation ends an address; a space there, outside code, tells the link finder so."""
    for token in state.tokens:
        for child in token.children or []:
            if child.type == "text":
                child.content = ADDRESS.sub(r"\1 ", child.content)


WIKILINK = re.compile(r"(!?)\[\[([^\[\]\n]{1,300})\]\]")  # bounded, so that no text makes it slow


def _wikilink(state, silent: bool) -> bool:
    found = WIKILINK.match(state.src, state.pos)
    if not found:
        return False
    if not silent:
        token = state.push("wikilink", "", 0)
        target, _, label = found[2].partition("|")
        token.content, token.meta = (label or target).strip(), {"embed": bool(found[1])}
    state.pos = found.end()
    return True


def _wikilink_shown(self, tokens, i, options, env):
    words = escape(tokens[i].content)
    return f"（嵌入：{words}）" if tokens[i].meta["embed"] else f'<span class="wikilink">{words}</span>'


def _build(levels: bool = False, wiki: bool = False) -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "linkify": True, "breaks": True, "xhtmlOut": False}).enable("table")
    md.disable("reference")  # an address given in a footnote would vanish if nothing points to it
    md.core.ruler.enable("linkify")  # not the inline rule of the same name: it knows no Chinese punctuation
    if wiki:
        md.inline.ruler.before("link", "wikilink", _wikilink)
        md.add_render_rule("wikilink", _wikilink_shown)
    md.validateLink = lambda url: url.lower().startswith(("http://", "https://"))
    md.normalizeLinkText = lambda url: url
    md.linkify.set({"fuzzy_link": False, "fuzzy_email": False, "fuzzy_ip": False})
    md.core.ruler.before("linkify", "end_addresses", _end_addresses)
    for name, rule in {
        "link_open": _link_open, "link_close": _link_close, "image": _image, "fence": _code, "code_block": _code,
        "th_open": _cell, "td_open": _cell,
        # a reply is short, so its headings are all small; a document keeps their levels
        **({} if levels else {"heading_open": lambda *a: "<h4>", "heading_close": lambda *a: "</h4>\n"}),
        "table_open": lambda *a: f'<div class="box">{COPY}<div class="wide"><table>',
        "table_close": lambda *a: "</table></div></div>\n",
    }.items():
        md.add_render_rule(name, rule)
    return md


MD, DOCUMENT, NOTE = _build(), _build(levels=True), _build(levels=True, wiki=True)
FIELD = re.compile(r"([^\s:#\-\[{][^:]*):(?:\s+(.*))?")


# one value of an inline list: quoted, or up to the next comma that is not inside [[ ]]
ITEM = re.compile(r"""\s*("[^"]*"|'[^']*'|)((?:\[\[[^\[\]\n]{0,300}\]\]|[^,])*)(?:,|$)""")
DATE = re.compile(r"\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d)?)?")
NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def _value(text: str) -> str:
    text = text.strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1]
    return text


def _date(text: str) -> str:
    """As 2026/12/22, or nothing if it is not a date."""
    if not DATE.fullmatch(text):
        return ""
    try:
        when = datetime.fromisoformat(text)
    except ValueError:
        return ""
    return f"{when:%Y/%m/%d %H:%M}" if len(text) > 10 else f"{when:%Y/%m/%d}"


def _field(name: str, first: str, more: list[str]) -> str:
    """One field of a note: its type, its name, and each of its values apart."""
    first = first.strip()
    if first in ("|", ">", "|-", ">-"):
        first = ""
    inline = first.startswith("[") and not (first.startswith("[[") and first.endswith("]]"))
    if inline:
        first, more = " ".join([first, *more]), []
        inline = first.endswith("]")
    many = inline or bool(more) and all(line.startswith("-") for line in more)
    if inline:
        values = [_value(f[1] + f[2]) for f in ITEM.finditer(first[1:-1])]
    else:
        values = [_value(first), *(_value(line.removeprefix("- ")) for line in more)]
    kind = {"tags": "tags", "tag": "tags", "aliases": "aliases", "alias": "aliases"}.get(name.lower())
    if kind == "tags" and not many:
        values = [word for value in values for word in re.split(r"[,\s]+", value)]
    values = [value for value in values if value]
    if not kind:
        one = values[0] if len(values) == 1 and not many else ""
        if _date(one):
            kind, values = "date", [_date(one)]
        elif NUMBER.fullmatch(one):
            kind = "number"
        elif one in ("true", "false"):
            kind = "checkbox"
        else:
            kind = "list" if many else "text"
    apart = kind in ("tags", "aliases", "list") or len(values) > 1
    shown = "".join(f"<span>{_words(v)}</span>" if apart else _words(v) for v in values)
    return f'<div data-type="{kind}"><dt>{escape(name)}</dt><dd>{shown}</dd></div>'


def _words(text: str) -> str:
    """Escaped, with wikilinks as in the body."""
    parts, end = [], 0
    for found in WIKILINK.finditer(text):
        target, _, label = found[2].partition("|")
        parts += [str(escape(text[end:found.start()])), f'<span class="wikilink">{escape(label or target)}</span>']
        end = found.end()
    return "".join(parts) + str(escape(text[end:]))


def _front(text: str) -> tuple[str, str]:
    """The fields at the head of a note, as a list, and the rest. Nothing of it is left out."""
    lines = text.replace("\r\n", "\n").split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        return "", text
    end = lines.index("---", 1)
    head = [line for line in lines[1:end] if line.strip()]
    if not head or not FIELD.fullmatch(head[0]):
        return "", text  # two rules with something between them
    fields = []
    for line in head:
        found = FIELD.fullmatch(line)
        if found:
            fields.append((found[1], found[2] or "", []))
        else:
            fields[-1][2].append(line.strip())
    rows = "".join(_field(*field) for field in fields)
    return f'<p class="front-title">屬性</p>\n<dl class="front">{rows}</dl>\n', "\n".join(lines[end + 1:])


def render_note(text: str) -> Markup:
    """A Markdown file from a repo: the fields at its head, and [[links]] as words."""
    front, body = _front(text)
    return Markup(front) + render(body, md=NOTE)


def render(text: str, levels: bool = False, md: MarkdownIt | None = None) -> Markup:
    try:
        return Markup((md or (DOCUMENT if levels else MD)).render(text))
    except RecursionError:
        return Markup(f"<pre>{escape(text)}</pre>")
