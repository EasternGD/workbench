"""Code to safe HTML, coloured by its language. Every block of code on a page goes through here.

Enough of each language to read by. Every alternative ends somewhere, so no input makes it slow.
A language that is not named or not known is left as it is: a guess would often be wrong on a few lines.
"""
import keyword
import re
from pathlib import PurePosixPath

from markupsafe import escape

MAX_COLOURED = 200_000  # characters of code on one page; colouring takes many times their size in memory

# the classes: c comment, s string (or added line), k keyword, n number, f name, m mark, d removed line
NUMBER = r"(?P<n>\b\d[\w.]*)"
WORD = r"(?P<w>\b[^\W\d]\w*)"
DOUBLE = r'"(?:\\.|[^"\\\n])*"?'
SINGLE = r"'(?:\\.|[^'\\\n])*'?"
BLOCK = r"/\*(?:[^*]|\*(?!/))*(?:\*/)?"


def _rules(*alternatives: str, flags: int = 0) -> re.Pattern:
    return re.compile("|".join(alternatives), re.MULTILINE | flags)


PYTHON = _rules(
    r"(?P<c>\#[^\n]*)",
    r"""(?P<s>(?:\b[rRbBuUfF]{1,2})?(?:\"\"\"(?:\\.|(?!\"\"\")[^\\])*(?:\"\"\")?|'''(?:\\.|(?!''')[^\\])*(?:''')?
        |"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?))""",
    r"(?P<m>^[ \t]*@[\w.]+)", NUMBER, WORD, flags=re.VERBOSE | re.DOTALL)
C_LIKE = _rules(rf"(?P<c>//[^\n]*|{BLOCK})", rf"(?P<s>{DOUBLE}|{SINGLE}|`(?:\\[\s\S]|[^`\\])*`?)", NUMBER, WORD)
SQL = _rules(rf"(?P<c>--[^\n]*|{BLOCK})", r"""(?P<s>'(?:''|[^'])*'?|"[^"\n]*"?)""", NUMBER, WORD)
SHELL = _rules(r"(?P<c>(?<![^\s;])\#[^\n]*)", r"""(?P<s>"(?:\\[\s\S]|[^"\\])*"?|'[^']*'?)""",
               r"(?P<m>\$(?:\{[^}\n]*\}?|\w+|[@*#?$!]))", r"(?P<skip>\\.|(?<![\w./-])[\w./-]*[./-][\w./-]*)", NUMBER, WORD)
R = _rules(r"(?P<c>\#[^\n]*)", rf"(?P<s>{DOUBLE}|{SINGLE})", NUMBER, WORD)
JSON = _rules(rf"(?P<s>{DOUBLE})", r"(?P<n>-?\b\d[\w.+-]*)", WORD, rf"(?P<c>//[^\n]*|{BLOCK})")
# YAML and TOML / INI: a name at the start of a line, then values
CONFIG = _rules(r"(?P<c>(?<!\S)[\#;][^\n]*)", r"(?P<f>^[ \t]*\[[^\]\n]*\]+)",
                r"(?P<key>^[ \t]*(?:-[ \t]+)?)(?P<name>[\w.-]+)(?=[ \t]*(?:=|:(?!\S)))",
                rf"(?P<s>{DOUBLE}|{SINGLE})", r"(?P<skip>(?<![\w.-])[\w.]*-[\w.-]*)", NUMBER, WORD)
MARKUP = _rules(r"(?P<c><!--(?:[^-]|-(?!->))*(?:-->)?)", r"(?P<k></?[A-Za-z!][\w:.-]*|/?>)",
                r"""(?P<s>(?<==)(?:"[^"]*"?|'[^']*'?))""", r"(?P<f>(?<=\s)[A-Za-z_:][\w:.-]*(?==))")
CSS = _rules(rf"(?P<c>{BLOCK})", rf"(?P<s>{DOUBLE}|{SINGLE})",
             r"(?P<key>(?:^|(?<=[{;]))[ \t]*)(?P<name>-{0,2}[A-Za-z][\w-]*)(?=[ \t]*:[^{};\n]*(?:;|\}|$))",
             r"(?P<k>@[\w-]+)", r"(?P<n>\#[0-9a-fA-F]{3,8}\b|(?<![\w-])-?(?:\d+\.)?\d+(?:%|[A-Za-z]+)?)",
             r"(?P<skip>[\w-]+)")
DIFF = _rules(r"(?P<f>^(?:@@|diff |\+\+\+|---)[^\n]*)", r"(?P<s>^\+[^\n]*)", r"(?P<d>^-[^\n]*)")

