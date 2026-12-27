"""Real ASGI sessions, receiver and writer threads, and a temporary local archive.

ASGI tests use in-process transport. The CLI check listens only on loopback.
"""
import asyncio
import http.client
import io
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import wave
from concurrent.futures import Future
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Event
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch

from httpx import ASGITransport, AsyncClient

from radio.config import Config
from radio.demo import CREEK, EAST, HARBOR, NORTH
from radio.recorder import Recorder
from radio.web import create_app

ORIGIN = "http://127.0.0.1:18765"
WRITES = {"Origin": ORIGIN, "X-Console": "1"}
PCM = b"\x11\x04" * 160
SECOND = b"\x22\x04" * 160


class ScriptedSource:
    """Deliver deterministic events on the actual receiver thread."""

    def __init__(self):
        self.starts = 0
        self.commands = Queue()

    def run(self, sink, stop):
        self.starts += 1
        while not stop.is_set():
            try:
                method, args, result = self.commands.get(timeout=0.02)
            except Empty:
                continue
            try:
                result.set_result(getattr(sink, method)(*args))
            except Exception as error:
                result.set_exception(error)

    def send(self, method, *args):
        done = Future()
        self.commands.put((method, args, done))
        done.result(timeout=3)


class IntegrationTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))

    async def start(self, budget=8 << 20):
        # Replace only the synthetic input and recorder clocks. Keep session
        # clocks, server lifecycle, XML, segmentation and persistence real.
        source = ScriptedSource()
        self.send = source.send
        self.source = source
        self.enterContext(patch("radio.recorder.Demo", return_value=source))
        self.enterContext(patch("radio.recorder.seed"))  # no historical fixtures
        self.clock = self.enterContext(patch("radio.recorder.time"))
        self.clock.monotonic.return_value = 10.0
        self.clock.time.return_value = datetime.fromisoformat("2025-11-02T06:30:00Z").timestamp()
        self.enterContext(patch("radio.archive.time", self.clock.time))
        self.app = create_app(Config(self.root, ORIGIN, trial=True, budget=budget, reserve=0))
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.recorder = self.app.state.recorder
        self.send("connection", True)

    def advance(self, seconds):
        self.clock.monotonic.return_value += seconds
        self.clock.time.return_value += seconds

    def client(self):
        return AsyncClient(transport=ASGITransport(app=self.app), base_url=ORIGIN, trust_env=False)

    async def login(self, client):
        response = await client.post("/api/login", json={}, headers=WRITES)
        self.assertEqual(response.status_code, 200)
        return {**WRITES, "X-CSRF-Token": response.json()["csrf"]}

    async def wait_for(self, **counters):
        # Observe completion without requiring any browser to poll the service.
        async with asyncio.timeout(5):
            while True:
                state = self.recorder.snapshot()
                if all(state[key] == value for key, value in counters.items()):
                    return
                await asyncio.sleep(0.005)

    async def test_two_independent_listeners_then_zero_then_replay(self):
        await self.start()
        async with self.client() as phone, self.client() as laptop:
            self.assertEqual((await phone.get("/api/live")).status_code, 401)
            await self.login(phone)
            await self.login(laptop)
            self.assertNotEqual(phone.cookies["radio-demo"], laptop.cookies["radio-demo"])
            self.send("status", NORTH.xml())
            self.send("audio", PCM)
            first, second = await asyncio.gather(phone.get("/api/live"), laptop.get("/api/live"))
            self.assertEqual(first.content, PCM)
            self.assertEqual(second.content, PCM)
            self.assertEqual(first.headers["X-Cursor"], second.headers["X-Cursor"])
            cursor = first.headers["X-Cursor"]
            self.send("audio", SECOND)
            self.assertEqual((await phone.get("/api/live", params={"after": cursor})).content,
                             SECOND)
            self.assertEqual((await laptop.get("/api/live", params={"after": 0})).content,
                             PCM + SECOND)
        self.assertTrue(phone.is_closed and laptop.is_closed)
        self.advance(1)
        self.send("status", EAST.xml())
        self.send("audio", SECOND)
        self.send("status", CREEK.xml())
        await self.wait_for(saved=2)
        self.assertEqual(self.app.state.archive.stats(1)["count"], 2)
        async with self.client() as returning:
            await self.login(returning)
            rows = (await returning.get("/api/calls", params={
                "system": "MOSWIN", "source": "demo", "talkgroup": EAST.tg,
                "name": EAST.name, "unit": EAST.unit, "hz": 851212500,
            })).json()
            self.assertEqual([row["name"] for row in rows], [EAST.name])
            route = "/api/audio/" + rows[0]["id"]
            wav = await returning.get(route)
            with wave.open(io.BytesIO(wav.content), "rb") as reader:
                self.assertEqual(reader.getparams()[:4], (1, 2, 8000, 160))
                self.assertEqual(reader.readframes(160), SECOND)
            partial = await returning.get(route, headers={"Range": "bytes=44-53"})
            self.assertEqual(partial.status_code, 206)
            self.assertEqual(partial.content, SECOND[:10])
            self.send("audio", PCM)
            self.assertTrue((await returning.get("/api/live")).content.endswith(PCM))
        self.assertEqual(self.source.starts, 1)
        self.assertTrue(self.recorder.radio.is_alive())

    async def test_stale_status_disconnect_and_recovery(self):
        await self.start()
        async with self.client() as client:
            await self.login(client)
            self.send("status", NORTH.xml())
            self.send("audio", PCM)
            self.assertEqual((await client.get("/api/status")).json()["state"], "receiving")
            self.advance(.02)
            self.send("status", NORTH.xml())
            self.advance(2)
            self.send("status", b"not XML")
            self.send("audio", SECOND, True)
            stale = (await client.get("/api/status")).json()
            self.assertEqual((stale["state"], stale["invalid"], stale["gaps"]), ("stale", 1, 1))
            self.assertEqual(stale["channel"]["unit"], "")
            self.advance(4)
            self.assertFalse((await client.get("/api/status")).json()["online"])
            self.send("connection", False)
            self.assertEqual((await client.get("/api/live")).content, b"")
            self.assertEqual((await client.get("/api/status")).json()["state"], "offline")
            await self.wait_for(saved=2)
            unknown = (await client.get("/api/calls?kind=unknown")).json()
            self.assertEqual(len(unknown), 1)
            self.assertEqual(set(unknown[0]["flags"]), {"stale_status", "packet_gap"})
            self.assertFalse(unknown[0]["unit"] or unknown[0]["talkgroup"])
            self.send("connection", True)
            self.send("status", HARBOR.xml())
            self.send("audio", PCM)
            state = (await client.get("/api/status")).json()
            self.assertTrue(state["online"])
            self.assertEqual((state["reconnects"], state["channel"]["name"]), (1, HARBOR.name))
            self.assertEqual(state["channel"]["unit"], "")
            self.assertEqual((await client.get("/api/live")).content, PCM)
            self.advance(.02)
            self.send("status", HARBOR.xml())
            self.send("connection", False)
            await self.wait_for(saved=3)
            self.assertEqual((await client.get("/api/calls")).json()[0]["name"], HARBOR.name)

    async def test_unconfirmed_last_block_search_and_playback(self):
        await self.start()
        async with self.client() as client:
            await self.login(client)
            self.send("status", NORTH.xml())
            self.send("audio", PCM)
            self.advance(.02)
            self.send("connection", False)
            await self.wait_for(saved=1)
            for field, value in (("unit", NORTH.unit), ("talkgroup", NORTH.tg)):
                matches = (await client.get("/api/calls", params={field: value})).json()
                self.assertEqual(matches, [])
            row, = (await client.get("/api/calls?kind=unknown")).json()
            self.assertEqual(set(row["flags"]), {"uncertain_channel", "unconfirmed_tail"})
            self.assertEqual((row["talkgroup"], row["unit"], row["name"]), ("", "", ""))
            audio = await client.get("/api/audio/" + row["id"])
            with wave.open(io.BytesIO(audio.content), "rb") as wav:
                self.assertEqual(wav.readframes(wav.getnframes()), PCM)

    async def test_bounded_queue_and_slow_listener_while_writer_stalls(self):
        await self.start()
        entered, release = Event(), Event()
        archive = self.app.state.archive
        save = archive.save

        def stalled(clip):
            entered.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test writer was not resumed")
            return save(clip)

        async with self.client() as client:
            await self.login(client)
            with patch.object(archive, "save", stalled):
                try:
                    self.send("status", NORTH.xml())
                    self.send("audio", PCM * 200)
                    self.send("status", EAST.xml())
                    self.assertTrue(entered.wait(timeout=2))
                    capacity = self.recorder.pending.maxsize
                    self.assertTrue(0 < capacity <= 12)
                    for index in range(capacity + 1):
                        self.send("audio", SECOND)
                        self.send("status", (EAST if index % 2 else NORTH).xml())
                    self.assertEqual(self.recorder.pending.qsize(), capacity)
                    state = (await client.get("/api/status")).json()
                    self.assertEqual((state["recording"], state["dropped"]), ("overloaded", 1))
                    self.assertEqual(len(self.recorder.live.data), 48000)
                    late = await client.get("/api/live?after=0")
                    self.assertEqual(len(late.content), 4800)
                    self.assertTrue(late.content.endswith(SECOND))
                    self.assertEqual((await client.get("/api/live?after=3")).status_code, 400)
                finally:
                    release.set()
                await self.wait_for(saved=capacity + 1, dropped=1)
            self.assertEqual(archive.stats(1)["count"], capacity + 1)

    async def test_archive_swap_keeps_live_and_recovers_without_restart(self):
        await self.start()
        async with self.client() as client:
            headers = await self.login(client)
            self.send("status", NORTH.xml())
            self.send("audio", PCM)
            self.send("status", EAST.xml())
            await self.wait_for(saved=1)
            first = (await client.get("/api/calls")).json()[0]["id"]
            path = self.app.state.archive.path(first)
            original = path.read_bytes()
            folder = path.parent
            moved = folder.with_name("temporarily-moved")
            folder.rename(moved)
            try:
                folder.mkdir(mode=0o700)
                path.write_bytes(original[:-2] + b"ab")
                path.chmod(0o600)
                self.assertEqual((await client.get("/api/admin")).status_code, 503)
                self.assertEqual((await client.get("/api/audio/" + first)).status_code, 404)
                mark = await client.post("/api/bookmark/" + first, headers=headers, json={"value": True})
                self.assertEqual(mark.status_code, 503)
                self.send("audio", SECOND)
                self.assertTrue((await client.get("/api/live")).content.endswith(SECOND))
                self.send("status", NORTH.xml())
                await self.wait_for(dropped=1, write_errors=1)
                self.assertEqual(list(folder.iterdir()), [path])
            finally:
                path.unlink()
                folder.rmdir()
                moved.rename(folder)
            self.send("audio", PCM)
            self.send("status", EAST.xml())
            await self.wait_for(saved=2, dropped=1)
            self.assertEqual(self.source.starts, 1)
            self.assertEqual((await client.get("/api/audio/" + first)).content, original)
            self.assertEqual((await client.get("/api/admin")).json()["storage"]["count"], 2)

    async def test_looser_folder_permissions_warn_without_losing_calls(self):
        await self.start()
        async with self.client() as client:
            headers = await self.login(client)
            archive = self.app.state.archive
            folder = archive._dir
            self.assertFalse((await client.get("/api/status")).json()["exposed"])
            folder.chmod(0o750)
            try:
                self.send("status", NORTH.xml())
                self.send("audio", PCM)
                self.send("status", EAST.xml())
                await self.wait_for(saved=1, dropped=0, write_errors=0)
                self.assertTrue((await client.get("/api/status")).json()["exposed"])
                self.assertTrue((await client.get("/api/admin")).json()["exposed"])
                key = (await client.get("/api/calls")).json()[0]["id"]
                self.assertEqual((await client.get("/api/audio/" + key)).status_code, 200)
                mark = await client.post("/api/bookmark/" + key, headers=headers, json={"value": True})
                self.assertEqual(mark.status_code, 200)
            finally:
                folder.chmod(0o700)
            self.assertFalse((await client.get("/api/status")).json()["exposed"])

    async def test_quota_rejection_keeps_live_and_allows_next_fitting_call(self):
        await self.start(budget=1 << 20)
        async with self.client() as client:
            await self.login(client)
            self.send("status", NORTH.xml())
            self.send("audio", PCM * 3500)
            self.send("status", EAST.xml())
            await self.wait_for(dropped=1)
            state = (await client.get("/api/admin")).json()
            self.assertEqual(state["recording"], "limited")
            self.assertTrue(state["storage"]["limited"])
            self.assertEqual(state["storage"]["count"], 0)
            self.send("audio", SECOND)
            self.assertTrue((await client.get("/api/live")).content.endswith(SECOND))
            self.send("status", NORTH.xml())
            await self.wait_for(saved=1)
            state = (await client.get("/api/admin")).json()
            self.assertFalse(state["storage"]["limited"])
            self.assertEqual(state["dropped"], 1)
            self.assertEqual((await client.get("/api/calls")).json()[0]["name"], EAST.name)

    async def test_history_links_and_search_across_chicago_clock_change(self):
        await self.start()
        for station in (NORTH, EAST):
            self.send("status", station.xml())
            self.send("audio", PCM)
            self.send("connection", False)
            self.advance(3600)
            self.send("connection", True)
        await self.wait_for(saved=2)
        async with self.client() as client:
            headers = await self.login(client)
            for invalid in ("2025-03-09T02:30", "2025-11-02T01:30", "bad"):
                result = await client.get("/api/calls", params={"start": invalid})
                self.assertEqual(result.status_code, 422)
            both = await client.get("/api/calls", params={
                "start": "2025-11-02T00:00", "end": "2025-11-02T02:00",
            })
            later, earlier = both.json()
            self.assertEqual(later["start"] - earlier["start"], 3600)
            history = (await client.get("/api/history")).json()
            self.assertEqual(len(history), 2)
            for group, row in zip(history, (later, earlier), strict=True):
                params = {"start": group["start"], "end": group["start"] + 3600}
                result = await client.get("/api/calls", params=params)
                self.assertEqual(result.json(), [row])
            bookmark = await client.post("/api/bookmark/" + earlier["id"], headers=headers,
                                         json={"value": True})
            self.assertEqual(bookmark.status_code, 200)
            items = (await client.get("/api/calls?bookmarked=true")).json()
            self.assertEqual([item["id"] for item in items], [earlier["id"]])

    async def test_real_demo_shutdown_flushes_and_restart_does_not_reseed(self):
        config = Config(self.root, ORIGIN, trial=True, reserve=0)
        # Stop exactly at a corroborating poll so no following unconfirmed
        # interval can race the assertion about the saved station's identity.
        confirmed = Event()
        report = Recorder.status

        def stop_at_poll(recorder, xml):
            excluded = report(recorder, xml)
            if not confirmed.is_set() and recorder.segment.capturing:
                confirmed.set()
                recorder.stop.wait(5)
            return excluded

        self.enterContext(patch.object(Recorder, "status", stop_at_poll))
        self.app = create_app(config)
        async with self.app.router.lifespan_context(self.app):
            # Wait for a genuine demo RTP frame with no browser attached.
            async with asyncio.timeout(5):
                while not confirmed.is_set():
                    await asyncio.sleep(0.005)
            self.assertTrue(self.app.state.recorder.snapshot()["online"])
            async with self.client() as client:
                headers = await self.login(client)
                before = (await client.get("/api/calls")).json()
                self.assertGreaterEqual(len({row["name"] for row in before}), 4)
                chosen = before[-1]["id"]
                update = await client.post("/api/bookmark/" + chosen, headers=headers,
                                           json={"value": True})
                self.assertEqual(update.status_code, 200)
                old_session = client.cookies["radio-demo"]
        self.assertFalse(self.app.state.recorder.radio.is_alive())
        self.assertFalse(self.app.state.recorder.writer.is_alive())
        self.app = create_app(config)
        async with self.app.router.lifespan_context(self.app), self.client() as client:
            denied = await client.get("/api/calls", headers={"Cookie": "radio-demo=" + old_session})
            self.assertEqual(denied.status_code, 401)
            await self.login(client)
            after = (await client.get("/api/calls")).json()
            self.assertEqual(len(after), len(before) + 1)
            self.assertEqual(after[0]["name"], NORTH.name)
            self.assertTrue(after[0]["duration"] > 0)
            bookmarks = (await client.get("/api/calls?bookmarked=true")).json()
            self.assertEqual([row["id"] for row in bookmarks], [chosen])


