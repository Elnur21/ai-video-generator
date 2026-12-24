"""Runs a temporary copy of the studio for test_browser.py. Only the outside world is fake: AI models, TikTok and Google.

Usage: browser_server.py <copy of the project> <port> <mongodb address>
"""
import json
import sys
import time
import wave
from pathlib import Path

ROOT, PORT, MONGO = Path(sys.argv[1]).resolve(), int(sys.argv[2]), sys.argv[3]
sys.path[0] = str(ROOT)  # never the real project

import requests

import app
from studio import db, jobs, registry, server, tiktok, youtube
from studio.common import BASE, ffmpeg, read_json, slugify, write_json

assert Path(app.__file__).resolve().parent == ROOT, "the tests must not run on the real project"
db.LOCAL_URL = MONGO
for name, channel in (("tiktok", tiktok), ("youtube", youtube)):
    channel.REDIRECT_URI = f"http://127.0.0.1:{PORT}/{name}/callback/"
tiktok.POLL_SECONDS = 0


# --- local AI -----------------------------------------------------------------

def picture(target: Path, *options: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=180x320:rate=16:duration=1", *options, str(target))


def sound(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as handle:
        handle.setparams((1, 2, 16000, 0, "NONE", ""))
        handle.writeframes(b"\0\0" * 16000)


def create_project(title, model, language, shots, progress, **options):
    progress("Writing the story...", 0.1)
    if "fail" in title:
        raise RuntimeError("The model ran out of memory.")
    while "slow" in title:
        progress("Filming...")
        time.sleep(0.05)
    folder = ROOT / "output" / f"{slugify(title)}-{time.time_ns()}"
    picture(folder / "video.mp4", "-c:v", "libx264", "-pix_fmt", "yuv420p")
    story = {"title": title, "logline": "Bir gecə hər şey dəyişir.", "options": {**options, "voice_dir": None, "shots": shots, "language": language}}
    write_json(folder / "story.json", story)
    (folder / "story.md").write_text(title, encoding="utf-8")
    return folder.name, story


def worker(job, script, *arguments):
    job.update(f"Running {script}", 0.5)
    if script == "prepare.py":
        folder = Path(arguments[0])
        for name in ("clip-1", "clip-2"):
            sound(folder / "clips" / f"{name}.wav")
        source = next((folder / "raw").iterdir()).name
        write_json(folder / "items.json", [{"id": name, "source": source, "seconds": 1.0, "text": "salam dunya", "use": True, "understood": name == "clip-1"}
                                           for name in ("clip-1", "clip-2")])
        return
    config = read_json(Path(arguments[0]))
    sound(job.folder / "version" / "samples" / "sample-1.wav")
    version = registry.publish("audios", config["name"], job.folder / "version", {
        "steps": config["steps"], "previous_score": 0.5, "metrics": {"score": 0.8, "cer": 0.1, "similarity": 0.9, "realtime_factor": 0.2}})
    job.update("Finished.", metrics={"version": version})


topics = iter(range(1000))
app.require_video_generator = lambda: None
app.missing_model_files = lambda: []
app.installed_models = lambda: ["gemma4:latest", "qwen3.5:4b"]
app._comfy_json = lambda *_, **__: {}
app._read_json = lambda *_, **__: {"response": json.dumps({"title": f"Gizli yol {next(topics)}", "hashtags": ["kino", "bakı"]})}
app.create_project = create_project
app._generate_frames = lambda workflow, what, folder: picture(folder / "%04d.png")
app.synthesize_voice = lambda text, target, *_: sound(target)
jobs.Job.worker = worker
for file in ("whisper-turbo/model.bin", "whisper-large-v3/model.bin", "speaker-encoder/pytorch_model.bin",
             "mms-discriminator/full_models/azj-script_latin/D_100000.pth"):
    (BASE / file).parent.mkdir(parents=True, exist_ok=True)
    (BASE / file).touch()


# --- TikTok and Google --------------------------------------------------------

def answer(data, status=200, **headers):
    response = requests.Response()
    response.status_code, response._content = status, json.dumps(data).encode()
    response.headers.update(headers)
    return response


def record(platform, what, data):
    with (ROOT / "sent.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps({"platform": platform, "what": what, "data": data}) + "\n")


def post(url, json=None, data=None, **_):
    if url.startswith(youtube.UPLOAD_URL):
        record("youtube", "upload", json)
        return answer({}, Location="https://upload.test/youtube")
    if url.startswith(youtube.OAUTH):
        return answer({"access_token": "TOKENVALUE", "refresh_token": "REFRESHVALUE", "expires_in": 3600, "scope": youtube.SCOPE})
    if "/oauth/" in url:
        return answer({"access_token": "TOKENVALUE", "refresh_token": "REFRESHVALUE", "expires_in": 86400,
                       "refresh_expires_in": 999999, "scope": "user.info.basic,video.upload,video.publish"})
    path = url.split("/publish/")[1].strip("/")
    record("tiktok", path, json)
    return answer({"error": {"code": "ok"}, "data": {
        "creator_info/query": {"creator_username": "test_account", "creator_nickname": "Test", "privacy_level_options": ["SELF_ONLY"],
                               "comment_disabled": False, "duet_disabled": True, "stitch_disabled": False, "max_video_post_duration_sec": 60},
        "video/init": {"publish_id": f"p{time.time_ns()}", "upload_url": "https://upload.test/tiktok"},
        "inbox/video/init": {"publish_id": f"p{time.time_ns()}", "upload_url": "https://upload.test/tiktok"},
        "status/fetch": {"status": "PUBLISH_COMPLETE"},
    }[path]})


def get(url, **_):
    assert url.startswith("https://open.tiktokapis.com/v2/user/info/")
    return answer({"error": {"code": "ok"}, "data": {"user": {"display_name": "Test account"}}})


requests.post = post
requests.get = get
requests.put = lambda *_, **__: answer({"id": "abc123", "status": {"privacyStatus": "private"}}, 201)

server.serve("127.0.0.1", PORT)
