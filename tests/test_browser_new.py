import pytest

from tests.browser import files, page_at, site, store  # noqa: F401


@pytest.mark.parametrize("width", [390, 1393])
def test_a_new_conversation_opens_its_own_card(page_at, store, width):
    old = store.create_card("舊的", "user")
    page = page_at(width, f"/cards/{old}")
    page.get_by_role("link", name="新對話").locator("visible=true").first.click()
    page.wait_for_url("**/new")
    page.locator("textarea").fill("每個工作日早上八點提醒我看待辦清單")
    page.get_by_role("button", name="送出").click()
    page.wait_for_url(lambda url: "/cards/" in url)
    card = int(page.url.rsplit("/", 1)[1])
    assert card != old and store.get_card(card).title == "每個工作日早上八點提醒我看待辦清單"
    assert store.pending(card) == ["每個工作日早上八點提醒我看待辦清單"]
    page.locator("#log").get_by_text("每個工作日").wait_for()


def test_what_is_half_filled_in_to_connect_a_source_outlives_the_news(page_at, store):
    page = page_at(1393, "/settings")
    page.locator('[data-tab="sources"]').click()
    url = page.locator('#sources input[name="url"]')
    url.fill("http://airflow.example")
    page.locator('#sources input[name="user"]').focus()
    page.locator("#sources h2").first.click()  # nothing is being typed in: the list is drawn anew
    store.save_source("airflow", problem="範例問題")
    page.get_by_text("範例問題").wait_for()
    assert url.input_value() == "http://airflow.example"


def test_no_form_to_fill_in_only_a_list_in_words(page_at, store):
    store.add_schedule("remind", "看待辦清單", cron="0 8 * * 1-5")
    page = page_at(1393, "/settings")
    side = page.locator("#settings")
    side.get_by_text("每週一到週五 08:00").wait_for()
    assert "cron" not in page.content() and side.locator("#runs :is(input:not([type=hidden]), select)").count() == 0
    store.add_schedule("track", "剛登記的", cron="0 9 * * *")
    side.get_by_text("剛登記的").wait_for()  # without a reload
