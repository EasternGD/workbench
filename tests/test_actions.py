import pytest

from app.actions import parse_actions
from tests.fakes import actions


def test_reads_the_block_and_removes_it():
    text, found = parse_actions(actions("好了", suggest_close="MR 已合併", open=["查 log"], memory=["m"], news=False))
    assert text == "好了"
    assert (found.suggest_close, found.open, found.memory, found.news) == ("MR 已合併", ["查 log"], ["m"], False)


@pytest.mark.parametrize("reply", [
    "沒有區塊", "壞掉\n```actions\n{oops\n```", "清單\n```actions\n[1]\n```",
    '中段\n```actions\n{"open":["x"]}\n```\n後面還有字',
])
def test_bad_actions_ignored(reply):
    text, found = parse_actions(reply)
    assert text == reply
    assert (found.suggest_close, found.open, found.memory, found.news) == (None, [], [], None)


def test_wrong_types_ignored():
    _, found = parse_actions(actions("x", suggest_close=1, open="abc", memory=[1, "ok"], news="no"))
    assert (found.suggest_close, found.open, found.memory, found.news) == (None, [], ["ok"], None)
