"""Long content the agent hands over: found in a reply, stored, and turned into something safe to show."""
import base64
import csv
import io
import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath

import nh3
from markupsafe import escape

from app.highlight import Budget, coloured, language_of
from app.render import COPY, code_box, render, render_note

KINDS = {"markdown": "md", "text": "txt", "csv": "csv", "html": "html"}  # and the ending of a download
MAX_BYTES = 1_000_000
MAX_COUNT = 5
MAX_ROWS = 1000
csv.field_size_limit(10_000_001)  # as long as a whole file; the default makes long cells an error
ENDINGS = {".md": "markdown", ".csv": "csv", ".html": "html", ".htm": "html", ".ipynb": "notebook", ".pdf": "pdf",
           ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".svg": "image/svg+xml"}
LABELS = {"markdown": "文件", "csv": "表格", "html": "報告", "text": "文字", "notebook": "notebook", "pdf": "PDF"}
NUMBER = re.compile(r"[-+]?[\d,]*\.?\d+(e[-+]?\d+)?%?", re.IGNORECASE)
RIGHT = ' class="right"'
FENCE = re.compile(r" {0,3}(`{3,})(.*)")


@dataclass
class NewArtifact:
    kind: str
    title: str
    body: str = ""
    repo: str = ""  # a file on the user's computer: only where it is, never what is in it
    path: str = ""


def clean(text: str) -> str:
    """Replace lone surrogates: JSON may contain them, SQLite and UTF-8 cannot."""
    return text.encode("utf-8", "replace").decode("utf-8")


def form(kind: str, name: str) -> str:
    """How something is shown. A file says so by its ending."""
    return ENDINGS.get(PurePosixPath(name).suffix.lower(), "text") if kind == "file" else kind


def label(artifact) -> str:
    shown = form(artifact.kind, artifact.path)
    return LABELS.get(shown, "圖片")


def is_page(kind: str, name: str) -> bool:
    """A whole page of its own, which belongs in a closed frame."""
    return form(kind, name) in ("html", "notebook")


