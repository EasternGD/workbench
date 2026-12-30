import time
import tracemalloc

import pytest

from app.artifacts import to_html
from app.highlight import MAX_COLOURED, coloured, language_of
from app.render import render, render_note


def span(kind, text):
    return f'<span class="{kind}">{text}</span>'


@pytest.mark.parametrize("language, source, parts", [
    ("python", "def f(): return 1  # x", [("k", "def"), ("f", "f"), ("n", "1"), ("c", "# x")]),
    ("js", "const a = `b`; // c\n/* d */ function go() {}", [("k", "const"), ("s", "`b`"), ("c", "// c"), ("c", "/* d */"), ("f", "go")]),
    ("sql", "SELECT name FROM t WHERE a = 'x''y' -- c", [("k", "SELECT"), ("k", "FROM"), ("s", "&#39;x&#39;&#39;y&#39;"), ("c", "-- c")]),
    ("bash", 'if [ "$A" ]; then echo ${B} a#b # c\nfi', [("k", "if"), ("s", "&#34;$A&#34;"), ("m", "${B}"), ("c", "# c"), ("k", "fi")]),
    ("json", '{"a": "b", "n": -1.5, "t": true}', [("f", "&#34;a&#34;"), ("s", "&#34;b&#34;"), ("n", "-1.5"), ("k", "true")]),
    ("yaml", "name: demo # c\non: true", [("f", "name"), ("c", "# c"), ("k", "true")]),
    ("toml", '[tool]\nx = "y"', [("f", "[tool]"), ("f", "x"), ("s", "&#34;y&#34;")]),
    ("html", '<!-- c --><a href="x">t</a>', [("c", "&lt;!-- c --&gt;"), ("k", "&lt;a"), ("s", "&#34;x&#34;")]),
    ("css", "a { color: #fff; margin: 2px } /* c */", [("f", "color"), ("n", "#fff"), ("n", "2px"), ("c", "/* c */")]),
    ("diff", "@@ -1 +1 @@\n-old\n+new\n same", [("f", "@@ -1 +1 @@"), ("d", "-old"), ("s", "+new")]),
    ("c++", "int main() { return 0; } // c", [("k", "int"), ("k", "return"), ("n", "0"), ("c", "// c")]),
    ("go", "func main() {}", [("k", "func"), ("f", "main")]),
    ("r", "f <- function(x) TRUE # c", [("k", "function"), ("k", "TRUE"), ("c", "# c")]),
])
def test_languages_are_coloured(language, source, parts):
    html = coloured(source, language)
    for kind, text in parts:
        assert span(kind, text) in html, (kind, text)


@pytest.mark.parametrize("language", ["", "text", "nonsense"])
def test_unknown_or_unnamed_language_is_only_escaped(language):
    assert coloured("if <b> 1", language) == "if &lt;b&gt; 1"


def test_nothing_is_lost_or_left_unescaped():
    import html as htmllib
    import re
    source = '<script>"a</script> \'b # /* c <i>\n-- d </x> @e $f {g: 1}'
    for language in ("python", "js", "sql", "bash", "json", "yaml", "toml", "html", "css", "diff", "c", "r"):
        out = coloured(source, language)
        assert htmllib.unescape(re.sub(r"<span class=\"\w\">|</span>", "", out)) == source, language
        assert "<script" not in out and "<i>" not in out


@pytest.mark.parametrize("show", [render, render_note])
def test_markdown_and_replies_share_the_colouring(show):
    html = show("```SQL title\nselect 1\n```")
    assert span("k", "select") in html and 'class="copy"' in html
    assert "<span" not in show("```\nselect 1\n```") and "<span" not in show("    select 1")


def test_code_files_are_coloured_by_their_ending():
    assert language_of("a/b.py") == "python" and language_of("Makefile") == ""
    html, isolated = to_html("file", "run.sh", b"echo hi # c")
    assert span("c", "# c") in html and not isolated
    assert "<span" not in to_html("file", "a.log", b"if 1")[0]
    assert "<span" not in to_html("text", "a.py", b"if 1")[0]  # a title, not a file name


@pytest.mark.parametrize("language", ["python", "js", "sql", "bash", "json", "yaml", "toml", "html", "css", "diff"])
@pytest.mark.parametrize("piece", ['"\\', "/*", "<!--", "' ", " \n", "a-", "<a ", "$", ".", "-", "a", "a.", ";a:", "1"])
def test_no_text_makes_it_slow(language, piece):
    start = time.perf_counter()
    coloured(piece * (20_000 // len(piece)), language)
    assert time.perf_counter() - start < 1


def test_one_page_colours_only_so_much():
    block = "```py\n" + "1 " * (MAX_COLOURED // 3) + "\n```\n"
    assert render(block * 3).count('<div class="box">') == 3
    tracemalloc.start()
    try:
        html = render(block * 3)
        assert tracemalloc.get_traced_memory()[1] < 60_000_000
    finally:
        tracemalloc.stop()
    assert html.count('<span class="n">') == MAX_COLOURED // 3  # the first block only
