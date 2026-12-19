"""Optional QA, using operator-provided Playwright + Chromium on Linux."""
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
SHOTS = ROOT / "docs/screenshots"


def check(browser, url):
    external, errors = [], []
    context = browser.new_context(viewport={"width": 1440, "height": 945})
    context.set_default_timeout(5500)
    page = context.new_page()
    page.on("pageerror", lambda error: (print(error), errors.append(str(error))))

    def restrict(route):
        if not route.request.url.startswith(url + "/"):
            external.append(route.request.url)
            route.abort()
        else:
            route.continue_()

    context.route("**/*", restrict)
    page.goto(url)
    def wait_for_playback(condition):
        for _ in range(55):
            if page.evaluate(condition):
                return
            page.wait_for_timeout(100)
        raise AssertionError(condition)

    element = page.locator
    expect(element(".call").first).to_be_visible()
    expect(element("#state")).to_have_text("Receiving")
    page.wait_for_timeout(2200)
    page.screenshot(path=SHOTS / "desktop.png")
    element("#listen").click()
    expect(element("#playback")).to_have_text("Live")
    wait_for_playback("context.currentTime > .35 && context.state === 'running'")
    element(".play").first.click()
    wait_for_playback("!context && !audio.paused && audio.currentTime > 0")
    element("audio").evaluate("a => a.currentTime = 3")
    wait_for_playback("audio.currentTime >= 3")
    element("#replay").click()
    wait_for_playback("audio.currentTime < 2 && !audio.paused")
    element("#return").click()
    wait_for_playback("audio.paused && context && context.state === 'running'")
    element("#listen").click()
    expect(element("#playback")).to_have_text("Paused")
    print("PASS live clock, WAV playback, seek, replay, return to live")
    element(".actions button:first-child").first.click()
    expect(element(".actions button:first-child").first).to_have_attribute("aria-pressed", "true")
    element("#stars").click()
    expect(element(".call")).to_have_count(1)
    element(".actions button:last-child").first.click()
    with page.expect_download() as awaiting:
        element("#download").click()
    data = awaiting.value.path().read_bytes()
    assert data[:4] == b"RIFF" and len(data) > 44
    page.keyboard.press("Escape")
    element("#stars").click()
    element("#filter").click()
    element('[name=talkgroup]').fill("3401")
    element("#query .primary").click()
    expect(element(".call").first).to_contain_text("North Dispatch")
    assert all("3401" in row for row in element(".call").all_text_contents())
    element("#applied button").click()
    element('[data-page=history]').click()
    element("#groups button").first.click()
    expect(element("#monitor")).to_be_visible()
    expect(element("#applied")).to_be_visible()
    element("#applied button").click()
    element('[data-page=admin]').click()
    expect(element("#stats")).to_contain_text("Archived calls")
    element('[data-page=monitor]').click()
    print("PASS bookmark, authenticated download, filters, history and administration")
    for width in (320, 390, 768, 1024, 1440, 390):
        page.set_viewport_size({"width":width, "height":844})
        page.wait_for_timeout(120)
        assert element("#content").evaluate("e => e.scrollWidth <= e.clientWidth"), width
        assert element("#scroll").evaluate("e => e.scrollWidth <= e.clientWidth"), width
    assert element("footer").bounding_box()["y"] >= element("#calls").bounding_box()["y"] + element("#calls").bounding_box()["height"]
    element("#content").evaluate("e=>e.scrollTop=0")
    expect(element("#state")).to_have_text("Receiving", timeout=9000)
    page.screenshot(path=SHOTS / "mobile.png")
    element(".play").nth(2).click()
    expect(element("audio")).to_be_visible()
    wait_for_playback("!audio.paused && audio.currentTime > 0")
    element("#content").evaluate("e=>e.scrollTop=618")
    page.screenshot(path=SHOTS / "replay.png")
    assert element("#content").bounding_box()["height"] <= element("#player").bounding_box()["y"]
    element("#return").click()
    expect(element("#stop")).to_be_visible()
    element("#stop").click()
    element("#logout").click()
    expect(element("#signin")).to_be_visible()
    expect(element("#console")).to_be_hidden()
    assert not errors and not external, (errors, external)
    print("PASS mobile layout, playback dock, sign-out, same-origin requests, no page errors")
    context.close()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
        with socket.socket() as port:
            port.bind(("127.0.0.1", 0))
            number = port.getsockname()[1]
        browser = playwright.chromium.launch(executable_path="/usr/bin/chromium",
                                              args=["--disable-background-networking"])
        child = subprocess.Popen([str(ROOT / ".venv/bin/python"), "-m", "radio", "demo",
                                  "--port", str(number)], cwd=tmp,
                                 env=dict(os.environ, PYTHONPATH=str(ROOT)))
        try:
            for _ in range(60):
                try:
                    with socket.create_connection(("127.0.0.1", number), timeout=.2):
                        break
                except OSError:
                    time.sleep(.1)
            check(browser, f"http://127.0.0.1:{number}")
        finally:
            child.terminate()
            child.wait(timeout=15)
            browser.close()
