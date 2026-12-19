"""Headless loopback QA using Chromium, Playwright and the locked app packages.

Run from the repo root with python3 tools/check_browse.py. Set RELAY_QA_VENV
to select a different Python 3.12 environment containing the app packages.
"""
import os
import socket
import sys
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
VENV = Path(os.getenv("RELAY_QA_VENV", ROOT / ".venv"))
sys.path[:0] = [str(ROOT), str(VENV / "lib/python3.12/site-packages")]

import uvicorn

from radio.config import Config
from radio.model import Channel, Clip
from radio.web import create_app

HOUR = int(datetime.fromisoformat("2026-11-01T06:00:00Z").timestamp())
BASE = Channel(system="Test", name="Dispatch", kind="trunked", talkgroup="121", hz=851212500)
PCM = b"\x11\x00" * 160


@contextmanager
def server():
    with (TemporaryDirectory() as tmp, socket.socket() as sock, patch("radio.recorder.seed"),
          patch("radio.recorder.Demo.run", lambda _, sink, stop: stop.wait()),
          patch("radio.archive.time", return_value=HOUR + 7200)):
        sock.bind(("127.0.0.1", 0))
        origin = "http://127.0.0.1:" + str(sock.getsockname()[1])
        app = create_app(Config(Path(tmp), origin, trial=True, reserve=0))
        config = uvicorn.Config(app, access_log=False, log_level="error", ws="none", loop="asyncio")
        service = uvicorn.Server(config)
        thread = Thread(target=service.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if service.started:
                    break
                time.sleep(0.05)
            assert service.started, "Temporary server did not start"
            yield app.state, origin
        finally:
            service.should_exit = True
            thread.join(10)
            assert not thread.is_alive()


def apply_system(page, name):
    page.locator("#filter").click()
    page.locator("[name=system]").fill(name)
    page.locator("#query .primary").click()


def displayed(page):
    return page.locator(".call").evaluate_all("els => els.map(el => el.dataset.id)")


def check_pages(page, state, width):
    page.set_viewport_size({"width": width, "height": 850})
    for arrivals in (0, 1, 49, 50, 51, 117):
        channel = replace(BASE, system=f"Window {width} {arrivals}")
        original = []
        # Several equal timestamps on both sides of the page boundary.
        for i in range(100):
            stamp = HOUR + i // 17 + 0.1234567
            pcm = PCM * 1500 if i == 99 else PCM
            original.append((stamp, state.archive.save(Clip(stamp, channel, (), pcm))))
        apply_system(page, channel.system)
        expect(page.locator(".call")).to_have_count(50)
        ids = [id for _, id in sorted(original, reverse=True)]
        assert displayed(page) == ids[:50]
        selected = original[-1][1]
        page.locator(f'[data-id="{selected}"] .play').click()
        page.wait_for_function("!document.querySelector('audio').paused")
        earlier = page.locator("#more")
        earlier.scroll_into_view_if_needed()
        scroll = page.locator("#content" if width < 1001 else "#scroll")
        before = scroll.evaluate("el => el.scrollTop")
        assert before > 0
        for i in range(arrivals):
            state.recorder._save(Clip(HOUR + 100 + i, channel, (), PCM))
        if not arrivals:
            state.recorder._save(Clip(HOUR + 102, BASE, (), PCM))
            expect(page.locator("#newCalls")).to_be_hidden()
        else:
            expect(page.locator("#newCalls")).to_have_text(
                f"Show {arrivals} new call" + ("s" if arrivals != 1 else ""))
        assert displayed(page) == ids[:50]
        # Arrival notice may occupy space above a mobile list. The bottom
        # visible call must stay in view and loading older rows must not jump.
        expect(earlier).to_be_in_viewport()
        position = scroll.evaluate("el => el.scrollTop")
        earlier.click()
        expect(page.locator(".call")).to_have_count(100)
        assert displayed(page) == ids
        assert abs(scroll.evaluate("el => el.scrollTop") - position) < 2
        expect(earlier).to_be_hidden()
        expect(page.locator(".call.selected")).to_have_attribute("data-id", selected)
        assert not page.locator("audio").evaluate("el => el.paused")
        expect(page.locator("#applied")).to_contain_text(channel.system)
        page.locator("#close").click()
        if arrivals:
            page.locator("#newCalls").click()
            expect(page.locator(".call")).to_have_count(50)
            assert displayed(page)[0] not in ids
        print(f"PASS {width}px: all 100 IDs exactly once, {arrivals} arrivals, playing, scroll and filters")


def check_history(page, state):
    expected = {}
    for hour, zone in ((HOUR, "CDT"), (HOUR + 3600, "CST")):
        for tg in ("", "121", "222"):
            ch = replace(BASE, system="Repeated", talkgroup=tg, hz=BASE.hz if tg else None)
            ids = {state.archive.save(Clip(hour + 60, ch, (), PCM))}
            if tg:
                other = replace(ch, hz=851662500)
                ids.add(state.archive.save(Clip(hour + 160, other, (), PCM)))
            expected[(zone, tg)] = ids
    for (zone, tg), ids in expected.items():
        page.locator('[data-page="history"]').click()
        group = (page.locator("#groups button").filter(has_text="Repeated").filter(has_text=zone)
                 .filter(has_text="TG " + tg if tg else "Unknown TG"))
        expect(group).to_have_count(1)
        group.click()
        expect(page.locator(".call")).to_have_count(len(ids))
        assert set(displayed(page)) == ids
    print("PASS exact group membership for blank, 121, 222, voice hops and both Chicago 01:00 hours")


def check_stale(page):
    # Hold one response after server processing, then deliver it out of order.
    delayed = []

    def intercept(route):
        payload = route.request.post_data_json
        if payload["filters"].get("system") == "Delayed":
            delayed.append((route, route.fetch()))
        else:
            route.continue_()

    page.route("**/api/browse", intercept)
    apply_system(page, "Delayed")
    for _ in range(100):
        if delayed:
            break
        page.wait_for_timeout(20)
    assert delayed
    apply_system(page, "Repeated")
    expect(page.locator(".call")).to_have_count(10)
    before = displayed(page)
    for route, response in delayed:
        route.fulfill(response=response)
    page.wait_for_timeout(150)
    assert displayed(page) == before
    page.unroute("**/api/browse", intercept)
    print("PASS stale response ignored after filter change")


def main():
    with server() as (state, origin), sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path="/usr/bin/chromium",
                                              args=["--disable-background-networking"])
        try:
            page = browser.new_page(timezone_id="Asia/Tokyo")
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def restrict(route):
                if route.request.url.startswith(origin + "/"):
                    route.continue_()
                else:
                    errors.append("unexpected external request")
                    route.abort()

            page.route("**/*", restrict)
            page.goto(origin)
            expect(page.locator("#filter")).to_be_visible()
            for width in (1440, 390):
                check_pages(page, state, width)
            check_history(page, state)
            check_stale(page)
            assert not errors, errors
            print("PASS no external requests or browser errors")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
