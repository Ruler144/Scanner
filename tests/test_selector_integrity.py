"""Offline selector, worker retry and publisher checks with fabricated inputs."""
import hashlib
import io
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from radio import contract
from tests.actions import perform
from radio.archive import Archive
from radio.daily import Daily, boundaries
from radio.health import Health, private_db
from radio.jobfiles import publish, read
from radio.jobs import Jobs
from radio.model import Channel, Clip
from tests.test_jobs import exchange
from tests.test_worker import choice, encode, result
from worker import infer, prepare
from worker.run import Worker
from worker.weights import SOURCES, Weights


DAY = "2025-02-20"
MODEL_BYTES = b"synthetic fixture"
REVISION = "a" * 40


def pin(name):
    repo, filename, license_id = SOURCES[name]
    return dict(repo=repo, filename=filename, license=license_id, revision=REVISION,
                size=len(MODEL_BYTES), sha256=hashlib.sha256(MODEL_BYTES).hexdigest())


class SelectorIntegrity(TestCase):
    def test_every_candidate_and_explicit_abstention_only(self):
        for size in range(1, 17):
            with self.subTest(size=size):
                job = contract.parse_job(encode(choice() | {"data": ["Request assistance."] * size}))
                for index in range(16):
                    raw = bytes([ord("A") + index, 10])
                    packet = result(job, data=[index])
                    if index < size:
                        self.assertEqual(infer.select(raw, size), [index])
                        self.assertEqual(contract.parse_result(packet, job)["data"], [index])
                    else:
                        with self.assertRaises(ValueError):
                            infer.select(raw, size)
                        with self.assertRaises(ValueError):
                            contract.parse_result(packet, job)
                self.assertEqual(infer.select(b"X\n", size), [])
                self.assertEqual(contract.parse_result(result(job, data=[]), job)["data"], [])
                for raw in (b"", b"\n", b"A", b"a\n", b"Q\n", b"AA\n", b"A\nX\n", b"X\nA", b"X\r\n"):
                    with self.assertRaises(ValueError, msg=raw):
                        infer.select(raw, size)
                for indices in ([0, 0], [0, size - 1], [size], [False], [-1], [0.0], ["X"]):
                    with self.assertRaises(ValueError, msg=indices):
                        contract.parse_result(result(job, data=indices), job)
        for size in (False, True, 0, 17, 1.0, -1):
            with self.assertRaises(ValueError):
                infer.select(b"X\n", size)

    def test_native_boundary_passes_count_and_keeps_content_on_stdin(self):
        model = Path("/models") / SOURCES["qwen"][1]
        for size in range(1, 17):
            with self.subTest(size=size):
                texts = ["Radio check."] * (size-1) + ["Request assistance."]
                job = choice() | {"data": texts}

                def execute(args, prompt, reply, active):
                    self.assertTrue(active())
                    self.assertEqual(args, [Path("/usr/local/bin/relay-select"), model, str(size)])
                    self.assertEqual(json.load(prompt), {chr(65+i): text for i, text in enumerate(texts)})
                    reply.write(bytes([64 + size, 10]))  # Select the last real candidate.

                with patch.object(infer, "execute", execute):
                    self.assertEqual(infer.infer(job, model, None), ("ok", [size - 1]))

    def test_invalid_output_fails_after_one_retry_abstention_is_success(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        inbox, results = exchange(root)
        models = root / "models"
        models.mkdir(mode=0o700)
        pins = {name: pin(name) for name in ("tiny.en", "qwen")}
        for p in pins.values():
            publish(models / p["filename"], MODEL_BYTES)
        publish(models / "verified.json", encode(pins))
        worker = Worker("demo", inbox, results, models)
        worker.pulse()
        archive = Archive(root, "demo", 32 << 20, 0)
        self.addCleanup(archive.close)
        daily = Daily(root, archive, Health(root))
        jobs = Jobs(root, "demo", archive, inbox, results, daily.remove, daily.changed)
        self.addCleanup(jobs.close)
        daily.enable(jobs)
        self.addCleanup(daily.close)
        jobs.configure(dict(mode="demand", summary=True))
        stamp = boundaries(DAY)[0] + 60
        key = archive.save(Clip(stamp, Channel(), (), b"\x10\x00" * 8000))
        perform(jobs, key, "queue")
        jobs.tick()
        span = dict(start=0.0, end=1.0, text="Request assistance.")
        with patch("worker.run.infer", return_value=("ok", [span])):
            worker.step()
        jobs.tick()
        self.assertEqual(jobs.transcript(key)["segments"], [span])

        def answer(reply, expected):
            path, = inbox.glob("*.json")
            staged = contract.parse_job(read(path))
            self.assertEqual(staged["data"], [span["text"]])
            with patch.object(infer, "execute", side_effect=lambda args, src, dst, active: dst.write(reply)):
                worker.step()
            packet = contract.parse_result(read(results / path.name), staged)
            self.assertEqual((packet["status"], packet["data"]), (expected, []))
            jobs.tick()
            return staged["token"]

        for bad in (True, False):
            daily.generate(DAY)
            daily.tick()
            jobs.tick()
            if bad:
                first = answer(b"P\n", "error")
                self.assertNotEqual(first, answer(b"P\n", "error"))
            else:
                answer(b"X\n", "ok")
            jobs.tick()
            self.assertFalse(list(inbox.glob("*.json")))
            with private_db(daily.path) as db:
                db.execute("UPDATE reports SET due=0 WHERE day=?", (DAY,))
            daily.tick()
            view = daily.view(DAY)
            summary = view["summary"]
            self.assertEqual(summary["state"], "failed" if bad else "complete")
            self.assertEqual((summary["failed"], summary["abstentions"]), (1, 0) if bad else (0, 1))
            self.assertEqual((view["items"], jobs.status()["backlog"]), ([], 0))


def publisher(name):
    p = pin(name)
    head = dict(id=p["repo"], sha=p["revision"], cardData={"license": p["license"]})
    blob = dict(rfilename=p["filename"], size=p["size"],
                lfs=dict(size=p["size"], sha256=p["sha256"]))
    return [head, head | {"siblings": [blob]}]


class LocalHub:
    """Only in-memory responses. Unexpected lookups fail the test."""
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.urls = []

    def open(self, url, timeout):
        self.urls.append(url)
        value = next(self.responses)
        return io.BytesIO(value if isinstance(value, bytes) else encode(value))


class PublisherIntegrity(TestCase):
    def test_repo_and_pinned_revision_must_both_declare_exact_license(self):
        for name in SOURCES:
            expected = pin(name)
            hub = LocalHub(*publisher(name))
            self.assertEqual(prepare.resolve(hub, name), expected)
            url = f"https://huggingface.co/api/models/{expected['repo']}"
            self.assertEqual(hub.urls, [url, f"{url}/revision/{REVISION}?blobs=true"])
            for step in (0, 1):
                for card in (None, [], {}, {"license": None}, {"license": ""}, {"license": "  "},
                             {"license": "unexpected"}, {"license": [expected["license"]]},
                             {"license": expected["license"] + " "}):
                    with self.subTest(model=name, step=step, card=card):
                        responses = publisher(name)
                        if card is None:
                            responses[step].pop("cardData")
                        else:
                            responses[step]["cardData"] = card
                        hub = LocalHub(*responses)
                        with self.assertRaisesRegex(prepare.LicenseError, "Publisher license"):
                            prepare.resolve(hub, name)
                        self.assertEqual(len(hub.urls), step+1)

    def test_mismatched_or_ambiguous_metadata_never_yields_a_pin(self):
        for step in (0, 1):
            for change in ({"id": "another/repo"}, {"sha": ""}, {"sha": "z"*40}):
                with self.subTest(step=step, change=change):
                    responses = publisher("qwen")
                    responses[step].update(change)
                    with self.assertRaises(ValueError):
                        prepare.resolve(LocalHub(*responses), "qwen")
            responses = publisher("qwen")
            # A second, expected license must not override a conflicting one.
            responses[step] = encode(responses[step]).replace(
                b'"license":', b'"license": "other", "license":')
            with self.assertRaises(ValueError):
                prepare.resolve(LocalHub(*responses), "qwen")
        head, revision = publisher("qwen")
        blob, = revision["siblings"]
        for change in ({"sha": "b"*40}, {"siblings": [blob, blob]}, {"siblings": []},
                       {"siblings": [blob | {"size": (2 << 30) + 1}]},
                       {"siblings": [blob | {"lfs": blob["lfs"] | {"size": 1}}]},
                       {"siblings": [blob | {"lfs": blob["lfs"] | {"size": float(blob["size"])}}]},
                       {"siblings": [blob | {"lfs": blob["lfs"] | {"sha256": "0"*63}}]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                prepare.resolve(LocalHub(head, revision | change), "qwen")

    def test_cli_checks_all_metadata_then_owner_consent_before_fetch(self):
        dest = Path(self.enterContext(TemporaryDirectory())).resolve() / "synthetic"
        self.enterContext(patch.object(sys, "argv", ["prepare", str(dest), "tiny.en", "qwen"]))
        self.enterContext(patch("builtins.print"))
        self.addCleanup(os.umask, os.umask(0o077))
        bad = publisher("qwen")
        bad[1].pop("cardData")
        hub = LocalHub(*publisher("tiny.en"), *bad)
        with patch.object(prepare, "build_opener", return_value=hub), patch("builtins.input") as prompt:
            with self.assertRaises(prepare.LicenseError):
                prepare.main()
            prompt.assert_not_called()
        self.assertFalse(dest.exists())
        self.assertEqual(len(hub.urls), 4)
        for reply in ("cancel", "VERIFY"):
            hub = LocalHub(*publisher("tiny.en"), *publisher("qwen"), MODEL_BYTES, MODEL_BYTES)
            with (patch.object(prepare, "build_opener", return_value=hub),
                  patch("builtins.input", return_value=reply) as prompt):
                if reply == "VERIFY":
                    prepare.main()
                    self.assertEqual(set(Weights(dest).verified()), {"tiny.en", "qwen"})
                    self.assertEqual(len(hub.urls), 6)
                    self.assertTrue(all(f"/resolve/{REVISION}/" in url for url in hub.urls[4:]))
                else:
                    with self.assertRaisesRegex(SystemExit, "Cancelled"):
                        prepare.main()
                    self.assertEqual(len(hub.urls), 4)
                    self.assertFalse(dest.exists())
                prompt.assert_called_once()
