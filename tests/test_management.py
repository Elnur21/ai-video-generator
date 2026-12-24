"""Switches, encrypted credentials and the choice of database, partly against a real temporary MongoDB."""
import json
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import app
from studio import autopilot, db, management, switches, tiktok, youtube
from studio.common import ROOT
from tests.test_autopilot import FakeJob, Folders

MONGOD = ROOT / "mongodb" / "mongod.exe"


class SwitchTests(Folders):
    def setUp(self):
        super().setUp()
        for name, value in (("require_video_generator", None), ("installed_models", ["writer"])):
            patcher = mock.patch.object(app, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def connect(self, name):
        if name == "tiktok":
            token = {"access_token": "TOK", "refresh_token": "REF", "scope": "video.upload", "expires_at": time.time() + 9999, "refresh_expires_at": time.time() + 9999}
            db.save("tiktok", {"client_key": "key", "client_secret": "SEC", "token": token})
        else:
            db.save("youtube", {"client_id": "id", "client_secret": "SEC", "token": {"access_token": "TOK", "refresh_token": "REF", "expires_at": time.time() + 9999}})

    def test_everything_is_off_by_default_and_refuses_until_ready(self):
        self.assertEqual(set(switches.states().values()), {False})
        for name in switches.NAMES:
            with self.assertRaises(ValueError):
                management.turn(name, True)
        self.assertEqual(set(switches.states().values()), {False})

    def test_the_daily_film_is_planned_only_while_on(self):
        autopilot.save({**autopilot.DEFAULTS, "model": "writer"})
        self.assertIsNone(autopilot.load()["next"])
        management.turn("autopilot", True)
        self.assertTrue(autopilot.load()["next"])
        planned = autopilot.load()["next"]
        self.assertEqual(autopilot.save({**autopilot.DEFAULTS, "model": "writer", "theme": "x"})["next"], planned)
        management.turn("autopilot", False)
        self.assertIsNone(autopilot.load()["next"])

    def test_the_daily_film_reports_a_missing_video_generator(self):
        autopilot.save({**autopilot.DEFAULTS, "model": "writer"})
        with mock.patch.object(app, "require_video_generator", side_effect=RuntimeError("ComfyUI is offline")), self.assertRaisesRegex(ValueError, "offline"):
            management.turn("autopilot", True)

    def test_a_channel_works_when_on_and_refuses_when_off(self):
        for name, channel, settings in (("tiktok", tiktok, {"mode": "draft", "privacy": ""}), ("youtube", youtube, {"privacy": "private", "kids": "no"})):
            self.connect(name)
            with self.assertRaisesRegex(ValueError, "switched off"):
                channel.publish(FakeJob(), "film-1", settings)
            management.turn(name, True)
            channel.check_request(settings)

    def test_automatic_sending_follows_its_channel(self):
        self.connect("youtube")
        with self.assertRaisesRegex(ValueError, "Switch on YouTube"):
            management.turn("youtube_auto", True)
        management.turn("youtube", True)
        with self.assertRaisesRegex(ValueError, "kids"):
            management.turn("youtube_auto", True)
        autopilot.save({**autopilot.DEFAULTS, "model": "writer", "kids": "no"})
        management.turn("youtube_auto", True)
        management.turn("youtube", False)
        self.assertFalse(switches.on("youtube_auto"))

    def test_new_keys_end_the_connection_and_switch_off(self):
        self.connect("tiktok")
        management.turn("tiktok", True)
        tiktok.configure("key", "")  # unchanged
        management.switch_off_if_disconnected("tiktok")
        self.assertTrue(switches.on("tiktok"))
        tiktok.configure("other", "SEC2")
        management.switch_off_if_disconnected("tiktok")
        self.assertFalse(switches.on("tiktok"))

    def test_an_expired_connection_is_reported(self):
        self.connect("youtube")
        management.turn("youtube", True)
        db.save("youtube", {"client_id": "id", "client_secret": "SEC"})
        with mock.patch.object(db, "status", return_value={"online": True}):
            page = management.page()
        self.assertTrue(page["switches"]["youtube"]["on"] and "Connect" in page["switches"]["youtube"]["problem"])

    def test_secrets_are_encrypted_and_never_on_the_page(self):
        self.connect("tiktok"), self.connect("youtube")
        with mock.patch.object(db, "status", return_value={"online": True}):
            shown = json.dumps(management.page())
        for secret in ("SEC", "TOK", "REF"):
            self.assertNotIn(f'"{secret}"', json.dumps(self.stored) + shown)
        self.assertEqual(db.load("tiktok")["token"]["access_token"], "TOK")
        self.stored["tiktok"]["client_secret"] = "bG9ja2VkIGVsc2V3aGVyZQ=="  # from another computer
        self.assertFalse(tiktok.status()["configured"])


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@unittest.skipUnless(MONGOD.is_file(), "run setup_database.ps1 first")
class RealDatabaseTests(unittest.TestCase):
    def server(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        port = free_port()
        process = subprocess.Popen([str(MONGOD), "--dbpath", folder.name, "--port", str(port), "--bind_ip", "127.0.0.1"], stdout=subprocess.DEVNULL)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 1).close()
                break
            except OSError:
                time.sleep(0.2)
        return process, f"mongodb://127.0.0.1:{port}"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.process, self.url = self.server()
        for name, value in (("LOCAL_URL", self.url), ("URL_FILE", Path(folder.name) / "database.json"), ("_opened", None)):
            patcher = mock.patch.object(db, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(lambda: db._opened and db._opened[1].close())

    def test_save_move_and_lose_the_database(self):
        db.save("tiktok", {"client_key": "key", "client_secret": "SEC"})
        switches.write({"tiktok": True})
        self.assertEqual(db.load("tiktok"), {"client_key": "key", "client_secret": "SEC"})
        with self.assertRaisesRegex(ValueError, "Nothing was changed"):
            db.use(f"mongodb://127.0.0.1:{free_port()}/?serverSelectionTimeoutMS=300")
        with self.assertRaises(ValueError):
            db.use("http://example.com")

        _, second = self.server()
        db.use(second)  # empty, so it receives the settings
        self.assertFalse(db.status()["local"])
        self.assertTrue(switches.on("tiktok"))
        self.assertEqual(db.load("tiktok")["client_secret"], "SEC")
        self.assertNotIn(second, db.URL_FILE.read_text())
        switches.write({"tiktok": False})
        db.use("")  # back to the first one, which keeps its own state
        self.assertTrue(db.status()["local"] and switches.on("tiktok"))

        self.process.kill()
        self.process.wait()
        with self.assertRaises(db.Unavailable):
            db.load("tiktok")
        self.assertEqual((db.status()["online"], management.page()["switches"]), (False, None))

    def test_the_password_is_not_shown(self):
        with mock.patch.object(db, "_url", return_value="mongodb://me:p4ss@host/?x=1"), mock.patch.object(db, "_ask"):
            self.assertEqual(db.status()["address"], "mongodb://***@host/")


if __name__ == "__main__":
    unittest.main()
