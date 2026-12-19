"""Security regression tests against the real ASGI app, entirely in process."""
import secrets
import stat
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from radio.auth import Auth, setup
from radio.config import Config
from radio.model import Channel, Clip
from radio.web import create_app

ORIGIN = "https://console.example.ts.net:8443"
WRITES = {"Origin": ORIGIN, "X-Console": "1"}
PROXY = {"X-Forwarded-Proto": "https"}
COOKIE = "__Host-radio"


class SetupTests(unittest.TestCase):
    def test_trial_is_only_possible_for_loopback_simulation(self):
        local_origin = "http://127.0.0.1:18765"
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for bad in (
                dict(origin=local_origin, trial=True, mode="hardware", ip="192.168.1.2"),
                dict(origin="http://0.0.0.0:18765", trial=True),
                dict(origin="http://127.0.0.1:18765@invalid.example", trial=True),
                dict(origin=ORIGIN, trial=True),
                dict(origin=local_origin),
                dict(origin=ORIGIN, mode="hardware"),
                dict(origin=ORIGIN, mode="demo", ip="192.168.1.2"),
            ):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    Config(root, **bad)

    def test_owner_file_must_be_private_regular_file(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "owner.hash"
            setup(root, secrets.token_urlsafe())
            path.chmod(0o644)
            with self.assertRaises(RuntimeError):
                Auth(root, trial=False)
            path.chmod(0o600)
            path.rename(root / "elsewhere")
            path.symlink_to("elsewhere")
            with self.assertRaises(RuntimeError):
                Auth(root, trial=False)

    def test_setup_is_exclusive(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(RuntimeError):
                with TestClient(create_app(Config(root, ORIGIN))):
                    self.fail("deployment must not start without an owner")
            with self.assertRaises(ValueError):
                setup(root, "too short")
            password = secrets.token_urlsafe()
            setup(root, password)
            credential = root / "owner.hash"
            self.assertEqual(stat.S_IMODE(credential.stat().st_mode), 0o600)
            contents = credential.read_text()
            self.assertTrue(contents.startswith("$argon2id$"))
            self.assertNotIn(password, contents)
            with self.assertRaises(FileExistsError):
                setup(root, secrets.token_urlsafe())
            self.assertEqual(credential.read_text(), contents)


class WebSecurityTests(unittest.TestCase):
    """Exercise deployed authentication with a synthetic receiver."""

    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.root = Path(directory)
        self.password = secrets.token_urlsafe()
        setup(self.root, self.password)
        self.app = create_app(Config(self.root, ORIGIN, reserve=0))
        self.client = self.enterContext(TestClient(
            self.app, base_url=ORIGIN, headers=PROXY, follow_redirects=False,
        ))

    def login(self):
        response = self.client.post(
            "/api/login", headers=WRITES, json={"password": self.password},
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.password, response.text)
        return response

    def assert_rejected(self, response):
        self.assertTrue(400 <= response.status_code < 500, response.status_code)
        self.assertNotIn(self.password, response.text)
        self.assertNotIn("$argon2", response.text)
        self.assertNotIn(str(self.root), response.text)
        self.assertNotIn("access-control-allow-origin", response.headers)
        self.assertNotIn("set-cookie", response.headers)

    def assert_private(self, cookie=None, clip_id=None):
        clip_id = clip_id or self.app.state.archive.search(limit=1)[0]["id"]
        headers = {"Cookie": f"{COOKIE}={cookie}"} if cookie else {}
        for item in (
            "session", "status", "live", "calls", "history", "admin",
            f"audio/{clip_id}", f"audio/{clip_id}?download=true",
        ):
            with self.subTest(endpoint=item):
                response = self.client.get("/api/" + item, headers=headers)
                self.assertEqual(response.status_code, 401)
                self.assertIn("no-store", response.headers["cache-control"])
                self.assertNotIn("RIFF", response.text)
                self.assertNotIn("csrf", response.text.lower())

    def test_anonymous_and_forged_sessions(self):
        self.assert_private()
        self.assert_private(secrets.token_urlsafe())
        for path in ("/api/login", "/api/setup", "/api/register"):
            self.assert_rejected(self.client.post(path, json={}, headers=WRITES))
        self.assert_rejected(self.client.post(
            "/api/bookmark/" + "a" * 32, json={"value": True},
            headers={**WRITES, "X-CSRF-Token": "forged"},
        ))

    def test_expiry_is_enforced_server_side(self):
        with patch("radio.auth.SESSION_SECONDS", 0):
            login = self.login()
            cookie = login.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]
            self.assertTrue(cookie)
            self.assert_private(cookie)

    def test_cookie_and_logout_replay(self):
        login = self.login()
        flags = {part.strip().lower() for part in login.headers["set-cookie"].split(";")}
        self.assertTrue({"secure", "httponly", "samesite=strict", "path=/"} <= flags)
        self.assertFalse(any(flag.startswith("domain=") for flag in flags))
        token = self.client.cookies[COOKIE]
        self.assertNotIn(token, login.text)
        csrf = login.json()["csrf"]
        self.assertTrue(csrf)
        self.assertEqual(self.client.get("/api/session").json()["csrf"], csrf)
        self.assertEqual(self.client.get("/api/status").status_code, 200)
        response = self.client.post(
            "/api/logout", json={}, headers={**WRITES, "X-CSRF-Token": csrf},
        )
        self.assertTrue(response.is_success)
        self.assertNotIn(COOKIE, self.client.cookies)
        self.assert_private(token)

    def test_login_limits_and_no_password_reflection(self):
        for _ in range(12):
            result = self.client.post(
                "/api/login", headers=WRITES, json={"password": self.password + "!"},
            )
            self.assert_rejected(result)
            if result.status_code == 429:
                break
        self.assertEqual(result.status_code, 429)
        # Rotating an untrusted forwarding header must not evade the limit.
        result = self.client.post(
            "/api/login", json={"password": self.password},
            headers={**WRITES, "X-Forwarded-For": "192.0.2.99"},
        )
        self.assertEqual(result.status_code, 429)

    def test_invalid_json_and_size_limits(self):
        for body in (b"{", b'"bad"', b'{"password":"' + b"x" * 65536 + b'"}', b"{}" + b"\xff"):
            with self.subTest(size=len(body)):
                self.assert_rejected(self.client.post(
                    "/api/login", content=body,
                    headers={**WRITES, "Content-Type": "application/json"},
                ))
        self.assert_rejected(self.client.post(
            "/api/login", headers=WRITES, data={"password": self.password},
        ))

    def test_host_origin_and_proxy_trust(self):
        self.login()
        for headers in (
            {"Host": "foreign.example"},
            {"Host": "console.example.ts.net"},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Origin": "https://console.example.ts.net"},
            {"X-Forwarded-Proto": "http"},
            {"X-Forwarded-Proto": "https, http"},
            [("X-Forwarded-Proto", "https"), ("X-Forwarded-Proto", "http")],
            [("Origin", ORIGIN), ("Origin", "https://foreign.example")],
            [("Host", "console.example.ts.net:8443"), ("Host", "foreign.example")],
        ):
            with self.subTest(headers=headers):
                self.assert_rejected(self.client.get("/api/status", headers=headers))
        del self.client.headers["X-Forwarded-Proto"]
        self.assert_rejected(self.client.get("/api/status"))

    def test_login_csrf_and_cors(self):
        for headers in ({"Origin": ORIGIN}, {"X-Console": "1"},
                        {**WRITES, "Origin": "https://foreign.example"}):
            self.assert_rejected(self.client.post(
                "/api/login", headers=headers, json={"password": self.password},
            ))
        self.assert_rejected(self.client.options(
            "/api/login", headers={
                "Origin": "https://foreign.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "X-Console, Content-Type",
            },
        ))

    def test_security_headers(self):
        for path, code in (("/", 200), ("/api/status", 401)):
            response = self.client.get(path)
            self.assertEqual(response.status_code, code)
            csp = response.headers["content-security-policy"]
            self.assertIn("default-src", csp)
            self.assertIn("frame-ancestors 'none'", csp)
            self.assertNotIn("'unsafe-eval'", csp)
            self.assertNotIn("'unsafe-inline'", csp)
            self.assertEqual(response.headers["x-content-type-options"], "nosniff")
            self.assertEqual(response.headers["referrer-policy"], "no-referrer")
            self.assertIn("no-store", response.headers["cache-control"])

    def test_no_filesystem_paths_or_private_schema(self):
        self.login()
        for path in (
            "/owner.hash", "/static/%2e%2e/owner.hash", "/static/%2e%2e%2fowner.hash",
            "/static/%2fetc%2fpasswd", "/static/%00", "/api/audio/owner.hash",
            "/api/audio/%2e%2e%2fowner.hash", "/api/audio/%5c..%5cowner.hash",
            "/api/audio/%00", "/api/audio/" + "f" * 512,
            "/openapi.json", "/docs", "/redoc",
        ):
            with self.subTest(path=path):
                self.assert_rejected(self.client.get(path))

    def test_labels_are_data_only(self):
        self.login()
        label = """<img src=x onerror=alert(1)> ' OR 1=1 -- ../owner.hash"""
        clip = Clip(time.time(), Channel(name=label), (), bytes(320))
        key = self.app.state.archive.save(clip)
        result = self.client.get("/api/calls", params={"name": label})
        self.assertTrue(result.headers["content-type"].startswith("application/json"))
        self.assertEqual([row["id"] for row in result.json()], [key])
        self.assertEqual(result.json()[0]["name"], label)
        self.assertNotIn(label, self.client.get("/").text)
        audio = self.client.get(f"/api/audio/{key}?download=true")
        self.assertEqual(audio.status_code, 200)
        self.assertIn(key + ".wav", audio.headers["content-disposition"])
        self.assertNotIn("owner.hash", audio.headers["content-disposition"])

    def test_malformed_and_conflicting_credentials(self):
        self.login()
        token = self.client.cookies[COOKIE]
        for bad_cookie in (
            f'{COOKIE}=bad value', f'{COOKIE}="\\377"', f'{COOKIE}=a=b',
            f'{COOKIE}={token}; {COOKIE}=invalid', f'{COOKIE}=invalid; {COOKIE}={token}',
        ):
            self.assert_rejected(self.client.get(
                "/api/status", headers={"Cookie": bad_cookie},
            ))

    def test_resource_permissions_and_csrf_binding(self):
        csrf_other = self.login().json()["csrf"]
        csrf = self.login().json()["csrf"]
        self.assertNotEqual(csrf_other, csrf)
        record = self.client.get("/api/calls").json()[0]
        clip_id = record["id"]
        path = f"/api/bookmark/{clip_id}"
        update = {"value": not record["bookmarked"]}
        headers = {**WRITES, "X-CSRF-Token": csrf}
        for bad in (
            WRITES, {**headers, "X-CSRF-Token": csrf_other},
            {**headers, "Origin": "https://foreign.example"},
            {"X-CSRF-Token": csrf, "X-Console": "1"},
            [*headers.items(), ("X-CSRF-Token", "invalid")],
        ):
            self.assertEqual(self.client.post(path, json=update, headers=bad).status_code, 403)
        unchanged = next(r for r in self.client.get("/api/calls").json() if r["id"] == clip_id)
        self.assertEqual(unchanged["bookmarked"], record["bookmarked"])
        self.assertTrue(self.client.post(path, json=update, headers=headers).is_success)
        records = self.client.get("/api/calls").json()
        selected = next(r for r in records if r["id"] == clip_id)
        self.assertEqual(selected["bookmarked"], update["value"])
        response = self.client.get(f"/api/audio/{clip_id}?download=true")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content[:4], b"RIFF")
        self.assertIn("attachment", response.headers["content-disposition"])
        self.assertIn("no-store", response.headers["cache-control"])
        bad_range = self.client.get(f"/api/audio/{clip_id}", headers={"Range": "bytes=0-1,4-7"})
        self.assertEqual(bad_range.status_code, 416)
        self.client.cookies.clear()
        self.assert_private(clip_id=clip_id)
