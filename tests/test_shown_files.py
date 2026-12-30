import base64
import json
import time
import tracemalloc
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import sample
from app.actions import parse_actions
from app.artifacts import NewArtifact, to_html
from app.files import FileError
from app.render import render
from app.store import TZ, Store
from app.web import create_app, hash_password
from app.worker import process_one
from tests.fakes import FakeRun, actions, new_card

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


def notebook(*cells):
    return json.dumps({"nbformat": 4, "metadata": {}, "cells": list(cells)}).encode()


def code(source, *outputs):
    return {"cell_type": "code", "source": source, "outputs": list(outputs)}


def shown(kind="display_data", **data):
    return {"output_type": kind, "data": {k.replace("_", "/", 1).replace("__", "+"): v for k, v in data.items()}}


class FakeFiles:
    def __init__(self, **files):
        self.files, self.asked = files, []

    def get(self, repo, path):
        self.asked.append((repo, path))
        found = self.files.get(path.replace(".", "_"), "missing")
        if isinstance(found, str):
            raise FileError(found)
        return found


def test_show_is_read_and_bad_items_are_skipped():
    good = {"repo": "shop", "path": "/repos/shop/a/b.ipynb", "title": " 比較\n圖 "}
    _, found = parse_actions(actions("x", show=[good, {"repo": "r", "path": "c.png"}, {"repo": "r"}, "x", None,
                                                {"repo": 1, "path": "y"}, {"repo": "r", "path": " "}]))
    assert found.show == [NewArtifact("file", "比較 圖", repo="shop", path="a/b.ipynb"),
                          NewArtifact("file", "c.png", repo="r", path="c.png")]
    assert parse_actions(actions("x", show="abc"))[1].show == []


def test_files_and_own_content_share_the_limit(tmp_path):
    store = Store(str(tmp_path / "w.db"))
    store.add_message("user", "x")
    blocks = "\n".join(f'```artifact {{"title": "t{i}", "kind": "text"}}\nx\n```' for i in range(3))
    run = FakeRun(new_card(), actions(f"結論\n{blocks}", show=[{"repo": "r", "path": f"{i}.md"} for i in range(4)]))
    process_one(store, run, datetime.now(TZ))
    [card] = store.open_cards()
    assert [a.title for a in store.artifacts(card.id)] == ["t0", "t1", "t2", "0.md", "1.md"]


@pytest.mark.parametrize("name, data, expected", [
    ("a.MD", b"# x", "<h1>x</h1>"), ("a.csv", b"a\n1", ">1</td>"), ("a.py", "x = '中'".encode(), "中"),
    ("a.png", base64.b64decode(PNG), f'<img src="data:image/png;base64,{PNG}"'), ("a.jpeg", b"x", "data:image/jpeg;"),
    ("a.svg", b"<svg onload='x()'/>", '<img src="data:image/svg+xml;base64,'),
    ("a.bin", b"\xff\xfe\x00", "請下載"), ("a.pdf", b"%PDF-1", "請下載"),
])
def test_kind_follows_the_name(name, data, expected):
    html, isolated = to_html("file", name, data)
    assert expected in html and not isolated and "onload" not in html


def test_very_long_text_is_cut_with_a_note():
    html, _ = to_html("file", "a.log", b"x" * 3_000_000)
    assert len(html) < 1_100_000 and "請下載" in html


def test_notebook_in_order():
    html, isolated = to_html("file", "a.ipynb", notebook(
        {"cell_type": "markdown", "source": ["# 標題\n", "[站](https://e.example/a)"]},
        code(["x = 1\n", "x"], {"output_type": "stream", "text": ["第一", "行"]}, shown(image_png=PNG[:40] + "\n" + PNG[40:])),
        code("df", shown("execute_result", text_html=["<table><tr><td>表格</td></tr></table>", "<script>evil()</script>"],
                         text_plain="純文字版")),
        code("1/0", {"output_type": "error", "traceback": ["\x1b[0;31mZeroDivisionError\x1b[0m: <b>"]}),
        code("plot", shown(image_svg__xml="<svg onload='x()'/>")), code("", shown(text_plain="結尾")),
        {"cell_type": "raw", "source": "原始"}))
    assert isolated
    order = ["<h1>標題", "<details>", "x = 1", "第一行", f"base64,{PNG}", "表格", "ZeroDivisionError: &lt;b&gt;",
             "data:image/svg+xml;base64,", "結尾", "原始"]
    assert [html.index(o) for o in order] == sorted(html.index(o) for o in order)
    for gone in ("evil()", "\x1b", "純文字版", "<details open", ' href="', "onload"):
        assert gone not in html, gone


