"""Every page of the panel in a real browser (Playwright), on a temporary copy of the studio with its own MongoDB.

Needs: pip install -r requirements-dev.txt, setup_database.ps1, FFmpeg and Microsoft Edge
(or set BROWSER_CHANNEL, for example to chrome).
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pymongo
import requests

from studio.common import ROOT

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:
    sync_playwright = None

MONGOD = ROOT / "mongodb" / "mongod.exe"
PASSWORD = "browser test password"
PAGES = {"dashboard": "Dashboard", "generator": "Video generator", "library": "Library", "autopilot": "Autopilot",
         "management": "Management", "training": "AI model training", "models": "Model versions", "jobs": "Jobs"}


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_for(port, process):
    for _ in range(150):
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            return
        except OSError:
            if process.poll() is not None:
                break
            time.sleep(0.1)
    raise RuntimeError("A test server did not start.")


@unittest.skipUnless(sync_playwright and MONGOD.is_file() and shutil.which("ffmpeg"), "needs Playwright, setup_database.ps1 and FFmpeg")
class Browser(unittest.TestCase):
    signed_in = True

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name) / "studio-copy"
        for name in ("studio", "web"):
            shutil.copytree(ROOT / name, cls.root / name, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(ROOT / "app.py", cls.root)
        cls.mongo_url, _ = cls.mongo("db")
        cls.settings = pymongo.MongoClient(cls.mongo_url)["local_ai_studio"]["settings"]
        cls.addClassCleanup(cls.settings.database.client.close)
        port = free_port()
        cls.url = f"http://127.0.0.1:{port}"
        cls.log = (cls.root / "server.log").open("w", encoding="utf-8")
        cls.addClassCleanup(cls.log.close)
        cls.run_process([sys.executable, str(ROOT / "tests" / "browser_server.py"), str(cls.root), str(port), cls.mongo_url], port, cls.log)
        if cls.signed_in:
            requests.post(f"{cls.url}/api/session/create", json={"password": PASSWORD}, headers={"X-Studio": "1"}, timeout=20).raise_for_status()
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.browser = playwright.chromium.launch(channel=os.environ.get("BROWSER_CHANNEL", "msedge"))
        cls.addClassCleanup(cls.browser.close)

    @classmethod
    def run_process(cls, command, port, log=subprocess.DEVNULL):
        process = subprocess.Popen(command, stdout=log, stderr=log, env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": ""})
        cls.addClassCleanup(process.wait)
        cls.addClassCleanup(process.kill)
        wait_for(port, process)
        return process

    @classmethod
    def mongo(cls, name):
        (cls.root / name).mkdir()
        port = free_port()
        return f"mongodb://127.0.0.1:{port}", cls.run_process(
            [str(MONGOD), "--dbpath", str(cls.root / name), "--port", str(port), "--bind_ip", "127.0.0.1"], port)

    def setUp(self):
        self.settings.delete_many({})
        shutil.rmtree(self.root / "output", ignore_errors=True)
        (self.root / "output").mkdir()
        (self.root / "sent.jsonl").unlink(missing_ok=True)
        context = self.browser.new_context(locale="en-US", viewport={"width": 1300, "height": 1000})
        self.addCleanup(context.close)
        context.set_default_timeout(15000)
        expect.set_options(timeout=15000)
        if self.signed_in:
            answer = context.request.post(f"{self.url}/api/session", data={"password": PASSWORD}, headers={"X-Studio": "1"})
            self.assertTrue(answer.ok)
        self.page = context.new_page()
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        # A refused request (4xx) is logged by the browser and is expected in some tests; anything else is a fault.
        self.page.on("console", lambda message: message.type == "error" and "Failed to load resource" not in message.text and self.errors.append(message.text))
        self.answer_dialogs = True
        self.dialogs = []
        self.login_answer = "code=c"

        def dialog(box):
            self.dialogs.append(box.message)
            box.accept() if self.answer_dialogs else box.dismiss()
        self.page.on("dialog", dialog)
        for address, name in (("https://www.tiktok.com/v2/auth/**", "tiktok"), ("https://accounts.google.com/**", "youtube")):
            self.page.route(address, lambda route, name=name: self.approve(route, name))

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def approve(self, route, name):
        """The user presses Allow on the page of TikTok or Google."""
        self.login = {key: value[0] for key, value in parse_qs(urlsplit(route.request.url).query).items()}
        target = f"{self.login['redirect_uri']}?{self.login_answer}&state={self.login['state']}"
        route.fulfill(content_type="text/html", body=f"<script>location.href={json.dumps(target)}</script>")

    # -- helpers ---------------------------------------------------------------
    def open(self, name):
        self.page.goto(f"{self.url}/#{name}")
        self.page.reload()  # goto with only a new #hash does not load the page again
        section = self.page.locator(f"[data-page={name}]:visible")
        expect(section.locator("h1")).to_have_text(PAGES[name])
        expect(self.page.locator("#services")).to_contain_text("Ollama online")
        return section

    def banner(self, text):
        expect(self.page.locator("#banner")).to_contain_text(text)

    def film(self, name="film-1", title="Son qatar"):
        folder = self.root / "output" / name
        folder.mkdir(parents=True)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=red:size=90x160:duration=1", "-pix_fmt", "yuv420p", str(folder / "video.mp4")], check=True)
        (folder / "story.json").write_text(json.dumps({"title": title, "logline": "Bir gecə."}), encoding="utf-8")
        return folder

    def switch(self, title):
        return self.page.get_by_role("switch", name=title, exact=True)

    def feature(self, title):
        return self.page.locator(".feature").filter(has=self.switch(title))

    def connect(self, name, direct=False):
        form = self.page.locator(f"#{name}-form")
        form.locator("input").first.fill("MYKEY.apps.googleusercontent.com")
        form.get_by_label("Client secret").fill("MYSECRET")
        if direct:
            form.get_by_label("Also ask for direct posting").check()
        form.get_by_role("button", name="Save keys").click()
        expect(self.page.locator(f"#{name}-state")).to_have_text("Keys saved, not connected yet.")
        if direct:
            form.get_by_label("Also ask for direct posting").check()
        form.get_by_role("button", name="Connect", exact=True).click()
        expect(self.page.locator(f"#{name}-state")).to_contain_text("Connected.")
        self.assertTrue(self.page.url.endswith("/#management"))

    def turn_on(self, title):
        self.switch(title).click()
        expect(self.feature(title)).to_contain_text("On and ready")

    def sent(self):
        file = self.root / "sent.jsonl"
        return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()] if file.is_file() else []


class PageTests(Browser):
    def test_every_page_opens_from_the_menu(self):
        self.open("dashboard")
        for name, heading in PAGES.items():
            self.page.locator(f"#nav a[href='#{name}']").click()
            expect(self.page.locator("h1:visible")).to_have_text(heading)
            expect(self.page.locator("#nav a.on")).to_have_attribute("href", f"#{name}")
        for service in ("Ollama online", "ComfyUI online", "MongoDB online"):
            expect(self.page.locator("#services")).to_contain_text(service)

    def test_no_page_is_wider_than_a_phone(self):
        self.film(title="Çoxuzunbirbaşlıq" * 4)
        self.page.set_viewport_size({"width": 390, "height": 800})
        for name in PAGES:
            with self.subTest(page=name):
                self.open(name)
                self.page.wait_for_timeout(200)
                self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), 390)

    def test_other_websites_cannot_use_the_api(self):
        request = self.page.request
        self.assertEqual(request.post(f"{self.url}/api/management/switch", data={"name": "tiktok", "on": True}).status, 403)
        self.assertEqual(request.get(f"{self.url}/api/overview", headers={"Host": "evil.example"}).status, 403)
        self.assertEqual(request.get(f"{self.url}/files/../data/database.json").status, 404)
        self.assertEqual(request.get(f"{self.url}/files/..%2f..%2fapp.py").status, 404)
        self.assertEqual(request.get(f"{self.url}/api/tiktok/callback/?code=c&state=wrong").status, 404)


class GeneratorTests(Browser):
    def test_a_story_film_from_topic_to_video(self):
        page = self.open("generator")
        page.get_by_role("button", name="Suggest a topic").click()
        expect(page.get_by_label("Story title")).to_have_value(re.compile("Gizli yol"))
        page.get_by_label("Story title").fill("Sübh vaxtı")
        form = page.locator("#story-form")
        form.get_by_label("Vertical").check()
        form.get_by_label("captions").check()
        form.get_by_label("Shots").select_option("9")
        page.get_by_role("button", name="Create film").click()
        expect(page.locator("#output h2")).to_have_text("Sübh vaxtı")
        self.page.wait_for_function("document.querySelector('#output video').readyState >= 1")
        story = json.loads(next((self.root / "output").glob("subh*/story.json")).read_text(encoding="utf-8"))["options"]
        self.assertEqual((story["vertical"], story["captions"], story["shots"], story["language"]), (True, True, 9, "az"))
        self.open("library")
        expect(self.page.locator("#films")).to_contain_text("Sübh vaxtı")

    def test_a_clip_and_a_voice_line(self):
        page = self.open("generator")
        page.get_by_role("button", name="Single clip").click()
        page.get_by_label("Describe the scene").fill("A man runs")
        page.get_by_role("button", name="Film clip").click()
        expect(page.locator("#output h2")).to_have_text("A man runs")
        page.get_by_role("button", name="New voice line").click()
        page.get_by_label("Text in Azerbaijani").fill("Salam!")
        page.get_by_role("button", name="Generate voice").click()
        expect(page.locator("#output audio")).to_be_visible()

    def test_failed_and_cancelled_jobs_are_shown(self):
        page = self.open("generator")
        page.get_by_label("Story title").fill("fail please")
        page.get_by_role("button", name="Create film").click()
        expect(page.locator("#output p.error")).to_have_text("The model ran out of memory.")
        page.get_by_label("Story title").fill("slow film")
        page.get_by_role("button", name="Create film").click()
        expect(page.locator("#output .badge")).to_have_text("running")
        page.locator("#output").get_by_role("button", name="Cancel").click()
        expect(page.locator("#output .badge")).to_have_text("cancelled")
        jobs = self.open("jobs")
        card = jobs.locator(".panel").filter(has_text="fail please").first
        card.get_by_role("button", name="Show log").click()
        expect(card.locator("pre")).to_contain_text("Writing the story")


class LibraryTests(Browser):
    def test_text_is_kept_and_a_film_can_be_deleted(self):
        folder = self.film(title="<img src=x onerror=alert(1)>")
        page = self.open("library")
        expect(page.locator(".film h2")).to_have_text("<img src=x onerror=alert(1)>")
        self.assertEqual(self.dialogs, [])
        page.get_by_label("Post text").fill("Yeni mətn #kino")
        page.get_by_role("button", name="Save text").click()
        expect(page.get_by_role("button", name="Saved")).to_be_visible()
        page = self.open("library")
        expect(page.get_by_label("Post text")).to_have_value("Yeni mətn #kino")
        self.answer_dialogs = False
        page.get_by_role("button", name="Delete").click()
        self.assertTrue(folder.exists())
        self.answer_dialogs = True
        page.get_by_role("button", name="Delete").click()
        expect(page.locator(".film")).to_have_count(0)
        self.assertFalse(folder.exists())

    def test_sending_is_refused_while_switched_off(self):
        self.film()
        page = self.open("library")
        for name in ("TikTok", "YouTube"):
            page.get_by_role("button", name=f"Send to {name}").click()
            self.banner(f"{name} is switched off")
        self.assertEqual(self.sent(), [])


class ManagementTests(Browser):
    def test_everything_is_off_and_says_what_it_needs(self):
        self.open("management")
        switches = self.page.get_by_role("switch")
        expect(switches).to_have_count(8)
        for box in self.page.locator("#switches").get_by_role("switch").all():
            expect(box).not_to_be_checked()
        self.switch("TikTok").click()
        self.banner("Enter your TikTok app keys")
        expect(self.switch("TikTok")).not_to_be_checked()

    def test_tiktok_from_keys_to_draft_and_direct_post(self):
        self.film()
        self.open("management")
        self.connect("tiktok", direct=True)
        self.assertIn("video.publish", self.login["scope"])
        self.turn_on("TikTok")
        page = self.open("library")
        page.get_by_label("Post text").fill("Salam #kino")
        page.get_by_role("button", name="Send to TikTok").click()
        page.get_by_role("button", name="As a draft").click()
        page.get_by_role("button", name="Send draft").click()
        expect(page.locator(".film .good")).to_have_count(1)
        page.get_by_role("button", name="Send to TikTok").click()
        page.get_by_role("button", name="Post directly").click()
        expect(page.get_by_label("Who can see it")).to_have_value("")  # TikTok forbids a preselected audience
        expect(page.get_by_label("Allow comments")).not_to_be_checked()
        expect(page.get_by_label("Allow Duet")).to_be_disabled()
        page.get_by_label("Who can see it").select_option("SELF_ONLY")
        page.get_by_role("button", name="Post now").click()
        expect(page.locator(".film .good")).to_have_count(2)
        self.assertIn("already sent", self.dialogs[-1])
        info = [entry["data"]["post_info"] for entry in self.sent() if entry["what"] == "video/init"]
        self.assertEqual([(i["title"], i["privacy_level"], i["is_aigc"], i["disable_comment"]) for i in info], [("Salam #kino", "SELF_ONLY", True, True)])

    def test_youtube_from_keys_to_upload_and_disconnect(self):
        self.film()
        self.open("management")
        self.connect("youtube")
        self.turn_on("YouTube")
        page = self.open("library")
        page.get_by_role("button", name="Send to YouTube").click()
        page.get_by_role("button", name="Upload", exact=True).click()  # the required choices are empty, so nothing is sent
        self.assertEqual(self.sent(), [])
        page.get_by_label("Who can see it").select_option("private")
        page.get_by_label("Made for kids?").select_option("no")
        page.get_by_role("button", name="Upload", exact=True).click()
        expect(page.get_by_role("link", name="Open")).to_have_attribute("href", "https://youtu.be/abc123")
        self.assertTrue(self.sent()[0]["data"]["status"]["containsSyntheticMedia"])

        self.open("management")
        self.page.locator("#youtube-form").get_by_role("button", name="Disconnect").click()
        expect(self.page.locator("#youtube-state")).to_have_text("Keys saved, not connected yet.")
        expect(self.switch("YouTube")).not_to_be_checked()
        self.page.locator("#youtube-form").get_by_role("button", name="Remove keys").click()
        expect(self.page.locator("#youtube-state")).to_have_text("No keys saved.")

    def test_a_refused_login_is_explained_and_can_be_repeated(self):
        self.open("management")
        for name, title, reason in (("tiktok", "TikTok", "Target users"), ("youtube", "YouTube", "test user")):
            form = self.page.locator(f"#{name}-form")
            form.locator("input").first.fill("MYKEY.apps.googleusercontent.com")
            form.get_by_label("Client secret").fill("MYSECRET")
            form.get_by_role("button", name="Save keys").click()
            state = self.page.locator(f"#{name}-state")
            expect(state).to_have_text("Keys saved, not connected yet.")
            expect(form.get_by_role("button", name="Test connection")).to_be_hidden()
            self.login_answer = "error=access_denied"
            form.get_by_role("button", name="Connect", exact=True).click()
            self.banner(reason)
            expect(state).to_have_text("Keys saved, not connected yet.")
            self.login_answer = "code=c"
            form.get_by_role("button", name="Connect", exact=True).click()
            expect(state).to_contain_text("Connected.")
            form.get_by_role("button", name="Test connection").click()
            expect(state).to_contain_text(f"{title} works")
        self.assertEqual([entry["what"] for entry in self.sent()], ["upload"])  # only the start, no file

    def test_typed_keys_survive_switching_something(self):
        self.open("management")
        self.connect("tiktok")
        form = self.page.locator("#youtube-form")
        form.get_by_label("Client ID").fill("typing")
        form.get_by_label("Client secret").fill("secret")
        self.turn_on("TikTok")
        expect(form.get_by_label("Client ID")).to_have_value("typing")
        expect(form.get_by_label("Client secret")).to_have_value("secret")

    def test_secrets_never_reach_the_page_or_the_database_in_clear(self):
        self.open("management")
        self.connect("tiktok")
        self.connect("youtube")
        expect(self.page.locator("#tiktok-form").get_by_label("Client secret")).to_have_value("")
        seen = str(list(self.settings.find())) + (self.root / "server.log").read_text(encoding="utf-8")
        seen += "".join(file.read_text(encoding="utf-8") for file in (self.root / "logs").glob("*.log"))
        for path in ("management", "autopilot", "overview"):
            seen += self.page.request.get(f"{self.url}/api/{path}").text()
        for secret in ("MYSECRET", "TOKENVALUE", "REFRESHVALUE"):
            self.assertNotIn(secret, seen)

    def test_log_switches_decide_what_is_written(self):
        self.open("management")
        text = lambda name: (self.root / "logs" / f"{name}.log").read_text(encoding="utf-8")
        for title in ("Info", "Warnings", "Errors"):
            expect(self.switch(title)).to_be_checked()
        self.switch("Warnings").click()
        expect(self.feature("Warnings")).to_contain_text("Off")
        before = text("warning")
        self.page.request.get(f"{self.url}/files/missing-1")
        self.assertEqual(text("warning"), before)
        self.page.reload()
        expect(self.switch("Warnings")).not_to_be_checked()
        self.switch("Warnings").click()
        expect(self.feature("Warnings")).to_contain_text("On")
        self.page.request.get(f"{self.url}/files/missing-2")
        self.assertIn("GET /files/missing-2 404", text("warning"))
        self.assertNotIn("missing-1", text("warning"))
        self.assertIn("The admin signed in", text("info"))

    def test_another_database_and_a_lost_one(self):
        self.open("management")
        form = self.page.locator("#database-form")
        state = self.page.locator("#database-state")
        self.connect("tiktok")
        self.turn_on("TikTok")
        form.get_by_label("Address of another MongoDB").fill("http://example.com")
        form.get_by_role("button").click()
        self.banner("must start with mongodb://")
        url, process = self.mongo("db2")
        form.get_by_label("Address of another MongoDB").fill(url)
        form.get_by_role("button").click()
        expect(state).to_contain_text(url)
        expect(self.switch("TikTok")).to_be_checked()  # the settings came along
        process.kill()
        process.wait()
        self.page.reload()
        expect(state).to_contain_text("not reachable")
        expect(self.page.locator("#services")).to_contain_text("MongoDB offline")
        form.get_by_role("button").click()
        expect(state).to_have_text("Online: on this computer")
        expect(self.switch("TikTok")).to_be_checked()


class AutopilotTests(Browser):
    def test_settings_survive_and_the_plan_follows_the_switch(self):
        page = self.open("autopilot")
        expect(page.locator("#autopilot-next")).to_contain_text("switched off")
        page.get_by_label("Theme").fill("Dəniz")
        page.get_by_label("Start before").fill("24")
        page.get_by_label("Start after").fill("0")
        page.get_by_role("button", name="Save").click()
        self.open("management")
        self.turn_on("Daily film")
        page = self.open("autopilot")
        expect(page.locator("#autopilot-next")).to_contain_text("Next film starts")
        expect(page.get_by_label("Theme")).to_have_value("Dəniz")
        page.get_by_label("Start after").fill("23")
        page.get_by_label("Start before").fill("5")
        page.get_by_role("button", name="Save").click()
        self.banner("must end after it starts")
        self.open("management")
        self.switch("Daily film").click()
        expect(self.feature("Daily film")).to_contain_text("Off, ready")
        self.open("dashboard")
        expect(self.page.locator(".card").filter(has_text="Next daily film")).to_contain_text("off")

    def test_the_form_is_locked_until_the_saved_settings_are_in(self):
        waiting = []
        self.page.route("**/api/autopilot", lambda route: waiting.append(route))
        page = self.open("autopilot")
        expect(page.get_by_role("button", name="Save")).to_be_disabled()
        expect(page.get_by_label("Theme")).to_be_disabled()
        waiting[0].continue_()
        expect(page.get_by_role("button", name="Save")).to_be_enabled()

    def test_make_one_now_only_sends_where_switched_on(self):
        self.open("management")
        self.connect("youtube")
        self.connect("tiktok")
        self.turn_on("YouTube")
        self.turn_on("TikTok")
        self.switch("Upload every daily film to YouTube").click()
        self.banner("made for kids")
        page = self.open("autopilot")
        page.get_by_label("Made for kids?").select_option("no")
        page.get_by_role("button", name="Save").click()
        self.page.wait_for_timeout(500)
        self.open("management")
        self.turn_on("Upload every daily film to YouTube")
        page = self.open("autopilot")
        expect(page.locator("#autopilot-sends")).to_contain_text("sent to YouTube as chosen")
        page.get_by_role("button", name="Make one now").click()
        expect(self.page.locator("#output h2")).to_contain_text("Gizli yol")
        self.assertIn("upload it to YouTube (private)", self.dialogs[-1])
        self.open("library")
        expect(self.page.get_by_role("link", name="Open")).to_be_visible()
        expect(self.page.get_by_label("Post text")).to_have_value(re.compile("#kino #bakı"))
        self.assertEqual({entry["platform"] for entry in self.sent()}, {"youtube"})


class TrainingTests(Browser):
    def test_from_recording_to_voice_version(self):
        page = self.open("training")
        page.locator("#dataset-form").get_by_label("New dataset").fill("Mənim səsim")
        page.get_by_role("button", name="Create").click()
        expect(page.locator("#dataset-tools")).to_be_visible()
        page.locator("#files").set_input_files([{"name": "notes.txt", "mimeType": "text/plain", "buffer": b"x"}])
        expect(page.locator("#upload-status")).to_contain_text("Unsupported file type")
        page.locator("#files").set_input_files([{"name": "səs 1.wav", "mimeType": "audio/wav", "buffer": b"RIFF" * 100}])
        expect(page.locator("#upload-status")).to_contain_text("Uploaded.")
        page.get_by_role("button", name="Cut and transcribe").click()
        expect(page.locator(".item")).to_have_count(2)
        page.locator(".item textarea").first.fill("Salam, dünya!")
        page.locator(".item input").last.uncheck()
        page.get_by_role("button", name="Save corrections").click()
        expect(page.locator("#dataset-info")).to_contain_text("1 of 2 clips selected")
        page = self.open("training")
        expect(page.locator(".item textarea").first).to_have_value("Salam, dünya!")

        page.get_by_label("Voice name").fill("narrator")
        page.get_by_role("button", name="Start voice training").click()
        expect(page.locator("#train-job .badge")).to_have_text("done")
        page = self.open("models")
        expect(page.locator("#models-audios")).to_contain_text("narrator")
        expect(page.locator("#models-audios")).to_contain_text("score 0.8")
        self.open("generator")
        expect(self.page.locator("#story-form [name=voice]")).to_contain_text("narrator v001")
        page = self.open("models")
        page.get_by_role("button", name="Delete version").click()
        expect(page.locator("#models-audios")).to_contain_text("Nothing trained yet.")
        page = self.open("training")
        page.get_by_role("button", name="Delete this dataset").click()
        expect(page.locator("#dataset-tools")).to_be_hidden()

    def test_video_tab_has_its_own_datasets(self):
        page = self.open("training")
        page.get_by_role("button", name="Video training", exact=True).click()
        expect(page.get_by_role("button", name="Start video training")).to_be_visible()
        expect(page.get_by_role("button", name="Start voice training")).to_be_hidden()
        page.get_by_label("Style name").fill("look")
        page.get_by_role("button", name="Start video training").click()
        self.banner("Create a dataset")


class SignInTests(Browser):
    signed_in = False

    def sign_in(self, password):
        self.page.get_by_label("Password", exact=True).fill(password)
        self.page.get_by_role("button", name="Sign in").click()

    def test_create_the_password_sign_out_and_change_it(self):
        page = self.page
        page.set_viewport_size({"width": 390, "height": 800})
        page.goto(f"{self.url}/#management")
        expect(page.get_by_role("heading", name="Create the admin password")).to_be_visible()
        self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), 390)
        page.get_by_label("Password", exact=True).fill(PASSWORD)
        page.get_by_label("Repeat the password").fill("something else")
        page.get_by_role("button").click()
        expect(page.locator("#problem")).to_have_text("The two passwords are different.")
        page.get_by_label("Repeat the password").fill(PASSWORD)
        page.get_by_role("button").click()
        expect(page.locator("h1:visible")).to_have_text("Management")  # the page that was asked for

        form = page.locator("#password-form")
        form.get_by_label("Current password").fill("wrong password")
        form.get_by_label("New password", exact=True).fill("a newer password")
        form.get_by_label("Repeat the new password").fill("a newer password")
        form.get_by_role("button").click()
        self.banner("Wrong password.")
        form.get_by_label("Current password").fill(PASSWORD)
        form.get_by_role("button").click()
        expect(page.locator("#password-state")).to_have_text("Password changed.")

        page.get_by_role("button", name="Sign out").click()
        expect(page.get_by_role("heading", name="Sign in")).to_be_visible()
        self.assertEqual(page.request.get(f"{self.url}/api/management").status, 401)
        self.sign_in(PASSWORD)
        expect(page.locator("#problem")).to_have_text("Wrong password.")
        self.sign_in("a newer password")
        expect(page.locator("h1:visible")).to_have_text("Management")
        # A sign-in that ends elsewhere brings an open page back to the sign-in form.
        page.request.delete(f"{self.url}/api/session", headers={"X-Studio": "1"})
        expect(page.get_by_role("heading", name="Sign in")).to_be_visible()

    def test_signing_in_at_localhost_moves_to_the_address_the_channels_use(self):
        self.page.goto(f"{self.url.replace('127.0.0.1', 'localhost')}/#library")
        expect(self.page.locator("#login")).to_be_visible()
        self.assertEqual(self.page.url, f"{self.url}/#library")


del Browser  # only its subclasses hold tests

if __name__ == "__main__":
    unittest.main()
