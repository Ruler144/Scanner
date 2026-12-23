from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch
import time

from radio.archive import Archive
from radio.config import Config
from radio.demo import NORTH
from radio.health import Health
from radio.recorder import Recorder


class Feed:
    def run(self, sink, stop):
        stop.wait()


class RecorderState(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        cfg = Config(root, "https://example.invalid", mode="hardware", ip="192.168.88.10")
        self.archive = Archive(root, cfg.mode, 100 << 20, 0)
        self.addCleanup(self.archive.close)
        self.r = Recorder(cfg, self.archive, Feed())
        self.r.start()
        self.addCleanup(self.r.close)
        self.r.connection(True)

    def talk(self):
        self.r.status(NORTH.xml())
        self.r.audio(b"\x34\x12" * 160)

    def flush(self):
        self.r.connection(False)
        self.r.connection(True)

    def test_silent_missing_status(self):
        for _ in range(50):
            self.r.audio(bytes(320))
        snap = self.r.snapshot()
        self.assertEqual(snap["recording"], "waiting")
        self.assertFalse(snap["capturing"] or snap["saving"] or snap["status_fresh"])
        self.flush()
        self.assertFalse(self.archive.search())

    def wait(self, name, value):
        deadline = time.monotonic() + 4
        while self.r.snapshot()[name] != value:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.005)

    def test_saving_capturing_failure_then_recovery(self):
        started, release = Event(), Event()

        def stall(clip):
            started.set()
            release.wait(3)
            raise OSError

        with patch.object(self.archive, "save", stall):
            try:
                self.talk()
                self.flush()
                self.assertTrue(started.wait(1))
                self.assertEqual(self.r.snapshot()["recording"], "saving")
                self.talk()
                state = self.r.snapshot()
                self.assertTrue(state["capturing"] and state["saving"])
                self.assertIsNone(state["last_save"])
            finally:
                release.set()
            self.wait("write_errors", 1)
            self.assertEqual(self.r.snapshot()["recording"], "error")
        self.flush()
        self.wait("saved", 1)
        self.assertIsNotNone(self.r.snapshot()["last_save"])
        self.assertEqual(self.r.snapshot()["dropped"], 1)
        self.assertEqual(len(self.archive.search()), 1)

    def test_health_reopen(self):
        root = self.r.config.root
        h = Health(root)
        t = int(time.time()) - 180
        h._persist(t)
        for kind, delta in [("online", 3), ("gap", 5), ("drop", 7), ("offline", 9)]:
            h.event(kind, t + delta)
        h._persist(t + 15)
        counts = Health(root).coverage(t//60*60, t+60)
        self.assertEqual((counts["received"], counts["offline"]), (6, 9))
        self.assertGreaterEqual(counts["unknown"], 45)
        self.assertEqual((counts["gaps"], counts["dropped"]), (1, 1))