_words = lambda text: frozenset(text.split())  # noqa: E731
JS_WORDS = _words(
    "as async await break case catch class const continue debugger default delete do else enum export extends false "
    "finally for from function if implements import in instanceof interface let new null of return static super switch "
    "this throw true try type typeof undefined var void while with yield")
C_WORDS = _words(
    "abstract as async auto await bool boolean break byte case catch char class const continue decimal default defer "
    "delete do double else enum extends extern false final finally float fn for foreach func fun go goto if impl "
    "implements import in include int interface internal let long loop map match mod mut namespace new nil null nullptr "
    "object out override package private protected pub public range readonly ref return sealed select self short "
    "signed sizeof static string struct super switch template this throw throws trait true try type typedef typename "
    "union unsigned use using val var virtual void volatile when where while yield")
SQL_WORDS = _words(
    "add all alter and as asc begin between by case check column commit constraint create cross database default delete "
    "desc distinct drop else end except exists false foreign from full function grant group having if ilike in index "
    "inner insert intersect into is join key left like limit not null offset on or order outer over partition primary "
    "references returning revoke right rollback select set table then true union unique update using values view when "
    "where with")
SHELL_WORDS = _words("break case continue do done elif else esac exit export fi for function if in local return "
                     "select set shift source then trap unset until while")
R_WORDS = _words("FALSE Inf NA NULL NaN TRUE break else for function if in next repeat while")
CONSTANTS = _words("true false null yes no on off True False Null")

# name: (pattern, keywords, words that the next word names)
LANGUAGES = {
    "python": (PYTHON, frozenset(keyword.kwlist), _words("def class")),
    "javascript": (C_LIKE, JS_WORDS, _words("function class interface")),
    "c": (C_LIKE, C_WORDS, _words("class struct interface func fn fun trait enum")),
    "sql": (SQL, SQL_WORDS, frozenset()),
    "shell": (SHELL, SHELL_WORDS, _words("function")),
    "r": (R, R_WORDS, frozenset()),
    "json": (JSON, CONSTANTS, frozenset()),
    "config": (CONFIG, CONSTANTS, frozenset()),
    "markup": (MARKUP, frozenset(), frozenset()),
    "css": (CSS, frozenset(), frozenset()),
    "diff": (DIFF, frozenset(), frozenset()),
}
# what a block or a file ending may call them
NAMES = {
    "python": "python py python3 pyi ipython ipython3", "javascript": "javascript js jsx mjs cjs typescript ts tsx",
    "c": "c h cpp c++ cc hpp java cs csharp c# go golang rust rs kotlin kt swift scala", "sql": "sql psql mysql sqlite",
    "shell": "shell sh bash zsh console", "r": "r", "json": "json jsonc json5 jsonl",
    "config": "yaml yml toml ini cfg conf", "markup": "html htm xml svg vue", "css": "css scss less",
    "diff": "diff patch"}
ALIASES = {alias: name for name, aliases in NAMES.items() for alias in aliases.split()}


def language_of(path: str) -> str:
    """The language of a file, by its ending; empty when not known."""
    ending = PurePosixPath(path).suffix.lower().removeprefix(".")
    return ALIASES.get(ending, "")


def _span(kind: str, text: str) -> str:
    return f'<span class="{kind}">{escape(text)}</span>'


def coloured(source: str, language: str) -> str:
    """Escaped, with a span around each part that has a colour."""
    name = ALIASES.get(language.lower())
    if not name or len(source) > MAX_COLOURED:
        return str(escape(source))
    pattern, words, naming = LANGUAGES[name]
    parts, end, named = [], 0, False
    for found in pattern.finditer(source):
        kind, text, start = found.lastgroup, found[0], found.start()
        if kind == "w":
            word = text.lower() if name == "sql" else text
            kind = "k" if word in words else "f" if named else ""
            named = word in naming
        elif kind == "name":
            kind, text, start = "f", found["name"], found.start("name")
        elif kind == "s" and name == "json" and source[found.end():found.end() + 100].lstrip().startswith(":"):
            kind = "f"
        if kind and kind != "skip":
            parts += [str(escape(source[end:start])), _span(kind, text)]
            end = start + len(text)
    return "".join(parts) + str(escape(source[end:]))


class Budget:
    """Colours the blocks of one page until it has coloured enough."""

    def __init__(self):
        self.used = 0

    def coloured(self, source: str, language: str) -> str:
        if ALIASES.get(language.lower()):
            self.used += len(source)
        return coloured(source, language if self.used <= MAX_COLOURED else "")
