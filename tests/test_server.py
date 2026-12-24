"""Sign-in, request checks and log files, through Flask's own test client."""
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from studio import auth, db, library, logs, server
from tests.test_autopilot import FakeCollection

HOST = "http://127.0.0.1:8765"
PASSWORD = "correct horse"


class ServerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stored = FakeCollection()
        self.jobs = mock.Mock()
        self.jobs.busy_with.return_value = False
        for target, name, value in (
                (auth, "FILE", self.root / "admin.json"), (auth, "_failures", 0), (auth, "_blocked_until", 0.0),
                (db, "_collection", lambda: self.stored), (db, "_reachable", True), (logs, "FOLDER", self.root / "logs"),
                (server, "DATASETS", self.root / "datasets"), (library, "OUTPUT", self.root / "output"),
                (server.studio_video, "OUTPUT_DIR", self.root / "output"), (logs, "settings", dict.fromkeys(logs.LEVELS, True)),
                (server.management, "page", lambda: {"logging": logs.settings})):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(server, "JOBS", self.jobs, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        (self.root / "output").mkdir()
        with mock.patch("sys.excepthook"), mock.patch("threading.excepthook"):
            logs.setup()
        self.addCleanup(self.close_logs)
        logging.getLogger("studio").handlers[-1].setLevel(100)  # no console output in the tests
        server.panel.secret_key = auth.session_key()
        self.client = server.panel.test_client()

    def close_logs(self):
        for logger in (logs.log, logging.getLogger("waitress")):
            for handler in list(logger.handlers):
                logger.removeHandler(handler)
                handler.close()
        logs.log.propagate = True

    def send(self, method, path, data=None, client=None, headers=None):
        return (client or self.client).open(path, method=method, base_url=HOST, json=data, headers={"X-Studio": "1"} if headers is None else headers)

    def text(self, name):
        return (self.root / "logs" / f"{name}.log").read_text(encoding="utf-8")

    def create(self):
        self.assertEqual(self.send("POST", "/api/session/create", {"password": PASSWORD}).status_code, 200)

    # -- sign-in ---------------------------------------------------------------
    def test_every_address_needs_the_sign_in(self):
        self.create()
        stranger = server.panel.test_client()
        checked = 0
        for rule in server.panel.url_map.iter_rules():
            if rule.endpoint in server.PUBLIC:
                continue
            adapter = server.panel.url_map.bind("127.0.0.1")
            samples = {"kind": "audio" if rule.endpoint == "train" else "audios", "what": "switch", "name": "tiktok"}
            path = adapter.build(rule.endpoint, {**{key: "x" for key in rule.arguments}, **{k: v for k, v in samples.items() if k in rule.arguments},
                                                 **(rule.defaults or {})})
            for method in rule.methods - {"HEAD", "OPTIONS"}:
                with self.subTest(method=method, path=path):
                    self.assertEqual(self.send(method, path, client=stranger).status_code, 401)
                    checked += 1
        self.assertGreater(checked, 35)
        self.assertEqual(self.send("GET", "/api/no-such-thing", client=stranger).status_code, 401)
        self.assertEqual(server.PUBLIC, {"home", "sign_in_file", "favicon", "session_state", "create_password", "sign_in"})

    def test_first_password_then_sign_in_and_out(self):
        self.assertEqual(self.send("GET", "/api/session").json, {"password_exists": False})
        self.assertIn(b"login.js", self.send("GET", "/").data)
        self.assertEqual(self.send("POST", "/api/session/create", {"password": "short"}).status_code, 400)
        self.create()
        self.assertIn(b"app.js", self.send("GET", "/").data)
        self.assertEqual(self.send("POST", "/api/session/create", {"password": "someone else"}).status_code, 400)
        self.assertNotIn(PASSWORD, auth.FILE.read_text())

        other = server.panel.test_client()
        self.assertEqual(self.send("POST", "/api/session", {"password": "wrong one"}, other).status_code, 400)
        self.assertEqual(self.send("GET", "/api/library", client=other).status_code, 401)
        answer = self.send("POST", "/api/session", {"password": PASSWORD}, other)
        self.assertIn("HttpOnly", answer.headers["Set-Cookie"])
        self.assertIn("SameSite=Lax", answer.headers["Set-Cookie"])
        self.assertEqual(self.send("GET", "/api/library", client=other).status_code, 200)

        stolen = other.get_cookie("studio_session", "127.0.0.1").value
        self.send("DELETE", "/api/session", client=other)
        other.set_cookie("studio_session", stolen, domain="127.0.0.1")
        for client in (other, self.client):  # an old cookie is worthless after a sign-out
            self.assertEqual(self.send("GET", "/api/library", client=client).status_code, 401)

    def test_changing_the_password_ends_other_sessions(self):
        self.create()
        other = server.panel.test_client()
        self.send("POST", "/api/session", {"password": PASSWORD}, other)
        self.assertEqual(self.send("POST", "/api/session/password", {"current": "wrong one", "password": "new password"}).status_code, 400)
        self.assertEqual(self.send("POST", "/api/session/password", {"current": PASSWORD, "password": "new password"}).status_code, 200)
        self.assertEqual(self.send("GET", "/api/library").status_code, 200)
        self.assertEqual(self.send("GET", "/api/library", client=other).status_code, 401)
        self.assertEqual(self.send("POST", "/api/session", {"password": PASSWORD}, other).status_code, 400)
        self.assertEqual(self.send("POST", "/api/session", {"password": "new password"}, other).status_code, 200)

    def test_guessing_is_slowed_down(self):
        self.create()
        for _ in range(auth.ATTEMPTS):
            self.assertEqual(self.send("POST", "/api/session", {"password": "wrong one"}).json["error"], "Wrong password.")
        self.assertIn("Too many", self.send("POST", "/api/session", {"password": PASSWORD}).json["error"])
        with mock.patch.object(auth, "_blocked_until", 0.0):
            self.assertEqual(self.send("POST", "/api/session", {"password": PASSWORD}).status_code, 200)

    def test_the_sign_in_survives_a_restart_and_a_damaged_file_opens_nothing(self):
        self.create()
        self.assertEqual(auth.session_key(), server.panel.secret_key)
        auth.FILE.write_text("{")
        self.assertEqual(self.send("GET", "/api/session").status_code, 503)
        self.assertEqual(self.send("POST", "/api/session/create", {"password": "someone else"}).status_code, 503)

    def test_other_websites_are_refused(self):
        self.create()
        self.assertEqual(self.send("POST", "/api/session", {"password": PASSWORD}, headers={}).status_code, 403)
        self.assertEqual(self.send("GET", "/", headers={"Host": "evil.example"}).status_code, 403)
        self.assertEqual(self.send("GET", "/", headers={"Host": "localhost:8765"}).headers["Location"], f"{HOST}/")

    def test_files_can_be_read_in_parts_but_not_outside_the_folder(self):
        self.create()
        (self.root / "output" / "a.mp4").write_bytes(b"0123456789")
        part = self.send("GET", "/files/a.mp4", headers={"Range": "bytes=2-4"})
        self.assertEqual((part.status_code, part.data, part.headers["Content-Range"]), (206, b"234", "bytes 2-4/10"))
        part.close()
        for path in ("/files/../admin.json", "/files/..%2fadmin.json", "/files/..%5cadmin.json", "/files/C:/Windows/win.ini", "/files/"):
            self.assertEqual(self.send("GET", path).status_code, 404, path)

    def test_a_refused_upload_gives_the_reason_and_a_good_one_is_stored(self):
        self.create()
        raw = self.root / "datasets" / "audio-x" / "raw"
        raw.mkdir(parents=True)
        (raw.parent / "dataset.json").write_text('{"kind": "audios"}', encoding="utf-8")
        send = lambda name: self.client.post(f"/api/datasets/audio-x/files?name={name}", base_url=HOST, data=b"x" * 3_000_000, headers={"X-Studio": "1"})
        self.assertIn("Unsupported file type", send("notes.txt").json["error"])
        self.assertEqual([send("a.wav").json["name"], send("a.wav").json["name"]], ["a.wav", "a-2.wav"])
        self.assertEqual({file.name: file.stat().st_size for file in raw.iterdir()}, {"a.wav": 3_000_000, "a-2.wav": 3_000_000})

    def test_a_failed_channel_login_returns_to_the_page_with_the_reason(self):
        self.create()
        for name in ("tiktok", "youtube"):
            answer = self.send("GET", f"/{name}/callback/?error=access_denied&state=wrong")
            self.assertEqual((answer.status_code, answer.headers["Location"]), (302, "/#management"))
            self.assertIn("expired or was not started here", self.send("GET", "/api/management").json["notice"])
            self.assertNotIn("notice", self.send("GET", "/api/management").json)  # shown once

    # -- logs ------------------------------------------------------------------
    def test_each_level_has_its_file_and_its_switch(self):
        self.create()
        self.assertEqual(self.send("POST", "/api/management/logging", {"name": "warning", "on": False}).json["logging"],
                         {"info": True, "warning": False, "error": True})
        self.assertFalse(self.stored["logging"]["warning"])
        for level in logs.LEVELS:
            getattr(logs.log, level)("first %s", level)
        for level in logs.LEVELS:
            self.send("POST", "/api/management/logging", {"name": level, "on": level == "warning"})
            getattr(logs.log, level)("second %s", level)
        self.assertEqual({(level, word) for level in logs.LEVELS for word in ("first", "second") if f"{word} {level}" in self.text(level)},
                         {("info", "first"), ("error", "first"), ("warning", "second")})
        self.assertNotIn("first error", self.text("info") + self.text("warning"))
        self.assertEqual(self.send("POST", "/api/management/logging", {"name": "debug", "on": True}).status_code, 400)
        self.assertEqual(self.send("POST", "/api/management/logging", {"name": "info", "on": "yes"}).status_code, 400)

    def test_the_choice_is_read_from_the_database_and_kept_without_it(self):
        self.stored["logging"] = {"info": False}
        logs.refresh()
        self.assertEqual(logs.settings, {"info": False, "warning": True, "error": True})
        with mock.patch.object(db, "load", side_effect=db.Unavailable("offline")):
            logs.refresh()
        self.assertFalse(logs.settings["info"])

    def test_requests_and_faults_are_logged_without_secrets(self):
        self.create()
        self.send("POST", "/api/session", {"password": "my wrong guess"})
        self.send("GET", "/tiktok/callback/?code=SECRETCODE&state=wrong")
        self.jobs.recent.side_effect = KeyError("broken part")
        with mock.patch.object(server, "gpu_status"), mock.patch.object(server, "llm_models", return_value=[]), \
                mock.patch.object(server.studio_video, "_comfy_json", return_value={}):
            self.assertEqual(self.send("GET", "/api/overview").status_code, 500)
        self.assertIn("password was created", self.text("info"))
        self.assertIn("Wrong password.", self.text("warning"))
        self.assertIn("tiktok was not connected: This TikTok sign-in has expired", self.text("warning"))
        self.assertIn("Traceback", self.text("error"))
        self.assertIn("broken part", self.text("error"))
        everything = "".join(map(self.text, logs.LEVELS))
        for secret in (PASSWORD, "my wrong guess", "SECRETCODE"):
            self.assertNotIn(secret, everything)

    def test_a_line_break_cannot_fake_an_entry_and_quiet_requests_stay_out(self):
        self.create()
        logs.log.info("Job started: %s", "title\n2026-01-01 ERROR fake")
        self.assertIn("title 2026-01-01 ERROR fake", self.text("info"))
        self.jobs.get.return_value = {"id": "1"}
        self.send("GET", "/api/jobs/1")
        self.send("GET", "/api/library")
        self.assertNotIn("/api/jobs/1", self.text("info"))
        self.assertIn("GET /api/library 200", self.text("info"))

    def test_an_outage_of_the_database_is_logged_once(self):
        broken = mock.Mock()
        broken.find_one.side_effect = db.PyMongoError("mongodb://me:p4ss@host")
        with mock.patch.object(db, "_collection", lambda: broken):
            for _ in range(3):
                self.assertRaises(db.Unavailable, db.load, "switches")
        db.load("switches")
        self.assertEqual(self.text("warning").count("not reachable"), 1)
        self.assertNotIn("p4ss", self.text("warning"))
        self.assertIn("reachable again", self.text("info"))


if __name__ == "__main__":
    unittest.main()
