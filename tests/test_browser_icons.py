from app.artifacts import NewArtifact
from tests.browser import files, page_at, site, store  # noqa: F401

NAMED = """() => [...document.querySelectorAll('[data-icon]')].filter(e => e.checkVisibility()).map(e => {
  const before = getComputedStyle(e, '::before'), box = e.getBoundingClientRect();
  return [e.ariaLabel, e.title === e.ariaLabel, e.innerText.trim(), before.maskImage.startsWith('url('), box.width >= 30 && box.height >= 28];
})"""


def test_buttons_are_icons_with_a_name(page_at, store):
    card = store.create_card("t", "user")
    turn = store.add_turn(card, "agent", "```\nx = 1\n```")
    store.add_artifact(turn, NewArtifact("csv", "表", "a,b\n1,2"))
    store.add_schedule("remind", "提醒我", cron="0 9 * * *")
    store.add_request(card, "跑一次", "", "sample", "uptime", scope="once")
    page = page_at(1700, f"/cards/{card}")
    page.locator("[data-artifact]").click()
    page.locator("#panel-body table").wait_for()
    found = page.evaluate(NAMED)
    assert {"新對話", "關閉對話", "更多", "送出", "複製", "下載", "開新分頁", "關閉", "同意", "不要"} <= {f[0] for f in found}
    assert all(f[0] and f[1] and not f[2] and f[3] and f[4] for f in found), found


def test_copy_says_it_is_done(page_at, store):
    card = store.create_card("t", "user")
    store.add_turn(card, "agent", "```\nx = 1\n```")
    page = page_at(1393, f"/cards/{card}")
    page.get_by_role("button", name="複製", exact=True).click()
    page.get_by_role("button", name="已複製").wait_for()
    page.get_by_role("button", name="複製", exact=True).wait_for()
