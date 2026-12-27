"""Owner and data isolation through the deployed ASGI boundary, no network or models."""
import json
import secrets
import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from radio.archive import Archive
from radio.auth import setup
from radio.config import Config
from radio.daily import Daily, boundaries
from radio.demo import Demo, NORTH
from radio.jobs import Jobs
from radio.model import Channel, Clip
from radio.recorder import Recorder
from radio.web import create_app
from tests.actions import expected
from tests.test_jobs import exchange, private
from tests.test_security import COOKIE, ORIGIN, PROXY, WRITES

DAY = "2020-01-10"
START, END = boundaries(DAY)
PHRASE = "synthetic private words"
SPAN = {"start": 0.125, "end": 0.75, "text": PHRASE}
RANGE = {"first": DAY, "last": DAY}


class FeatureAccess(unittest.TestCase):
    def start(self, *, ai=True, fail=False):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.password = secrets.token_urlsafe()
        setup(self.root, self.password)
        self.app = create_app(Config(self.root, ORIGIN, ai=ai, reserve=0))
        # Drive the receiver, dispatcher and scheduler ourselves. Keep the actual
        # archive writer, session store, storage checks and result importer.
        self.enterContext(patch.object(Recorder, "_seed"))
        self.enterContext(patch.object(Demo, "run", lambda _, sink, stop: stop.wait()))
        self.enterContext(patch.object(Jobs, "start"))
        self.enterContext(patch.object(Daily, "start"))
        self.inbox, self.results = exchange(self.root)

        def local_jobs(directory, config, archive, daily):
            if fail:
                raise PermissionError(PHRASE)
            return Jobs(directory, config.mode, archive, self.inbox, self.results,
                        daily.remove, daily.changed)

        self.enterContext(patch("radio.features.open_jobs", local_jobs))
        self.client = self.enterContext(TestClient(
            self.app, base_url=ORIGIN, headers=PROXY, follow_redirects=False))
        self.state = self.app.state
        self.assertEqual(self.state.jobs is not None, ai and not fail)
        self.clip = self.state.archive.save(Clip(
            START + 3600, Channel(name="Training", system="Examples", talkgroup="121",
                                  kind="trunked"), (), b"\x03\x02" * 8000))
        self.path = f"transcript/{self.clip}"
        self.download = f"audio/{self.clip}?download=true"
        self.headers = dict(WRITES)

    def login(self):
        response = self.client.post("/api/login", headers=WRITES,
                                    json={"password": self.password})
        self.assertEqual(response.status_code, 200)
        self.headers = {**WRITES, "X-CSRF-Token": response.json()["csrf"]}
        return response.headers["set-cookie"].split(";", 1)[0]

    def seen(self, path, day=DAY):
        """The revision a freshly loaded form or report would submit."""
        if path.startswith("ai/"):
            view = self.api("ai")
        else:
            view = self.api("daily", {"day": day})["summary"]
        return view.get("revision") or "0" * 64

    def api(self, path, body=None, code=200, headers=None):
        route = "/api/" + path
        if (path in ("ai/settings", "ai/schedule", "daily/generate", "daily/remove")
                and code not in (401, 403) and "revision" not in body):
            body = body | {"revision": self.seen(path, body.get("day"))}
        options = dict(headers=self.headers if headers is None else headers)
        result = (self.client.get(route, **options) if body is None
                  else self.client.post(route, json=body, **options))
        self.assertEqual(result.status_code, code, path)
        self.assertIn("no-store", result.headers["cache-control"])
        self.assertEqual(result.headers["referrer-policy"], "no-referrer")
        self.assertIn("frame-ancestors 'none'", result.headers["content-security-policy"])
        self.assertNotIn("access-control-allow-origin", result.headers)
        self.assertNotIn(PHRASE, str(result.request.url))
        if code >= 400:
            for secret in (self.password, str(self.root), PHRASE, "RIFF", "csrf", self.clip):
                self.assertNotIn(secret, result.text)
            self.assertNotIn("set-cookie", result.headers)
        if code == 200 and path == "live":
            return result.content
        if code == 200 and path.startswith("audio/"):
            self.assertEqual(result.content[:4], b"RIFF")
            return result.content
        return result.json()

    def act(self, action, *, seen=None, path=None, code=200):
        path = path or self.path
        if seen is None:
            seen = self.api(path)
        return self.api(path, dict(action=action, **expected(seen)), code)

    def routes(self):
        return [
            ("ai", None), (self.path, None), (self.download, None),
            ("audio/" + self.clip, None),
            ("daily", {"day": DAY}), ("daily/generate", {"day": DAY}),
            ("daily/remove", {"day": DAY}), ("ai/settings", {"mode": "all"}),
            ("ai/schedule", {"enabled": True, "clock": "00:15"}),
            ("ai/backfill", RANGE | {"confirm": True}),
            ("browse", {"filters": {"phrase": PHRASE}}),
            (self.path, {"action": "remove", "state": "usable", "revision": "a"*64}),
            (self.path + "/edit", {"segment": 0, "text": PHRASE, "revision": "a"*64}),
        ]

    def reject_all(self, cookie=None):
        headers = self.headers.copy()
        if cookie:
            headers["Cookie"] = cookie
        for path, body in self.routes():
            with self.subTest(path=path, method="GET" if body is None else "POST"):
                self.api(path, body, 401, headers)

    def test_all_private_routes_enforce_auth_origin_csrf_logout_replay_and_expiry(self):
        self.start()
        self.reject_all()
        self.reject_all(f"{COOKIE}={secrets.token_urlsafe(32)}")
        self.login()
        previous = self.headers
        cookie = self.login()
        for path, body in self.routes():
            with self.subTest(path=path, body=body is not None):
                for bad in ({"Origin": "https://foreign.example"}, {"Host": "foreign.example"},
                            {"X-Forwarded-Proto": "http"}, {"Sec-Fetch-Site": "cross-site"}):
                    self.api(path, body, 403, self.headers | bad)
                if body is not None:
                    for headers in (WRITES, previous, self.headers | {"X-CSRF-Token": "fake"},
                                    [*self.headers.items(), ("X-CSRF-Token", "duplicate")]):
                        self.api(path, body, 403, headers)
        self.assertEqual(self.api("ai")["settings"]["mode"], "off")
        self.assertFalse(self.api(self.path)["removed"])
        self.api("logout", {})
        self.reject_all(cookie)
        with patch("radio.auth.SESSION_SECONDS", 0):
            expired = self.login()
        self.reject_all(expired)

    def test_invalid_input_and_exclusions_do_not_create_jobs_or_leak_words(self):
        self.start()
        self.login()
        for path, body in (
            ("ai/settings", {"summary": True}), ("ai/settings", {"paused": 1}),
            ("ai/settings", {"model": "../" + PHRASE}),
            ("ai/settings", {"mode": "selected", "channels": []}),
            ("ai/settings", {"idle_start": 24, "idle_end": 4}),
            ("ai/schedule", {"enabled": True, "clock": "00:15"}),
            ("ai/schedule", {"enabled": False, "clock": "26:00"}),
            ("ai/backfill", {"first": DAY, "last": "2023-01-01", "confirm": True}),
            ("ai/backfill", RANGE | {"confirm": True}),
            ("daily", {"day": "2020-02-31"}), ("daily", {"day": DAY, "offset": -1}),
            ("daily", {"day": DAY, "source": "hardware"}),
            ("browse", {"filters": {"phrase": PHRASE * 30}}),
            (self.path, {"action": "queue"}), (self.path, {"action": PHRASE}),
            (self.path + "/edit", {"segment": 0, "text": PHRASE}),
        ):
            with self.subTest(path=path, body=body):
                self.api(path, body, 422)
        self.api(self.path + "/edit", {"segment": 0, "text": PHRASE * 300}, 413)
        self.api("transcript/" + "0" * 32, code=404)
        self.api("transcript/owner.hash", code=404)
        self.api("ai/settings", {"mode": "demand", "summary": True})
        self.api("daily/generate", {"day": DAY}, 409)  # no verified model
        for flag in ("encrypted", "excluded", "unauthorized"):
            key = self.state.archive.save(Clip(START, Channel(), (flag,), bytes(320)))
            self.act("queue", path="transcript/" + key, code=422)
        self.assertEqual(self.api("ai/backfill", RANGE)["count"], 1)
        self.assertEqual(self.api("ai")["backlog"], 0)
        self.assertFalse(list(self.inbox.glob("*.wav")))

    def ready(self):
        models = {"tiny.en": 123, "qwen": 234}
        ready = dict(time=time.time(), mode="demo", models=models,
                     hashes={model: "a" * 64 for model in models})
        private(self.results / "ready.json", json.dumps(ready).encode())

    def worker_result(self, data):
        self.state.jobs.tick()
        job, = self.inbox.glob("*.json")
        request = json.loads(job.read_bytes())
        self.assertEqual(request["mode"], "demo")
        result = request | dict(status="ok", data=data, elapsed=1, rss=64)
        private(self.results / job.name, json.dumps(result).encode())
        self.state.jobs.tick()

    def test_shutdown_saves_the_last_call_before_waiting_for_optional_work(self):
        self.start()
        recorder, daily, jobs = self.state.recorder, self.state.daily, self.state.jobs
        archive = self.root / "demo" / "archive"
        recorder.connection(True)
        recorder.status(NORTH.xml())
        recorder.audio(b"\x11\x04" * 800)
        save, order = recorder.archive.save, []

        def slow_save(clip):
            # Optional work has already been told to stop, without a wait.
            order.append((daily.stop.is_set(), jobs.stop.is_set()))
            time.sleep(.1)
            return save(clip)

        def stalled(close, name):
            def wait():
                order.append((name, recorder.writer.is_alive(), len(list(archive.glob("*.wav")))))
                close()
                raise OSError("optional cleanup failed")
            return wait

        with (patch.object(recorder.archive, "save", side_effect=slow_save),
              patch.object(daily, "close", stalled(daily.close, "daily")),
              patch.object(jobs, "close", stalled(jobs.close, "jobs"))):
            self.client.__exit__(None, None, None)
        # The fixture call and the last call are both on disk before either wait.
        self.assertEqual(order, [(True, True), ("daily", False, 2), ("jobs", False, 2)])
        restarted = Archive(self.root / "demo", "demo", 64 << 20, 0)
        self.addCleanup(restarted.close)
        self.assertEqual(restarted.stats(0)["count"], 2)

    def test_failed_disable_cannot_rearm_schedule_on_next_enable(self):
        self.start()
        self.login()
        self.api("ai/settings", {"mode": "demand", "summary": True})
        self.api("ai/schedule", {"enabled": True, "clock": "03:00"})
        with patch.object(self.state.daily, "clear", side_effect=OSError(PHRASE)):
            # The change is saved, so it must not be reported as refused.
            self.assertFalse(self.api("ai/settings", {"summary": False})["settings"]["summary"])
            self.api("ai/settings", {"summary": True}, code=503)
            self.assertFalse(self.api("ai")["settings"]["summary"])
        status = self.api("ai/settings", {"summary": True})
        self.assertFalse(status["schedule"]["enabled"])

    def test_storage_fault_hides_text_and_falls_back_to_factual_counts(self):
        self.start()
        self.login()
        self.ready()
        self.api("ai/settings", {"mode": "demand", "summary": True})
        self.act("queue")
        self.worker_result([SPAN])
        revision = self.api(self.path)["revision"]
        with patch.object(self.state.jobs, "_signature", side_effect=OSError(PHRASE)):
            self.api(self.path, code=503)
            self.api("browse", {"filters": {"phrase": PHRASE}}, code=503)
            self.api(self.path + "/edit", {"segment": 0, "text": "New text", "revision": revision}, code=503)
            view = self.api("daily", {"day": DAY})
            self.assertTrue(view["fault"])
            self.assertEqual((view["count"], view["items"]), (1, []))
            self.assertNotIn(PHRASE, str(view))
        self.assertEqual(self.api(self.path)["segments"], [SPAN])

    def test_owner_search_edit_and_remove_are_scoped_and_preserve_wav(self):
        self.start()
        self.login()
        original = self.api(self.download)
        self.ready()
        status = self.api("ai/settings", {"mode": "demand", "summary": True})
        self.assertEqual(status["backlog"], 0)
        self.assertFalse(status["schedule"]["enabled"])
        self.api("ai/schedule", {"enabled": True, "clock": "01:15"})
        self.assertEqual(self.api("ai")["schedule"]["clock"], "01:15")
        preview = self.api("ai/backfill", RANGE)
        self.assertGreater(preview["estimate"], len(original))
        self.assertEqual(preview["queued"], 0)
        self.assertEqual(self.api("ai/backfill", RANGE | {"confirm": True, "approval": preview["approval"]})["queued"], 1)
        self.assertEqual(self.act("cancel")["state"], "skipped")
        self.assertEqual(self.act("queue")["state"], "pending")
        self.worker_result([SPAN])
        self.assertEqual(self.api(self.path)["segments"], [SPAN])
        self.api("bookmark/" + self.clip, {"value": True})
        filters = dict(phrase=PHRASE.upper(), start=str(int(START)), end=str(int(END)),
                       name="Training", talkgroup="121", system="Examples", bookmarked=True)
        match = self.api("browse", {"filters": filters})
        self.assertEqual([i["id"] for i in match["items"]], [self.clip])
        self.assertNotIn(PHRASE, json.dumps(match))
        for change in (dict(phrase="' OR 1=1 --"), dict(name="Other"),
                       dict(talkgroup="222"), dict(start=str(int(START) + 7200))):
            self.assertEqual(self.api("browse", {"filters": filters | change})["items"], [])
        self.login()
        self.api("browse", {"filters": filters, "cursor": match["cursor"]}, 422)
        corrected = {"revision": self.api(self.path)["revision"], "segment": 0, "text": "Request assistance"}
        edited = self.api(self.path + "/edit", corrected)
        self.assertEqual(edited["original"], [SPAN])
        self.assertEqual(edited["edits"][0]["version"], 1)
        self.assertEqual(self.api("browse", {"filters": filters})["items"], [])
        filters["phrase"] = corrected["text"]
        self.assertEqual(self.api("browse", {"filters": filters})["items"][0]["id"], self.clip)
        self.api("daily/generate", {"day": DAY})
        self.state.daily.tick(now=START + 5)
        self.worker_result([0])
        # Trigger an explicit refresh without sleeping for the scheduler's timer.
        self.api("daily/generate", {"day": DAY})
        self.state.daily.tick(now=START + 5)
        report = self.api("daily", {"day": DAY})
        self.assertEqual(report["summary"]["state"], "complete")
        evidence, = report["items"]
        self.assertEqual((evidence["text"], evidence["offset"], evidence["call"]["id"]),
                         (corrected["text"], SPAN["start"], self.clip))
        self.api("daily/remove", {"day": DAY})
        self.assertFalse(self.api("daily", {"day": DAY})["items"])
        self.assertEqual(self.api(self.path)["state"], "usable")
        self.assertTrue(self.act("remove")["removed"])
        self.assertEqual(self.api("browse", {"filters": filters})["items"], [])
        preview = self.api("ai/backfill", RANGE)
        self.assertEqual(self.api("ai/backfill", RANGE | {"confirm": True, "approval": preview["approval"]})["queued"], 0)
        self.assertEqual(self.api(self.download), original)

    def capture(self):
        recorder = self.state.recorder
        recorder.connection(True)
        recorder.status(NORTH.xml())
        recorder.audio(b"\x34\x12" * 160)
        self.assertTrue(any(self.api("live")))
        recorder.connection(False)
        deadline = time.monotonic() + 3
        while not recorder.snapshot()["saved"]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.005)
        self.assertEqual(self.api("status")["dropped"], 0)
        self.assertEqual(len(self.api("browse", {"filters": {}})["items"]), 2)
        self.api(self.download)

    def test_trial_cannot_enable_ai(self):
        with TemporaryDirectory() as root, self.assertRaises(ValueError):
            Config(Path(root), "http://127.0.0.1:18765", trial=True, ai=True)

    def assert_recorder_only(self, requested):
        self.start(ai=requested, fail=True)
        self.login()
        info = self.api("ai")
        self.assertFalse(info["enabled"])
        self.assertEqual(info["fault"], requested)
        self.assertNotIn(PHRASE, str(info))
        for path, body in self.routes():
            if path in ("ai", "daily") or path.startswith("audio/"):
                continue
            self.api(path, body, 409)
        self.assertEqual(self.api("daily", {"day": DAY})["categories"]["skipped"], 1)
        self.capture()

    def test_disabled_service_keeps_recording(self):
        self.assert_recorder_only(False)

    def test_broken_optional_service_keeps_recording(self):
        self.assert_recorder_only(True)

    def test_exclusion_with_all_processing_enabled_does_not_stage_or_publish(self):
        self.start()
        self.login()
        self.ready()
        self.api("ai/settings", {"mode": "all", "summary": True})
        receiver = self.state.recorder
        receiver.connection(True)
        self.assertTrue(receiver.status(NORTH.xml().replace(
            b"<Property ", b'<Property Encrypted="yes" ')))
        for _ in range(10):
            receiver.audio(b"\x34\x12" * 160)
        self.assertEqual(self.api("live"), bytes(3200))
        receiver.connection(False)
        self.assertEqual(receiver.snapshot()["pending"], 0)
        self.assertEqual(receiver.snapshot()["saved"], 0)
        self.assertEqual(self.state.archive.tail(), 1)  # only the pre-existing synthetic WAV
        day = {"day": self.api("ai")["today"]}
        self.api("daily/generate", day)
        self.state.daily.tick()
        self.state.jobs.tick()
        report = self.api("daily", day)
        self.assertEqual((report["count"], report["categories"]["usable"]), (0, 0))
        self.assertEqual((report["summary"]["sent"], report["items"]), (0, []))
        self.assertEqual(self.api("ai")["backlog"], 0)
        self.assertEqual([p.name for p in self.inbox.iterdir()], [".relay-mode"])

    def test_daily_read_stall_does_not_block_receiver_writer_or_playback(self):
        self.start()
        self.login()
        entered, release = Event(), Event()
        read = self.state.jobs.transcripts

        def slow_read(keys):
            entered.set()
            if not release.wait(5):
                raise TimeoutError
            return read(keys)

        with patch.object(self.state.jobs, "transcripts", side_effect=slow_read):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(self.api, "daily", {"day": DAY})
                try:
                    self.assertTrue(entered.wait(2))
                    self.capture()
                    self.assertFalse(future.done())
                finally:
                    release.set()
                self.assertEqual(future.result(timeout=3)["count"], 1)

    def test_public_assets_have_no_private_content_and_require_trusted_proxy(self):
        self.start()
        for filename in ("browse.js", "ai.js", "daily.js", "daily.css"):
            with self.subTest(filename=filename):
                path = "/static/" + filename
                asset = self.client.get(path)
                self.assertEqual(asset.status_code, 200)
                self.assertIn("no-store", asset.headers["cache-control"])
                self.assertEqual(asset.headers["cross-origin-resource-policy"], "same-origin")
                self.assertEqual(asset.headers["x-content-type-options"], "nosniff")
                for secret in (self.password, str(self.root), PHRASE, self.clip):
                    self.assertNotIn(secret, asset.text)
                denied = self.client.get(path, headers={"X-Forwarded-Proto": "http"})
                self.assertEqual(denied.status_code, 403)
        for name in ("jobs.sqlite3", "daily.sqlite3", "health.sqlite3", "ready.json"):
            self.assertEqual(self.client.get("/static/" + name).status_code, 401)

    def test_daily_channel_links_exact_names_null_frequency_and_reused_tg(self):
        self.start(ai=False)
        self.login()

        def record(channel, when=START):
            return self.state.archive.save(Clip(when, channel, (), b"\x03\x04" * 160))

        conventional = Channel(kind="conventional", name="Dispatch", system="South",
                               department="Night", modulation="FM", hz=None)
        same_id = Channel(kind="trunked", name="Training", talkgroup="121")
        examples = replace(same_id, system="Examples", hz=851212500)
        other = replace(same_id, system="Other", hz=851212500)
        expected = {
            frozenset((self.clip, record(examples),
                       record(replace(examples, name="Alias", hz=854500000)))),
            frozenset((record(other),)),
            frozenset((record(same_id),)),
            frozenset((record(replace(examples, talkgroup="222")),)),
        }
        for variant in (conventional, replace(conventional, hz=155000000),
                        replace(conventional, name="Dispatch West"), replace(conventional, name=""),
                        replace(conventional, department=""), replace(conventional, modulation=""),
                        replace(conventional, system="Other"), Channel()):
            expected.add(frozenset((record(variant),)))
        # Correct labels but outside the chosen Chicago calendar day.
        record(examples, START - 1)
        record(conventional, END)

        def browse(scope):
            filters = {"start": str(int(START)), "end": str(int(END)), **scope}
            return frozenset(r["id"] for r in self.api("browse", {"filters": filters})["items"])

        day = self.api("daily", {"day": DAY})
        self.assertEqual(len(day["channels"]), len(expected))
        self.assertEqual(day["count"], sum(map(len, expected)))
        self.assertEqual(browse({}), frozenset().union(*expected))
        for channel in day["channels"]:
            with self.subTest(channel=channel):
                identity = {k: v for k, v in channel.items() if k not in ("count", "samples")}
                scope = {"channel": identity}
                ids = browse(scope)
                self.assertIn(ids, expected)
                expected.remove(ids)
                selected = self.api("daily", {"day": DAY, **scope})
                self.assertEqual(selected["channels"], [channel])
                self.assertEqual(selected["total"], day["count"])
                self.assertEqual(selected["count"], len(ids))
                self.assertEqual(selected["seconds"], channel["samples"] / 8000)
        self.assertFalse(expected)
        for system, count in (("Examples", 4), ("Other", 2), ("South", 6)):
            selected = self.api("daily", {"day": DAY, "system": system})
            self.assertEqual(selected["count"], count)
            self.assertEqual(len(browse({"system": system})), count)
        del identity["hz"]  # missing is invalid, null is an exact match
        self.api("daily", {"day": DAY, "channel": identity}, 422)
        self.api("browse", {"filters": {"channel": identity}}, 422)

    def test_runtime_derived_database_failure_preserves_factual_overview(self):
        self.start()
        self.login()
        with patch.object(self.state.jobs, "status", side_effect=sqlite3.DatabaseError(PHRASE)):
            self.capture()
            info = self.api("ai")
            self.assertFalse(info["enabled"])
            self.assertTrue(info["fault"])
            self.assertNotIn(PHRASE, str(info))
            self.assertGreater(info["today"], info["yesterday"])
            report = self.api("daily", {"day": DAY})
            self.assertTrue(report["fault"])
            self.assertEqual(report["count"], 1)
            self.assertEqual(report["items"], [])
            self.assertNotIn(PHRASE, str(report))