@pytest.mark.parametrize("data", [b"{oops", b"[]", b'{"cells": 3}', b'{"nbformat": 3, "worksheets": []}', b"\xff",
                                  b"[" * 100_000])
def test_broken_notebook(data):
    assert "無法讀取這個 notebook" in to_html("file", "a.ipynb", data)[0]


def test_odd_cells_do_not_break_the_rest():
    html, _ = to_html("file", "a.ipynb", notebook(
        3, {}, code(5), code("a", 7, {"output_type": "display_data"}, shown(image_png="<x>")), code("還在")))
    assert "還在" in html and "<x>" not in html


@pytest.fixture
def page(tmp_path):
    store = Store(str(tmp_path / "w.db"))
    files = FakeFiles(a_md=b"# hello", b_ipynb=notebook(code("看得到")), off_md="offline", env_md="hidden",
                      big_md="too_big", busy_md="busy", bad_md="failed", big_ipynb="too_big")
    client = TestClient(create_app(store, hash_password("pw"), "s" * 32, files=files), follow_redirects=False)
    client.post("/login", data={"password": "pw"})
    card = store.create_card("c", "user")
    turn = store.add_turn(card, "agent", "結論")

    def open_file(path, part="part"):
        return client.get(f"/artifacts/{store.add_artifact(turn, NewArtifact('file', 't', repo='r', path=path))}/{part}")
    open_file.files, open_file.card, open_file.client = files, card, client
    return open_file


def test_file_pages(page):
    answer = page("a.md")
    assert "<h1>hello</h1>" in answer.text and "r/a.md" in answer.text
    assert answer.headers["cache-control"] == "no-store"
    assert "<iframe sandbox" in page("b.ipynb").text
    view = page("b.ipynb", "view")
    assert "看得到" in view.text and view.headers["content-security-policy"].startswith("sandbox;")
    assert view.headers["cache-control"] == "no-store"
    raw = page("sub/a.md", "raw")
    assert raw.status_code == 404
    raw = page("a.md", "raw")
    assert raw.content == b"# hello" and "a.md" in raw.headers["content-disposition"]
    assert raw.headers["cache-control"] == "no-store"
    assert "notebook" in page.client.get(f"/cards/{page.card}").text


@pytest.mark.parametrize("path, words", [
    ("off.md", "電腦沒有連線"), ("none.md", "找不到"), ("env.md", "已遮住"), ("big.md", "太大"), ("busy.md", "再試一次"),
    ("bad.md", "讀取時出錯")])
def test_why_a_file_does_not_open(page, path, words):
    text = page(path).text
    assert words in text and f"r/{path}" in text
    assert page(path, "raw").status_code != 200


def test_why_a_notebook_does_not_open(page):
    assert "太大" in page("big.ipynb", "view").text


def test_notebook_markdown_keeps_heading_levels():
    html, _ = to_html("file", "a.ipynb", notebook(
        {"cell_type": "markdown", "source": "# 大\n\n## 中\n\n|a|b|\n|--|--:|\n|1|2|"},
        code("", shown(text_markdown="### 小", text_plain="<IPython.core.display.Markdown object>"))))
    assert "<h1>大</h1>" in html and "<h2>中</h2>" in html and "<h3>小</h3>" in html and "<table>" in html
    assert "IPython.core" not in html


