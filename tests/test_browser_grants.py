"""Saying yes on the card, in a real browser."""
from tests.browser import files, page_at, site, store  # noqa: F401


def test_yes_on_the_card_and_the_rules_in_the_settings(store, page_at):
    store.set_rules({"allow": ["Bash(tools/host.py ro *)"], "ask": ["Bash(tools/host.py rw *)"]})
    card = store.create_card("備份停住了", "user")
    store.add_turn(card, "agent", "要重新開始備份。")
    store.set_status(card, "waiting", actor="agent")
    page = page_at(1393, f"/cards/{card}")
    assert page.locator(".request").count() == 0
    store.add_request(card, "在 sample 跑這個指令", "停在一半", "sample", "tools/host.py rw backup start", scope="once")
    request = page.locator(".request")
    request.wait_for()  # shows up by itself
    assert "tools/host.py rw backup start" in request.inner_text() and "停在一半" in request.inner_text() and "只算這一次" in request.inner_text()
    request.get_by_role("button", name="同意").click()
    page.locator("#head .badge", has_text="處理中").wait_for()
    assert page.locator(".request").count() == 0 and len(store.agreed_runs(card)) == 1
    page.locator("#me summary").click()
    page.locator("#me").get_by_role("link", name="設定").click()
    page.get_by_role("tab", name="權限").click()
    page.get_by_text("Bash(tools/host.py ro *)").wait_for()
    assert "直接跑" in page.locator("#grants").inner_text() and "每次問" in page.locator("#grants").inner_text()


def test_the_question_fits_a_phone(store, page_at):
    card = store.create_card("t", "user")
    store.add_request(card, "很長的說明" * 12, "原因" * 20, "x", "~/bin/host.py ro " + "a" * 80, scope="once")
    page = page_at(390, f"/cards/{card}")
    page.locator(".request").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    for name in ("同意", "不要"):
        box = page.get_by_role("button", name=name, exact=True).bounding_box()
        assert box["x"] + box["width"] <= 390 and box["width"] >= 32
