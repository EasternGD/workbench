"""Pasting a screenshot, in a real browser."""
from app.sample import picture
from tests.browser import files, page_at, site, store  # noqa: F401

PASTE = """async ([selector, withText]) => {
  const canvas = document.createElement('canvas'); canvas.width = 900; canvas.height = 500;
  canvas.getContext('2d').fillRect(0, 0, 900, 500);
  const blob = await new Promise(done => canvas.toBlob(done));
  const data = new DataTransfer(); data.items.add(new File([blob], 'image.png', { type: 'image/png' }));
  if (withText) data.setData('text/plain', 'a table');
  document.querySelector(selector).dispatchEvent(
    new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true }));
}"""
BOX = ".send textarea"


def test_paste_see_remove_and_send(page_at, store):
    card = store.create_card("t", "user")
    page = page_at(1393, f"/cards/{card}")
    page.evaluate(PASTE, [BOX, True])
    assert page.locator(".send .pictures img").count() == 0  # a copied table is text
    for _ in range(2):
        page.evaluate(PASTE, [BOX, False])
    small = page.locator(".send .pictures img")
    small.nth(1).wait_for()
    assert small.first.evaluate("async i => { await i.decode(); return i.naturalWidth }") == 900
    page.get_by_role("button", name="移除圖片").first.click()
    assert small.count() == 1
    page.get_by_role("button", name="送出").click()  # without a word
    page.locator("#log .pictures img").wait_for()
    assert small.count() == 0 and len(store.images(card)) == 1
    assert page.locator("#log .pictures img").evaluate("async i => { await i.decode(); return i.naturalWidth }") == 900
    page.fill(BOX, "只有文字")
    page.get_by_role("button", name="送出").click()
    page.locator("#log").get_by_text("只有文字").wait_for()
    assert len(store.images(card)) == 1


def test_from_the_first_page_and_on_a_phone(page_at, store):
    page = page_at(390)
    page.evaluate(PASTE, [BOX, False])
    page.locator(".send .pictures img").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.get_by_role("button", name="送出").click()
    page.wait_for_url("**/cards/*")
    page.locator("#log .pictures img").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390


def png(name, shade):
    return {"name": name, "mimeType": "image/png", "buffer": picture(shade)}


def test_attach_from_the_computer(page_at, store):
    card = store.create_card("t", "user")
    page = page_at(1393, f"/cards/{card}")
    page.fill(BOX, "看這兩張")
    with page.expect_file_chooser() as asked:
        page.get_by_role("button", name="附加圖片").click()
    assert asked.value.is_multiple()
    asked.value.set_files([png("a.png", 10), png("b.png", 200)])
    small = page.locator(".send .pictures img")
    small.nth(1).wait_for()
    page.get_by_role("button", name="移除圖片").first.click()
    assert small.count() == 1
    picker = page.locator(".send input[type=file]")
    picker.set_input_files(png("a.png", 10))  # the one just removed can be chosen again
    small.nth(1).wait_for()
    assert page.input_value(BOX) == "看這兩張" and page.url.endswith(f"/cards/{card}")
    page.get_by_role("button", name="送出").click()
    page.locator("#log .pictures img").nth(1).wait_for()
    assert small.count() == 0
    assert [store.image_file(i.id).read_bytes() for i in store.images(card)] == [picture(200), picture(10)]


def test_attach_takes_pictures_only_and_works_on_a_phone(page_at, store):
    page = page_at(390)
    picker = page.locator(".send input[type=file]")
    picker.set_input_files({"name": "a.txt", "mimeType": "text/plain", "buffer": b"x"})
    page.locator("#notice").get_by_text("只收").wait_for()
    assert page.locator(".send .pictures img").count() == 0
    picker.set_input_files(png("a.png", 10))  # without a word
    page.locator(".send .pictures img").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    page.get_by_role("button", name="送出").click()
    page.wait_for_url("**/cards/*")
    page.locator("#log .pictures img").wait_for()


def test_enter_sends_right_after_choosing_a_picture(page_at, store):
    card = store.create_card("t", "user")
    page = page_at(1393, f"/cards/{card}")
    page.fill(BOX, "看這張")
    with page.expect_file_chooser() as asked:
        page.get_by_role("button", name="附加圖片").click()
    asked.value.set_files(png("a.png", 10))
    page.locator(".send .pictures img").wait_for()
    page.keyboard.press("Enter")
    page.locator("#log .pictures img").wait_for()
    assert len(store.images(card)) == 1