def test_notebook_table_keeps_its_shape_and_drops_scoped_style():
    table = ('<div><style scoped>\n.dataframe th { color: red }\n</style><style type="text/css">#T_1 td{color:#000}</style>'
             '<table class="dataframe"><thead><tr valign="top"><th rowspan="2" colspan="3">h</th></tr></thead></table></div>')
    html, _ = to_html("file", "a.ipynb", notebook(code("df", shown(text_html=table, text_plain="純"))))
    assert "color: red" not in html and "#T_1 td" in html and "純" not in html
    for kept in ('valign="top"', 'rowspan="2"', 'colspan="3"', 'class="dataframe"'):
        assert kept in html, kept


def test_notebook_code_is_coloured():
    source = 'import os  # 說明 <b>\n%matplotlib inline\n@cache\ndef f(x):\n    return "a # <i>" + f\'{x}\' + 1.5\n"""未結束'
    html, _ = to_html("file", "a.ipynb", notebook(code(source)))
    for part in ('<span class="k">import</span>', '<span class="c"># 說明 &lt;b&gt;</span>', '<span class="m">@cache</span>',
                 '<span class="k">def</span> <span class="f">f</span>', '<span class="s">&#34;a # &lt;i&gt;&#34;</span>',
                 '<span class="n">1.5</span>', '<span class="s">&#34;&#34;&#34;未結束</span>'):
        assert part in html, part
    assert "<b>" not in html and "<i>" not in html


def test_other_languages_are_not_coloured_as_python():
    def shown_in(language):
        data = json.dumps({"metadata": {"language_info": {"name": language}}, "cells": [code("def (x) 1")]}).encode()
        return to_html("file", "a.ipynb", data)[0]

    assert '<span class="k">' not in shown_in("R")  # "def" means nothing there
    assert "<span class=" not in shown_in("unheard-of")


def test_only_notebooks_follow_the_theme():
    assert "color-scheme:light dark" in to_html("file", "a.ipynb", notebook())[0]
    assert "light dark" not in to_html("html", "t", b"<p>x</p>")[0]


@pytest.mark.parametrize("sneaky", [
    '<style data-a="a>b" scoped>p{color:red}</style>', "<!-- <style> --><style scoped>p{color:red}</style>",
    '<style SCOPED type="text/css">p{color:red}</style>', "<style scoped>p{color:red}",
    "<svg><style scoped>p{color:red}</style></svg>",
    "<svg><style><style scoped>p.t{color:red}</style></style></svg>",
    '<svg><style><a title="</style>"><style scoped>p.t{color:red}</style>',
    "<svg><style><g><style><style scoped>p.t{color:red}</style></style></g></style></svg>",
    "<math><style><style scoped>p.t{color:red}</style></style></math>",
    '<math><mtext><table><mglyph><style><style scoped>p.t{color:red}</style>'])
def test_no_scoped_style_gets_through(sneaky):
    html, _ = to_html("file", "a.ipynb", notebook(code("", shown(text_html=sneaky))))
    assert "color:red" not in html


def test_only_the_attribute_makes_a_style_scoped():
    kept = '<style title="scoped <style scoped>">p{color:red}</style><style>a::after{content:"<style scoped>"}</style><b>x</b>'
    html, _ = to_html("file", "a.ipynb", notebook(code("", shown(text_html=kept))))
    assert "p{color:red}" in html and "a::after" in html and "<b>x</b>" in html


@pytest.mark.parametrize("source", ['x = "' + "a" * 2_000_000 + '"', 'x = """' + "a" * 2_000_000, "1 " * 1_000_000])
def test_very_long_code_takes_little_memory(source):
    data = notebook(code(source))
    tracemalloc.start()
    try:
        html, _ = to_html("file", "a.ipynb", data)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 40_000_000 and source[-100:-1] in html


def test_note_front_matter_reads_as_fields():
    note = b'---\ntitle: "A <b>"\ntags:\n  - one\n  - two\naliases: [x, y]\nsee: "[[Other note]]"\n---\n# Body\n'
    html, _ = to_html("file", "a.md", note)
    for part in ("<dt>title</dt><dd>A &lt;b&gt;</dd>", "<dt>tags</dt><dd><span>one</span><span>two</span></dd>",
                 "<dt>aliases</dt><dd><span>x</span><span>y</span></dd>",
                 '<span class="wikilink">Other note</span>', "<h1>Body</h1>"):
        assert part in html, part
    assert "<hr" not in html and "---" not in html