def _head(info: str) -> tuple[str, str] | None:
    if not info.startswith("artifact "):
        return None
    try:
        data = json.loads(info[len("artifact "):])
        kind, title = data["kind"], data["title"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    if kind not in list(KINDS) or not isinstance(title, str) or not title.strip():
        return None
    return kind, clean(" ".join(title.split()))[:100]


def mark(title: str) -> str:
    """What stays in the reply where an artifact was."""
    return f"〔成品：{title}〕"


def _end(lines: list[str], start: int, ticks: str, nested: bool) -> int | None:
    """The line that closes the block opened at start. Nested: code blocks inside it close first."""
    depth = 0
    for i in range(start + 1, len(lines)):
        fence = FENCE.fullmatch(lines[i])
        if not fence or len(fence[1]) < len(ticks):
            continue
        if fence[2].strip():
            depth += nested
        elif depth:
            depth -= 1
        else:
            return i
    return None


def take_artifacts(reply: str) -> tuple[str, list[NewArtifact]]:
    """The reply without its artifact blocks. Whatever is not a proper block stays in the text."""
    lines, kept, found, i = reply.split("\n"), [], [], 0
    while i < len(lines):
        fence = FENCE.fullmatch(lines[i])
        # agents often forget the longer fence that a block with code inside needs
        end = fence and ((_head(fence[2].strip()) and _end(lines, i, fence[1], True))
                         or _end(lines, i, fence[1], False))
        if not end:
            kept.append(lines[i])
            i += 1
            continue
        head, body = _head(fence[2].strip()), "\n".join(lines[i + 1:end])
        if head and len(found) < MAX_COUNT and len(body.encode()) <= MAX_BYTES:
            found.append(NewArtifact(*head, body))
            kept.append(mark(head[1]))
        else:
            kept += lines[i:end + 1]
        i = end + 1
    return "\n".join(kept), found


def _csv(text: str) -> str:
    try:
        rows = [row for row in csv.reader(io.StringIO(text)) if row]
    except csv.Error:
        return _text(text)
    if not rows:
        return '<p class="empty">沒有資料</p>'
    cells = {}  # what each column holds, without the blanks; the first one names the rows
    for row in rows[1:MAX_ROWS + 1]:
        for i, cell in enumerate(row):
            if cell.strip():
                cells.setdefault(i, []).append(cell.strip())
    numbers = {i for i, column in cells.items() if i and all(NUMBER.fullmatch(cell) for cell in column)}

    def line(row, tag):
        return "<tr>" + "".join(f'<{tag}{RIGHT if i in numbers else ""}>{escape(cell)}</{tag}>'
                                for i, cell in enumerate(row)) + "</tr>"

    note = f"共 {len(rows) - 1:,} 列" + (f"，先顯示 {MAX_ROWS:,} 列；完整內容請下載" if len(rows) - 1 > MAX_ROWS else "")
    return (f'<p class="empty">{note}</p><div class="box">{COPY}<div class="wide"><table class="sortable"><thead>'
            f"{line(rows[0], 'th')}</thead><tbody>{''.join(line(r, 'td') for r in rows[1:MAX_ROWS + 1])}"
            "</tbody></table></div></div>")


def _text(text: str, language: str = "") -> str:
    return code_box(coloured(text, language))


SVG = {"svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text", "tspan", "defs",
       "lineargradient", "radialgradient", "stop", "clippath"}
SVG_ATTRIBUTES = {
    "viewbox", "viewBox", "width", "height", "x", "y", "x1", "x2", "y1", "y2", "cx", "cy", "r", "rx", "ry", "d", "points",
    "dx", "dy", "fill", "fill-opacity", "stroke", "stroke-width", "stroke-dasharray", "stroke-linecap", "opacity",
    "transform", "text-anchor", "dominant-baseline", "font-size", "font-weight", "offset", "stop-color", "id",
    "preserveAspectRatio", "class", "style"}
TAGS = (nh3.ALLOWED_TAGS - {"img", "a", "area", "map"}) | SVG | {"a", "style", "section", "main", "header", "footer",
                                                                "figure", "figcaption", "caption", "colgroup", "col"}


def _picture(mime: str, data: str) -> str:
    """As an image, where nothing inside an SVG can run or load."""
    data = "".join(data.split())
    return f'<img src="data:{mime};base64,{data}" alt="">' if re.fullmatch(r"[A-Za-z0-9+/=]+", data) else ""


def _joined(value) -> str:
    if isinstance(value, list):
        value = "".join(v for v in value if isinstance(v, str))
    return value if isinstance(value, str) else ""


def _plain(value) -> str:
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", _joined(value))
    return f"<pre>{escape(text)}</pre>" if text.strip() else ""


def _markdown(value) -> str:
    # addresses are shown beside the words; in the frame they are not for clicking
    return str(render(_joined(value), levels=True)).replace('<a href="', '<a title="')


def _script_note(html: str) -> str:
    return ('<p class="note">這份內容需要腳本，無法顯示。以下是不需要腳本的部分。</p>'
            if re.search(r"<script\b", html, re.I) else "")


def _html_output(html: str) -> str:
    seen = clean_html(html, drop_scoped=True)
    # colours of its own, and drawings, were made for a white page
    paper = " paper" if re.search(r"background|<svg\b", seen, re.I) else ""
    return f'{_script_note(html)}<div class="wide{paper}">{seen}</div>'


def _output(output) -> str:
    if not isinstance(output, dict):
        return ""
    if output.get("output_type") == "stream":
        return _plain(output.get("text"))
    if output.get("output_type") == "error":
        trace = output.get("traceback")
        return _plain("\n".join(t for t in trace if isinstance(t, str)) if isinstance(trace, list) else "")
    data = output.get("data")
    if not isinstance(data, dict):
        return ""
    for mime in ("image/png", "image/jpeg"):
        if mime in data:
            return _picture(mime, _joined(data[mime]))
    if "image/svg+xml" in data:
        svg = _joined(data["image/svg+xml"]).encode("utf-8", "replace")
        return _picture("image/svg+xml", base64.b64encode(svg).decode())
    if "text/html" in data:
        return _html_output(_joined(data["text/html"]))
    if "text/markdown" in data:
        return _markdown(data["text/markdown"])
    return _plain(data.get("text/plain"))


def _notebook(data: bytes) -> str:
    """What is saved in it, in order. Nothing is run."""
    try:
        cells = json.loads(data)["cells"]
        if not isinstance(cells, list):
            raise TypeError
    except (ValueError, KeyError, TypeError, RecursionError):
        return '<p class="note">無法讀取這個 notebook，請下載後用 Jupyter 打開。</p>'
    try:
        language = str(json.loads(data)["metadata"]["language_info"]["name"])
    except (KeyError, TypeError):
        language = "python"  # not said
    parts, budget = [], Budget()
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        source = _joined(cell.get("source"))
        if cell.get("cell_type") == "markdown":
            parts.append(_markdown(source))
        elif cell.get("cell_type") == "code":
            if source.strip():
                first = escape(source.strip().split("\n")[0][:80])
                parts.append(f"<details><summary><code>{first}</code></summary><pre>{budget.coloured(source, language)}</pre></details>")
            outputs = cell.get("outputs")
            parts += [_output(o) for o in outputs] if isinstance(outputs, list) else []
        else:
            parts.append(_plain(source))
    return "\n".join(parts) or '<p class="note">這個 notebook 是空的。</p>'


# a tag as nh3 writes it: every attribute quoted. A style comes with its content, which may look like tags
WRITTEN = re.compile(r'<(style)\b((?: [^\s="<>/]+="[^"]*")*)>.*?</style>|<[a-zA-Z][^\s/>]*(?: [^\s="<>/]+="[^"]*")*>', re.DOTALL)


def _drop_scoped(found: re.Match) -> str:
    """Without <style scoped>: browsers ignore "scoped", so its rules would reach the whole page."""
    scoped = found[1] and "scoped" in re.findall(r' ([^\s="]+)="[^"]*"', found[2])
    return "" if scoped else found[0]


def clean_html(html: str, drop_scoped: bool = False) -> str:
    """Only what can be seen. The frame around it forbids the rest too; this is the first of two locks."""
    attributes = {tag: {"class", "style", "id", "title", "colspan", "rowspan", "align", "valign"} for tag in TAGS}
    attributes |= {tag: SVG_ATTRIBUTES for tag in SVG} | {"a": {"href"}}
    scoped = []

    def seen(tag, attribute, value):
        if tag == "style" and attribute == "scoped":
            scoped.append(tag)
        return value

    if drop_scoped:
        attributes["style"] = attributes["style"] | {"scoped"}  # kept by the parser, so that it can be found
    attributes["*"] = set()  # else a title or lang may stand before the href and hide it from the line below
    options = dict(attributes=attributes, link_rel=None, url_schemes={"http", "https"})
    out = nh3.clean(html, tags=TAGS, clean_content_tags={"script"}, attribute_filter=seen, **options)
    if scoped:
        # inside a drawing a style may hold further elements, styles too, which the pattern cannot follow:
        # there the parser takes out every style
        if re.search(r"<(svg|math)\b", html, re.I):
            del attributes["style"]  # nh3 refuses attributes for a tag it is to remove
            out = nh3.clean(html, tags=TAGS - {"style"}, clean_content_tags={"script", "style"}, **options)
        else:
            out = WRITTEN.sub(_drop_scoped, out)
    # not clickable; the frame's own style sheet shows the address as text
    return out.replace('<a href="', '<a data-href="')


FRAME = """<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><style>
:root{color-scheme:light}body{margin:12px;background:#fff;color:#1d1d1f;font:15px/1.6 system-ui,sans-serif}
table{border-collapse:collapse}th,td{border-bottom:1px solid #ddd;padding:4px 12px 4px 0;text-align:left}
pre{overflow-x:auto;white-space:pre-wrap}img{max-width:100%;height:auto}.wide{overflow-x:auto}.copy{display:none}
summary{cursor:pointer;color:#66666b}a[data-href]::after{content:"（" attr(data-href) "）"}
.note{color:#8a4b00}</style>"""


# a notebook follows the colours of the workbench (style.css); a report of its own keeps the white it was made for
THEME = """<style>
:root{color-scheme:light dark}body{background:light-dark(#fff,#191a1c);color:light-dark(#1d1d1f,#e8e8e6)}
a{color:light-dark(#0b57d0,#9cc0ff)}th,td{border-color:light-dark(#e4e4e0,#323337)}summary{color:light-dark(#66666b,#a0a0a4)}
.note{color:light-dark(#8a4b00,#ffc37a)}pre{background:light-dark(#f2f2ef,#26272b);padding:8px 10px;border-radius:8px}
.paper{color-scheme:light;background:#fff;color:#1d1d1f;padding:0 8px;border-radius:6px}
.dataframe th,.dataframe td{white-space:nowrap;padding-left:8px}.right{text-align:right}
.k{color:light-dark(#8f2fa8,#d8a0ee)}.s{color:light-dark(#1b6e3a,#7fd6a0)}.c{color:light-dark(#66666b,#a0a0a4);font-style:italic}
.n{color:light-dark(#8a4b00,#ffc37a)}.f,.m{color:light-dark(#0b57d0,#9cc0ff)}.d{color:light-dark(#b3261e,#ff9d94)}
details{margin:8px 0}
@media (prefers-color-scheme:dark){img{box-sizing:border-box;background:#fff;padding:8px;border-radius:6px}}</style>"""


def to_html(kind: str, name: str, data: bytes) -> tuple[str, bool]:
    """HTML to show, and whether it is a whole page that belongs in a closed frame."""
    download = '<p class="empty">這種檔案不能在這裡顯示，請下載。</p>'
    shown = form(kind, name)
    if shown == "notebook":
        return clean(FRAME + THEME + _notebook(data)), True
    if shown == "pdf":
        return download, False
    if "/" in shown:
        return _picture(shown, base64.b64encode(data).decode()), False
    try:
        text = data.decode("utf-8-sig", errors="strict" if kind == "file" and shown == "text" else "replace")
    except UnicodeDecodeError:
        return download, False
    if shown == "html":
        return FRAME + _script_note(text) + clean_html(text), True
    if shown == "csv":
        return _csv(text), False
    note = ""
    if len(text) > MAX_BYTES:
        text, note = text[:MAX_BYTES], '<p class="empty">內容很長，只顯示開頭；完整內容請下載。</p>'
    if shown == "markdown":
        return note + str(render_note(text) if kind == "file" else render(text, levels=True)), False
    # the differences of an improvement, as git writes them, name no language of their own
    language = language_of(name) if kind == "file" else "diff" if text.startswith("diff --git ") else ""
    return note + _text(text, language), False
