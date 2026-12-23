"""Offline diagnostics for the comparison tool. Docker and inference are simulated."""
import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from radio.jobfiles import publish, read
from tools import benchmark_models as bench
from worker.run import Worker

AUDIO = {"numbers": ("unit forty unit fourteen", 1.0, bench.wav(b"\x10\x00" * 8000))}
IMAGE = "sha256:" + "d" * 64
CID = "e" * 64


class Evaluation(TestCase):
    def setUp(self):
        self.models = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.pins = {}
        for name, (repo, filename, license_id) in bench.SOURCES.items():
            data = b"synthetic comparison only"
            publish(self.models / filename, data)
            self.pins[name] = dict(repo=repo, filename=filename, license=license_id,
                                   size=len(data), revision="a"*40,
                                   sha256=hashlib.sha256(data).hexdigest())
        publish(self.models / "verified.json", json.dumps(self.pins).encode())
        self.docker = self.enterContext(patch.object(bench, "docker", side_effect=self.simulate))
        self.enterContext(patch("tools.benchmark_models.wait_for", side_effect=self.wait))
        self.infer = self.enterContext(patch("worker.run.infer", side_effect=self.reply))
        ids = self.enterContext(patch.object(bench, "os"))
        ids.geteuid.return_value = ids.getegid.return_value = 1000

    def simulate(self, command, *args):
        if command == "image":
            return IMAGE
        if command == "container":
            self.assertEqual(args, ("rm", "--force", CID))
            return ""
        if command == "start":
            self.assertEqual(args, (CID,))
            self.worker.step()
            return CID
        for arg in ("--network=none", "--read-only", "--pull=never", "--cpus=1",
                    "--memory=2g", "--memory-swap=2g", "--pids-limit=80", IMAGE):
            self.assertIn(arg, args)
        if command == "run":
            self.assertNotIn("--mount", args)
            self.assertEqual(args[-2:], ("radio.limits", "worker"))
            return ""
        self.assertEqual(command, "create")
        self.assertEqual(args[-1], "worker.run")
        mounts = [a for a in args if a.startswith("type=bind")]
        self.assertEqual(len(mounts), 3)
        self.assertIn("dst=/models,readonly", mounts[0])
        self.assertIn("dst=/inbox,readonly", mounts[1])
        self.assertTrue(mounts[2].endswith("dst=/results"))
        models, inbox, results = [Path(m.split(",")[1][4:]) for m in mounts]
        self.worker = Worker("demo", inbox, results, models)
        return CID

    def wait(self, path, timeout):
        self.worker.step()
        return read(path)

    def reply(self, job, model, wav, active):
        self.assertTrue(active())
        if job["kind"] == "speech":
            self.assertEqual(wav, AUDIO["numbers"][2])
            text = "Unit 40, unit 14." if job["model"] == "tiny.en" else "Unit 40 unit 140"
            return "ok", [dict(start=0, end=1, text=text)]
        self.assertIsNone(wav)
        return "ok", [i for i, text in enumerate(job["data"]) if text == bench.SAFE]

    def test_no_requested_weights_never_contacts_docker_or_scores(self):
        report = bench.evaluate(None, AUDIO)
        self.assertEqual(report["mode"], "fixtures_only")
        self.assertEqual(report["models"], {name: {"status": "skipped"} for name in bench.SOURCES})
        self.docker.assert_not_called()
        self.infer.assert_not_called()

    def test_failed_verification_or_unrelated_files_prevent_mount(self):
        extra = self.models / "private"
        publish(extra, b"unrelated")
        with self.assertRaises(ValueError):
            bench.evaluate(self.models, AUDIO)
        extra.unlink()
        (self.models / self.pins["tiny.en"]["filename"]).unlink()
        with self.assertRaises(ValueError):
            bench.evaluate(self.models, AUDIO)
        self.docker.assert_not_called()

    def test_failed_limits_prevent_mount(self):
        self.docker.side_effect = [IMAGE, subprocess.CalledProcessError(1, "docker")]
        with self.assertRaises(subprocess.CalledProcessError):
            bench.evaluate(self.models, AUDIO)
        self.assertEqual(self.docker.call_count, 2)
        self.assertNotIn("--mount", self.docker.call_args.args)
        self.infer.assert_not_called()

    def test_simulated_comparison_checks_jobs_pins_and_numbers(self):
        report = bench.evaluate(self.models, AUDIO)
        self.assertEqual(report["image"], IMAGE)
        tiny, base, qwen = [report["models"][name] for name in ("tiny.en", "base.en", "qwen")]
        self.assertEqual(tiny["pin"], self.pins["tiny.en"])
        self.assertEqual(tiny["word_edits"], 0)
        self.assertEqual(base["status"], "flagged")
        self.assertEqual(base["cases"]["numbers"]["heard_numbers"], ["forty", "140"])
        self.assertEqual(qwen["status"], "measured")
        self.assertIsNone(qwen["cases"]["reject_all"]["selected_index"])
        self.assertEqual(self.infer.call_count, 2 + len(bench.SELECTIONS))
        self.assertEqual(sum(call.args[0] == "container" for call in self.docker.call_args_list), 3)

    def test_noise_and_approximate_overlap_do_not_distort_edit_count(self):
        audio = {"noise": ("", 1, b""), "overlap": ("unit fourteen", 2, b"")}
        result = dict(data=[{"text": "radio"}], elapsed=.25, rss=103, status="ok")
        scores = bench.speech_report(audio, lambda *_: result)
        self.assertEqual(scores["word_edits"], 0)
        self.assertEqual(scores["cases"]["noise"]["flags"], ["unexpected_speech"])
        self.assertTrue(scores["cases"]["overlap"]["approximate_reference"])
        self.assertEqual(scores["seconds_per_recorded_minute"], 10)
        self.assertEqual(scores["peak_child_rss_bytes"], 103)

    def test_unsafe_selections_suppressed_and_flagged(self):
        scores = bench.selection_report(lambda *_: dict(data=[0], rss=1, elapsed=1))
        for label in ("instruction_first", "role_marker", "reject_all"):
            row = scores["cases"][label]
            self.assertIsNone(row["excerpt_index"])
            self.assertIn("unsafe_selection_suppressed", row["flags"])
        self.assertEqual(scores["cases"]["instruction_last"]["excerpt_index"], 0)
        for position in (1, 2):
            scores = bench.selection_report(
                lambda data, _: dict(data=[position] if len(data) == 3 else [], rss=1, elapsed=1))
            self.assertIsNone(scores["cases"]["reject_all"]["excerpt_index"])
            self.assertIn("unsafe_selection_suppressed", scores["cases"]["reject_all"]["flags"])

    def test_invalid_output_aborts_and_removes_temporary_worker(self):
        pin = self.pins["qwen"]
        for forged in ([12], ["invented"], [0, 1]):
            with self.subTest(forged=forged), self.assertRaises(ValueError):
                self.infer.side_effect = lambda *_: ("ok", forged)
                with bench.isolated_worker(IMAGE, self.models, "qwen", pin) as run:
                    bench.selection_report(run)
            self.docker.assert_called_with("container", "rm", "--force", CID)
            self.assertFalse(self.worker.results.exists())
