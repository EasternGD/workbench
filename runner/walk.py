"""Does what the user will be asked to do in the trial version, in a real browser, and takes a picture of each step.

    walk.py                      steps as JSON on stdin; prints {"ok", "step", "error", "shots"} as JSON
    walk.py <steps.json> <dir>   the same, with the pictures as files in <dir>

Runs in the container for changes, in the folder of the changed version, with the same sample data as the trial.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8000"
PIXEL = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
TIMEOUT = 8000


def act(page, what: dict, base: str) -> None:
    [(how, value)] = what.items()
    if how == "open":
        if not value.startswith("/"):
            raise ValueError("open 只能是 / 開頭的路徑")
        page.goto(base + value)
    elif how == "size":
        page.set_viewport_size({"width": value[0], "height": value[1]})
    elif how == "wait":
        page.wait_for_timeout(min(int(value), 10_000))
    elif how == "attach":
        page.locator(value).first.set_input_files({"name": "sample.png", "mimeType": "image/png", "buffer": PIXEL})
    elif how == "click":
        page.locator(value).first.click()
    elif how in ("fill", "press", "choose"):
        where = page.locator(value[0]).first
        {"fill": where.fill, "press": where.press, "choose": where.select_option}[how](value[1])
    else:
        raise ValueError(f"沒有這種動作：{how}")


def expect(page, what: dict) -> None:
    [(how, value)] = what.items()
    if how == "visible":
        page.locator(value).first.wait_for(state="visible")
    elif how == "hidden":
        page.locator(value).first.wait_for(state="hidden")
    elif how == "text":
        page.locator(value[0]).filter(has_text=value[1]).first.wait_for(state="visible")
    else:
        raise ValueError(f"沒有這種檢查：{how}")


def walk(page, steps: list[dict], base: str = BASE, password: str = "trial") -> dict:
    page.set_default_timeout(TIMEOUT)
    page.goto(base + "/login")
    page.fill("input[name=password]", password)
    page.click("button")
    page.wait_for_url(base + "/")
    shots = []
    for number, step in enumerate(steps, 1):
        doing = None
        try:
            for doing in step["act"]:
                act(page, doing, base)
            for doing in step["expect"]:
                expect(page, doing)
            problem = ""
        except Exception as exc:
            problem = f"{json.dumps(doing, ensure_ascii=False)}：{str(exc).strip()[:600]}"
        page.wait_for_timeout(300)  # what fades in
        shots.append(base64.b64encode(page.screenshot()).decode())
        if problem:
            return {"ok": False, "step": number, "error": problem, "shots": shots}
    return {"ok": True, "step": len(steps), "error": "", "shots": shots}


def main() -> None:
    from playwright.sync_api import sync_playwright
    steps = json.loads(Path(sys.argv[1]).read_text() if len(sys.argv) > 1 else sys.stdin.read())
    with tempfile.TemporaryDirectory() as data, open(Path(data) / "log", "w+") as log:
        site = subprocess.Popen([sys.executable, "-m", "app.sample"], stdout=log, stderr=log,
                                env={**{k: v for k, v in os.environ.items() if k != "SOCKET"}, "DATA_DIR": data})
        try:
            for _ in range(100):
                try:
                    urllib.request.urlopen(BASE + "/login", timeout=2).close()
                    break
                except OSError:
                    time.sleep(.3)
            else:
                log.seek(0)
                print(json.dumps({"ok": False, "step": 0, "error": "試用版沒有啟動：" + log.read()[-1500:], "shots": []}))
                return
            with sync_playwright() as p:
                browser = p.chromium.launch()
                page = browser.new_page(viewport={"width": 1200, "height": 800},
                                        color_scheme="dark" if os.environ.get("THEME") == "dark" else "light")
                result = walk(page, steps)
                browser.close()
        finally:
            site.kill()
            site.wait()
    if len(sys.argv) > 2:
        folder = Path(sys.argv[2])
        folder.mkdir(parents=True, exist_ok=True)
        for number, shot in enumerate(result.pop("shots"), 1):
            (folder / f"{number}.png").write_bytes(base64.b64decode(shot))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