def front(head):
    return to_html("file", "a.md", f"---\n{head}\n---\n".encode())[0]


@pytest.mark.parametrize("head, kind, shown", [
    ("title: 甲, 乙", "text", "甲, 乙"), ("created: 2026-12-22", "date", "2026/12/22"),
    ('at: "2026-12-22T09:05:00"', "date", "2026/12/22 09:05"), ("bad: 2026-13-45", "text", "2026-13-45"),
    ("n: -1.5", "number", "-1.5"), ("done: true", "checkbox", "true"), ("empty:", "text", ""),
    ("tags: a, b c", "tags", "<span>a</span><span>b</span><span>c</span>"),
    ("tag: solo", "tags", "<span>solo</span>"), ("aliases: 一個, 名字", "aliases", "<span>一個, 名字</span>"),
    ("sources: []", "list", ""), ("sources:\n- a\n- '[[p|短名]]'", "list",
                                 '<span>a</span><span><span class="wikilink">短名</span></span>'),
    ('sources: ["a, b", Tom\'s, Ann\'s, [[c, d]]]', "list",
     '<span>a, b</span><span>Tom&#39;s</span><span>Ann&#39;s</span><span><span class="wikilink">c, d</span></span>'),
    ("sources: [\n  a,\n  <b>\n]", "list", "<span>a</span><span>&lt;b&gt;</span>"),
    ("about: |\n  第一行\n  第二行", "text", "<span>第一行</span><span>第二行</span>")])
def test_note_fields_show_by_type(head, kind, shown):
    name = head.partition(":")[0]
    html = front(head)
    assert f'<div data-type="{kind}"><dt>{name}</dt><dd>{shown}</dd></div>' in html, html


def test_note_fields_have_a_title():
    assert '<p class="front-title">屬性</p>\n<dl class="front">' in front("a: 1")


@pytest.mark.parametrize("head", ["a: [" + "[[" * 100_000 + "]", 'a: [' + '"' * 100_000 + "]",
                                  "a: [" + " " * 100_000 + "]", "a: [\n" + "  x,\n" * 100_000])
def test_long_lists_do_not_take_long(head):
    started = time.monotonic()
    front(head)
    assert time.monotonic() - started < 20


@pytest.mark.parametrize("text", ["---\n\n只是分隔線\n\n---\n", "---\nnot closed: 1\n", "text\n---\na: 1\n---\n"])
def test_what_is_not_front_matter_stays(text):
    html, _ = to_html("file", "a.md", text.encode())
    assert "<dl" not in html and ("分隔線" in html or "1" in html)


def test_note_wikilinks_read_as_words():
    note = "見 [[Page]]、[[Long/path#part|短名]]、![[chart.png]]、`[[code]]`\n\n|a|\n|-|\n|[[p\\|格內]]|\n\n[網站](https://e.example)"
    html, _ = to_html("file", "a.md", note.encode())
    for part in ('<span class="wikilink">Page</span>', '<span class="wikilink">短名</span>', "（嵌入：chart.png）",
                 "<code>[[code]]</code>", '<span class="wikilink">格內</span>', 'href="https://e.example"'):
        assert part in html, part
    assert "Long/path" not in html


def test_replies_keep_their_brackets():
    assert "[[x]]" in render("[[x]]")


def test_many_open_brackets_do_not_take_long():
    started = time.monotonic()
    to_html("file", "a.md", b"[[" * 100_000)
    assert time.monotonic() - started < 20


def test_the_trial_has_a_card_with_a_note(tmp_path):
    store = Store(str(tmp_path / "w.db"))
    sample.fill(store)
    [note] = [a for c in store.open_cards() for a in store.artifacts(c.id) if a.path.endswith(".md")]
    html, _ = to_html("file", note.path, sample.read(note.repo, note.path))
    assert '<dl class="front">' in html and 'class="wikilink"' in html and "[[" not in html
