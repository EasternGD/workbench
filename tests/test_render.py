import pytest

from app.render import render


def test_link_shows_its_whole_address():
    html = render("[報告](https://a.example/x?q=1)")
    assert 'href="https://a.example/x?q=1"' in html and "報告（https://a.example/x?q=1）" in html
    assert 'target="_blank"' in html and 'rel="noopener noreferrer"' in html


def test_bare_address_becomes_a_link_shown_once():
    assert render("看 https://a.example/x").count("https://a.example/x") == 2  # href and text


def test_the_shown_address_is_the_real_one():
    # a link whose text looks like another site still shows where it goes
    html = render("[https://good.example](https://evil.example/?holdings=1)")
    assert "https://good.example（https://evil.example/?holdings=1）" in html


def test_an_address_ends_where_chinese_text_begins():
    assert 'href="https://a.example/x"' in render("來源：https://a.example/x，下一句")
    assert 'href="https://a.example/x"' in render("（https://a.example/x）")


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", "file:///etc/passwd", "/cards/1",
                                 "//a.example"])
def test_other_addresses_are_not_links(url):
    html = render(f"[x]({url})")
    assert "<a" not in html and url.split(",")[0] in html


def test_images_and_html_are_text():
    html = render("![圖](https://a.example/i.png) <img src=x onerror=y> <script>z</script>")
    assert "<img" not in html and "<script" not in html and "https://a.example/i.png" in html


def test_table_code_nesting_and_quote():
    html = render("|a|b|\n|-|-|\n|1|2|\n\n- 一\n  - 二\n\n> 引\n\n**粗** `碼`\n\n```py\nx=1\n```")
    for part in ("<th>a</th>", "<td>2</td>", "<blockquote>", "<strong>粗</strong>", "<code>碼</code>", 'x=<span class="n">1</span>'):
        assert part in html
    assert html.count("<ul>") == 2 and html.count('class="box"') == 2


def test_code_is_not_changed():
    assert "https://a.example/x，y" in render("```\nhttps://a.example/x，y\n```")


def test_right_aligned_numbers_and_single_line_breaks():
    html = render("|a|\n|-:|\n|1|\n\n第一行\n第二行")
    assert 'class="right"' in html and "style=" not in html  # the page's rules forbid inline styles
    assert "第一行<br>" in html


@pytest.mark.parametrize("text", ["", "```\n沒有結尾", "[" * 5000, "> " * 3000 + "x", "|a|\n|-|"])
def test_odd_text_is_shown_not_lost(text):
    html = render(text)
    assert "沒有結尾" in html or "沒有結尾" not in text
