"""Schedule, topics, library and TikTok against a fake TikTok. Nothing leaves this computer."""
import copy
import hashlib
import json
import random
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import requests

import app
from studio import autopilot, db, library, switches, tiktok, youtube
from studio.common import write_json


class FakeJob:
    def __init__(self):
        self.data = {"title": ""}
        self.messages = []

    def update(self, message=None, progress=None, metrics=None):
        self.messages.append(message)


def answer(data, status=200):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(data).encode()
    return response


class FakeCollection(dict):
    """Just enough of a MongoDB collection for db.load and db.save."""

    def find_one(self, query):
        return copy.deepcopy(self.get(query["_id"]))

    def replace_one(self, query, data, upsert):
        self[query["_id"]] = copy.deepcopy(data)


class Folders(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.stored = FakeCollection()
        for target, name, value in ((library, "OUTPUT", self.root / "output"), (db, "_collection", lambda: self.stored),
                                    (tiktok, "POLL_SECONDS", 0), (youtube, "RETRY_SECONDS", 0)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def film(self, name="film-1", size=1000):
        folder = self.root / "output" / name
        folder.mkdir(parents=True)
        (folder / "video.mp4").write_bytes(b"v" * size)
        write_json(folder / "story.json", {"title": "Son qatar", "logline": "Bir gecə."})
        return folder


class ScheduleTests(Folders):
    settings = {**autopilot.DEFAULTS, "from_hour": 10, "to_hour": 12}

    def test_the_time_is_random_but_inside_the_window(self):
        now = datetime(2026, 12, 24, 8)
        times = {autopilot.next_time(self.settings, None, now) for _ in range(200)}
        self.assertGreater(len(times), 100)
        self.assertTrue(all(datetime(2026, 12, 24, 10) <= t < datetime(2026, 12, 24, 12) for t in times))

    def test_a_finished_window_or_a_finished_day_means_tomorrow(self):
        self.assertEqual(autopilot.next_time(self.settings, None, datetime(2026, 12, 24, 13)).day, 25)
        self.assertEqual(autopilot.next_time(self.settings, "2026-12-24", datetime(2026, 12, 24, 11)).day, 25)

    def test_exactly_one_film_a_day(self):
        switches.write({"autopilot": True})
        db.save("autopilot", {"settings": self.settings})
        now, runs = datetime(2026, 12, 24), []
        while now < datetime(2026, 12, 29):
            if autopilot.take_due(now):
                runs.append(now)
            now += timedelta(minutes=5)
        self.assertEqual([run.day for run in runs], [24, 25, 26, 27, 28])

    def test_days_when_the_computer_was_off_are_skipped(self):
        switches.write({"autopilot": True})
        db.save("autopilot", {"settings": self.settings, "next": "2026-12-20T11:00:00"})
        self.assertIsNone(autopilot.take_due(datetime(2026, 12, 24, 23)))
        self.assertEqual(autopilot.load()["next"][:10], "2026-12-25")

    def test_switched_off_never_runs(self):
        db.save("autopilot", {"settings": self.settings, "next": "2026-12-24T11:00:00"})
        self.assertIsNone(autopilot.take_due(datetime(2026, 12, 24, 11, 30)))

    def test_topics_already_used_are_refused(self):
        self.film()
        replies = [{"response": json.dumps({"title": title, "hashtags": ["#kino!", "bakı", "film"]})} for title in ("SON qatar", "Yeni yol")]
        with mock.patch.object(app, "_read_json", side_effect=replies):
            self.assertEqual(autopilot.think_of_topic("m", "az"), {"title": "Yeni yol", "hashtags": ["kino", "bakı", "film"]})

    def test_the_film_is_sent_only_when_asked(self):
        folder = self.film()
        (folder / "shot-01").mkdir()
        for on, sent in (((), []), (("tiktok_auto",), ["TikTok"]), (("youtube_auto",), ["YouTube"]), (("tiktok_auto", "youtube_auto"), ["TikTok", "YouTube"])):
            switches.write({name: name in on for name in switches.NAMES})
            submit = mock.Mock()
            with mock.patch.object(app, "require_video_generator"), mock.patch.object(autopilot.tasks, "story", return_value={"project": "film-1"}), \
                    mock.patch.object(autopilot, "think_of_topic", return_value={"title": "Son qatar", "hashtags": ["kino"]}):
                autopilot.make_film(FakeJob(), self.settings, submit)
            self.assertEqual([call.args[1].split()[2] for call in submit.call_args_list], sent)
        self.assertIn("#kino", library.films()[0]["caption"])
        self.assertFalse((folder / "shot-01").exists())


class TikTokTests(Folders):
    def connect(self, scope="user.info.basic,video.upload,video.publish", expires=9999):
        switches.write({"tiktok": True})
        db.save("tiktok", {"client_key": "key", "client_secret": "secret", "token": {
            "access_token": "old", "refresh_token": "r1", "scope": scope, "expires_at": time.time() + expires, "refresh_expires_at": time.time() + 9999}})

    def options(self, **changes):
        return {"mode": "direct", "privacy": "SELF_ONLY", "caption": "Salam", "comments": True, "duet": False, "stitch": False, **changes}

    def test_login_checks_state_and_uses_a_hex_challenge(self):
        tiktok.configure("key", "secret")
        query = {k: v[0] for k, v in parse_qs(urlsplit(tiktok.begin_login(True)).query).items()}
        with self.assertRaises(ValueError):
            tiktok.finish_login({"state": "wrong", "code": "c"})
        token = {"access_token": "a", "refresh_token": "r", "expires_in": 86400, "refresh_expires_in": 999999, "scope": "video.upload"}
        with mock.patch("requests.post", return_value=answer(token)) as post:
            tiktok.finish_login({"state": query["state"], "code": "c"})
        verifier = post.call_args.kwargs["data"]["code_verifier"]
        self.assertEqual(query["code_challenge"], hashlib.sha256(verifier.encode()).hexdigest())
        self.assertTrue(tiktok.status()["connected"])
        self.assertNotIn("secret", json.dumps(tiktok.status()))
        with self.assertRaises(ValueError):  # a sign-in link works once
            tiktok.finish_login({"state": query["state"], "code": "c"})

    def test_the_rotated_refresh_token_is_kept(self):
        self.connect(expires=0)
        fresh = {"access_token": "new", "refresh_token": "r2", "expires_in": 7200, "refresh_expires_in": 99999, "scope": "video.upload"}
        with mock.patch("requests.post", return_value=answer(fresh)):
            self.assertEqual(tiktok.access_token(), "new")
        self.assertEqual(db.load("tiktok")["token"]["refresh_token"], "r2")

    def test_an_error_with_status_200_disconnects_an_expired_login(self):
        self.connect(expires=0)
        with mock.patch("requests.post", return_value=answer({"error": "invalid_grant"})), self.assertRaisesRegex(RuntimeError, "Connect again"):
            tiktok.access_token()
        self.assertFalse(tiktok.status()["connected"])

    def test_chunks_cover_the_file_and_the_rest_joins_the_last_one(self):
        self.assertEqual(tiktok.chunks(50_000_000), [(0, 49_999_999)])
        parts = tiktok.chunks(50_000_123)
        self.assertEqual((len(parts), parts[-1]), (5, (40_000_000, 50_000_122)))
        self.assertTrue(all(a[1] + 1 == b[0] for a, b in zip(parts, parts[1:])))

    def publish(self, settings, statuses, put=201):
        calls = []

        def post(url, json=None, **_):
            calls.append((url.split("/publish/")[1].strip("/"), json))
            if "creator_info" in url:
                return answer({"data": {"privacy_level_options": ["SELF_ONLY"], "comment_disabled": False, "duet_disabled": True,
                                        "stitch_disabled": False, "max_video_post_duration_sec": 60}, "error": {"code": "ok"}})
            if "init" in url:
                return answer({"data": {"publish_id": "p1", "upload_url": "https://upload"}, "error": {"code": "ok"}})
            return answer({"data": statuses.pop(0), "error": {"code": "ok"}})

        with mock.patch("requests.post", side_effect=post), mock.patch("requests.put", return_value=answer({}, put)), \
                mock.patch.object(tiktok, "video_seconds", return_value=30):
            try:
                return tiktok.publish(FakeJob(), "film-1", settings), calls
            finally:
                self.posts = library.films()[0]["posts"]

    def test_direct_posts_are_labelled_as_ai_and_recorded(self):
        self.film(), self.connect()
        result, calls = self.publish(self.options(duet=True), [{"status": "PROCESSING_UPLOAD"}, {"status": "PUBLISH_COMPLETE"}])
        info = dict(calls)["video/init"]["post_info"]
        self.assertTrue(info["is_aigc"] and info["disable_duet"] and info["disable_stitch"])
        self.assertFalse(info["disable_comment"])
        self.assertEqual((result["status"], [p["status"] for p in self.posts]), ("posted", ["posted"]))

    def test_drafts_go_to_the_inbox(self):
        self.film(), self.connect("video.upload")
        result, calls = self.publish(self.options(mode="draft", privacy=""), [{"status": "SEND_TO_USER_INBOX"}])
        self.assertEqual(calls[0][0], "inbox/video/init")
        self.assertIn("inbox", result["status"])

    def test_refusals_are_recorded_and_not_retried(self):
        self.film(), self.connect()
        with self.assertRaisesRegex(RuntimeError, "did not accept"):
            self.publish(self.options(), [], put=500)
        self.assertEqual([p["status"] for p in self.posts], ["failed"])
        with self.assertRaisesRegex(RuntimeError, "audience"):
            self.publish(self.options(privacy="PUBLIC_TO_EVERYONE"), [])
        self.connect("video.upload")
        with self.assertRaisesRegex(ValueError, "permission"):
            tiktok.check_request(self.options())

    def test_a_network_problem_while_processing_is_waited_out(self):
        self.film(), self.connect()
        real, failures = tiktok._call, [RuntimeError("offline"), tiktok.TikTokError("internal_error", "x"), tiktok.TikTokError("502", "x")]

        def call(path, payload=None):
            if path == "status/fetch" and failures:
                raise failures.pop()
            return real(path, payload)
        with mock.patch.object(tiktok, "_call", side_effect=call):
            result, _ = self.publish(self.options(), [{"status": "PUBLISH_COMPLETE"}])
        self.assertEqual((result["status"], failures), ("posted", []))
        with self.assertRaisesRegex(RuntimeError, "frame rate"):
            self.publish(self.options(), [{"status": "FAILED", "fail_reason": "frame_rate_check_failed"}])

    def test_a_refused_permission_does_not_connect(self):
        tiktok.configure("key", "secret")
        for reply, reason in (({"access_token": "a", "refresh_token": "r", "scope": "user.info.basic"}, "permission"),
                              ({"error": "invalid_client"}, "does not know these app keys")):
            state = parse_qs(urlsplit(tiktok.begin_login(False)).query)["state"][0]
            with mock.patch("requests.post", return_value=answer(reply)), self.assertRaisesRegex((ValueError, RuntimeError), reason):
                tiktok.finish_login({"state": state, "code": "c"})
            self.assertFalse(tiktok.status()["connected"])
        state = parse_qs(urlsplit(tiktok.begin_login(False)).query)["state"][0]
        with self.assertRaisesRegex(ValueError, "Target users"):
            tiktok.finish_login({"state": state, "error": "access_denied"})

    def test_the_connection_test_names_the_account(self):
        self.connect("user.info.basic,video.upload")
        with mock.patch("requests.get", return_value=answer({"data": {"user": {"display_name": "Elçin"}}, "error": {"code": "ok"}})):
            self.assertIn("Elçin", tiktok.test())
        with mock.patch("requests.get", return_value=answer({"data": {}, "error": {"code": "access_token_invalid"}}, 401)), \
                self.assertRaisesRegex(RuntimeError, "Connect again"):
            tiktok.test()

    def test_text_is_measured_as_tiktok_does(self):
        self.connect()
        tiktok.check_request(self.options(caption="ə" * 2000))
        with self.assertRaisesRegex(ValueError, "too long"):
            tiktok.check_request(self.options(caption="😀" * 1200))

    def test_library_ids_cannot_leave_the_output_folder(self):
        self.film()
        for bad in ("..", "../film-1", "film-1/..", "", "speech"):
            with self.assertRaises(ValueError):
                library.delete(bad)


class YouTubeTests(Folders):
    settings = {"privacy": "public", "kids": "no", "caption": "Son <qatar>\n#kino #baki"}

    def connect(self, expires=9999):
        switches.write({"youtube": True})
        db.save("youtube", {"client_id": "id", "client_secret": "secret", "token": {
            "access_token": "a", "refresh_token": "r", "expires_at": time.time() + expires}})

    def test_login_checks_state_and_needs_the_upload_permission(self):
        with self.assertRaisesRegex(ValueError, "googleusercontent"):
            youtube.configure("GOCSPX-secret", "secret")
        youtube.configure("id.apps.googleusercontent.com", "secret")
        for scope, connected in (("openid", False), (youtube.SCOPE, True)):
            query = {k: v[0] for k, v in parse_qs(urlsplit(youtube.begin_login()).query).items()}
            with self.assertRaises(ValueError):
                youtube.finish_login({"state": "wrong", "code": "c"})
            with mock.patch("requests.post", return_value=answer({"access_token": "a", "refresh_token": "r", "expires_in": 3600, "scope": scope})):
                try:
                    youtube.finish_login({"state": query["state"], "code": "c"})
                except ValueError:
                    self.assertFalse(connected)
            self.assertEqual(youtube.status()["connected"], connected)
        self.assertNotIn("secret", json.dumps(youtube.status()))

    def test_a_refresh_keeps_the_old_refresh_token_and_an_expired_one_disconnects(self):
        self.connect(expires=0)
        with mock.patch("requests.post", return_value=answer({"access_token": "b", "expires_in": 3600})):
            self.assertEqual(youtube.access_token(), "b")
        self.assertEqual(db.load("youtube")["token"]["refresh_token"], "r")
        self.connect(expires=0)
        with mock.patch("requests.post", return_value=answer({"error": "invalid_grant"}, 400)), self.assertRaisesRegex(RuntimeError, "Connect again"):
            youtube.access_token()
        self.assertFalse(youtube.status()["connected"])

    def upload(self, drops=()):
        """A fake YouTube that stores what arrives; the numbered requests lose their connection."""
        folder, received, number = self.film(size=youtube.CHUNK * 2 + 77), bytearray(), [0]
        self.connect()
        start = answer({})
        start.headers["Location"] = "https://session"

        def put(url, data, headers, **_):
            self.assertEqual(headers["Authorization"], "Bearer a")
            number[0] += 1
            span, total = headers["Content-Range"][6:].split("/")
            if span != "*":
                self.assertEqual(int(span.split("-")[0]), len(received))
                received.extend(data)
            if number[0] in drops:
                raise requests.ConnectionError("https://session")
            if len(received) == int(total):
                return answer({"id": "abc", "status": {"privacyStatus": "public"}}, 201)
            more = answer({}, 308)
            if received:
                more.headers["Range"] = f"bytes=0-{len(received) - 1}"
            return more

        with mock.patch("requests.post", return_value=start) as post, mock.patch("requests.put", side_effect=put):
            result = youtube.publish(FakeJob(), "film-1", self.settings)
        self.assertEqual(bytes(received), (folder / "video.mp4").read_bytes())
        return result, post

    def test_upload_declares_ai_and_is_recorded(self):
        result, post = self.upload()
        body = post.call_args.kwargs["json"]
        self.assertTrue(body["status"]["containsSyntheticMedia"])
        self.assertFalse(body["status"]["selfDeclaredMadeForKids"])
        self.assertEqual((body["snippet"]["title"], body["snippet"]["tags"]), ("Son qatar", ["kino", "baki"]))
        self.assertNotIn("<", body["snippet"]["description"])
        self.assertEqual((result["url"], library.films()[0]["posts"][0]["status"]), ("https://youtu.be/abc", "posted"))

    def test_lost_connections_resume_without_sending_twice(self):
        self.upload(drops=(2, 3, 5))

    def test_an_expired_upload_and_a_busy_server(self):
        self.film(), self.connect()
        start, busy = answer({}), answer({}, 503)
        start.headers["Location"], busy.headers["Retry-After"] = "https://session", "7"
        with mock.patch("requests.post", return_value=start), mock.patch("requests.put", side_effect=[busy, answer({}, 404)]), \
                mock.patch("time.sleep") as sleep, self.assertRaisesRegex(RuntimeError, "took too long"):
            youtube.publish(FakeJob(), "film-1", self.settings)
        sleep.assert_called_once_with(7)
        self.assertEqual(library.films()[0]["posts"][0]["status"], "failed")

    def test_limits_of_text_and_tags(self):
        tags = youtube._tags(" ".join(f"#{letter * 90}" for letter in "abcdefgh") + " #" + "a" * 90)
        self.assertEqual(len(tags), 5)
        self.film(), self.connect()
        with mock.patch.object(youtube, "_start_session", return_value="s") as start, mock.patch.object(youtube, "_upload", return_value={"id": "x"}):
            youtube.publish(FakeJob(), "film-1", {**self.settings, "caption": "😀" * 2000})
        self.assertEqual(len(start.call_args.args[0]["snippet"]["description"]), 1250)

    def test_the_connection_test_sends_no_file(self):
        self.connect()
        start = answer({})
        start.headers["Location"] = "https://session"
        with mock.patch("requests.post", return_value=start) as post, mock.patch("requests.put") as put:
            self.assertIn("works", youtube.test())
        put.assert_not_called()
        self.assertEqual(post.call_args.kwargs["json"]["status"]["privacyStatus"], "private")
        off = answer({"error": {"message": "x", "errors": [{"reason": "accessNotConfigured"}]}}, 403)
        with mock.patch("requests.post", return_value=off), self.assertRaisesRegex(RuntimeError, "Switch on 'YouTube Data API v3'"):
            youtube.test()

    def test_refusals_are_explained(self):
        self.film(), self.connect()
        refused = answer({"error": {"message": "x", "errors": [{"reason": "youtubeSignupRequired"}]}}, 401)
        with mock.patch("requests.post", return_value=refused), self.assertRaisesRegex(RuntimeError, "no YouTube channel"):
            youtube.publish(FakeJob(), "film-1", self.settings)
        with self.assertRaisesRegex(ValueError, "kids"):
            youtube.check_request({**self.settings, "kids": ""})


class VerticalFilmTests(unittest.TestCase):
    def test_vertical_swaps_the_sides(self):
        story = {"title": "T", "characters": [{"appearance": "Red scarf."}]}
        size = app.build_video_workflow(story, {"visual": "Runs."}, 0, quality="fast", vertical=True)["vace"]["inputs"]
        self.assertEqual((size["width"], size["height"]), (368, 640))


if __name__ == "__main__":
    unittest.main()
