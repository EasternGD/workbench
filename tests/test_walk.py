"""The steps the user will be asked to do, done in a real browser on the sample data."""

import pytest

from runner.walk import walk
from tests.browser import files, page_at, site, store  # noqa: F401

STEPS = [{"act": [{"open": "/new"}, {"fill": [".send textarea", "你好"]}], "expect": [{"visible": ".send button[aria-label=送出]"}]},
         {"act": [{"click": ".send button[aria-label=送出]"}], "expect": [{"text": ["article", "你好"]}, {"hidden": "#nothing"}]}]


def test_each_step_is_done_and_pictured(page_at, site):
    page = page_at(1200)
    done = walk(page, STEPS, site, "pw")
    assert done["ok"] and len(done["shots"]) == 2


@pytest.mark.parametrize("bad", [{"act": [{"click": "text=沒有這個"}], "expect": [{"visible": "body"}]},
                                 {"act": [{"open": "http://evil.test/"}], "expect": [{"visible": "body"}]},
                                 {"act": [{"fly": "x"}], "expect": [{"visible": "body"}]},
                                 {"act": [{"open": "/"}], "expect": [{"text": ["body", "沒有這句"]}]}])
def test_says_which_step_cannot_be_done(page_at, site, bad, monkeypatch):
    monkeypatch.setattr("runner.walk.TIMEOUT", 600)
    done = walk(page_at(1200), [STEPS[0], bad], site, "pw")
    assert (done["ok"], done["step"], len(done["shots"])) == (False, 2, 2) and done["error"]