class DemoProcess(TestCase):
    def test_ctrl_c_closes_without_traceback_or_unpublished_wavs(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1])}
        with subprocess.Popen([sys.executable, "-B", "-m", "radio", "demo", "--port", str(port)],
                              cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                deadline = time.monotonic() + 15
                while True:
                    client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                    try:
                        client.request("GET", "/")
                        self.assertEqual(client.getresponse().status, 200)
                        break
                    except ConnectionRefusedError:
                        if proc.poll() is not None or time.monotonic() >= deadline:
                            self.fail("Loopback demo did not start")
                        time.sleep(.05)
                    finally:
                        client.close()
                proc.send_signal(signal.SIGINT)
                _, errors = proc.communicate(timeout=20)
            finally:
                if proc.poll() is None:
                    proc.kill()
            self.assertNotIn(b"Traceback", errors)
            self.assertEqual(proc.returncode, 130)
        archive = root / ".radio-demo" / "demo" / "archive"
        db = sqlite3.connect((archive / "index.sqlite3").as_uri() + "?mode=ro", uri=True)
        try:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
            rows = db.execute("SELECT id,state FROM calls").fetchall()
            self.assertTrue(rows)
            self.assertTrue(all(state == "ready" for _, state in rows))
            self.assertEqual({key for key, _ in rows}, {p.stem for p in archive.glob("*.wav")})
        finally:
            db.close()
