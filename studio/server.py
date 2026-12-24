"""Local admin panel (Flask): the pages from web/ and a small JSON API. Listens on this computer only."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import waitress
from flask import Flask, Response, abort, g, jsonify, redirect, request, send_file, session
from werkzeug.exceptions import HTTPException

import app as studio_video

from . import auth, autopilot, db, gpu, library, logs, management, registry, switches, tasks, tiktok, youtube
from .common import (AUDIO_EXT, BASE, DATASETS, KINDS, MODELS, ROOT, SPEECH, VIDEO_EXT, now, read_json, slugify,
                     write_json)
from .jobs import JobQueue
from .logs import log

WEB = ROOT / "web"
MAX_JSON = 2_000_000
MAX_UPLOAD = 2 * 1024**3
JOBS: JobQueue
notices: list[str] = []  # why a sign-in at TikTok or Google failed, for the next look at the Management page
PUBLIC = {"home", "sign_in_file", "favicon", "session_state", "create_password", "sign_in"}  # everything else needs the sign-in
QUIET = ("/api/overview", "/api/jobs/")  # asked every few seconds by an open page

panel = Flask(__name__, static_folder=None)
panel.json.ensure_ascii = False
panel.json.sort_keys = False
panel.config.update(
    SESSION_COOKIE_NAME="studio_session", SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",  # Strict would lose the sign-in on the way back from TikTok or Google
    PERMANENT_SESSION_LIFETIME=timedelta(days=7),
    SESSION_REFRESH_EACH_REQUEST=False,  # or a request still running during a sign-out would sign in again
)


def gpu_status() -> dict[str, Any] | None:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu",
             "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=10, check=True,
        ).stdout.splitlines()[0]
        name, used, total, load, temperature = [part.strip() for part in out.split(",")]
        return {"name": name, "used_mb": int(used), "total_mb": int(total), "load": int(load), "temperature": int(temperature)}
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        return None


def llm_models() -> list[str]:
    try:
        return studio_video.installed_models()
    except RuntimeError:
        return []


def overview() -> dict[str, Any]:
    try:
        studio_video._comfy_json("/system_stats", timeout=3)
        comfy = True
    except RuntimeError:
        comfy = False
    llms = llm_models()
    try:
        plan = {"enabled": switches.on("autopilot"), "next": autopilot.load()["next"]}
    except db.Unavailable:  # films can still be made without the database
        plan = None
    return {
        "gpu": gpu_status(),
        "services": {"ollama": bool(llms), "comfyui": comfy, "mongodb": plan is not None},
        "llms": llms,
        "training_ready": {
            "speech_to_text": (BASE / "whisper-turbo" / "model.bin").is_file(),
            "accurate_speech_to_text": (BASE / "whisper-large-v3" / "model.bin").is_file(),
            "voice_training": (BASE / "mms-discriminator" / "full_models" / "azj-script_latin" / "D_100000.pth").is_file(),
            "speaker_check": (BASE / "speaker-encoder" / "pytorch_model.bin").is_file(),
            "video_training": not studio_video.missing_model_files(),
        },
        "models": registry.all_models(),
        "jobs": JOBS.recent(),
        "autopilot": plan or {"enabled": False, "next": None},
    }


def dataset_dir(dataset_id: str) -> Path:
    folder = DATASETS / dataset_id
    if not re.fullmatch(r"[a-z0-9-]+", dataset_id) or not (folder / "dataset.json").is_file():
        raise ValueError("Unknown dataset.")
    return folder


def dataset_summary(folder: Path, full: bool = False) -> dict[str, Any]:
    info = read_json(folder / "dataset.json")
    items = read_json(folder / "items.json", [])
    raw = sorted(p.name for p in (folder / "raw").glob("*"))
    done = {i["source"] for i in items}
    summary = {
        **info, "id": folder.name, "files": len(raw), "new_files": len([n for n in raw if n not in done]),
        "items": len(items), "used": sum(1 for i in items if i.get("use")),
        "seconds": round(sum(i["seconds"] for i in items if i.get("use")), 1),
    }
    if full:
        summary.update(raw=raw, item_list=items)
    return summary


def number(data: dict, key: str, default: float, low: float, high: float, integer: bool = True):
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f"{key} must be between {low} and {high}.")
    return int(value) if integer else float(value)


def text_field(data: dict, key: str, limit: int, required: bool = True) -> str:
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError(f"Enter {key} (up to {limit} characters).")
    return value.strip()


# --- checks of what the page sends ---------------------------------------------

def film(data: dict) -> dict[str, Any]:
    language = text_field({"language": "az", **data}, "language", 5)
    if language not in studio_video.LANGUAGES:
        raise ValueError("Unknown language.")
    return {"model": text_field(data, "model", 160), "language": language, "shots": number(data, "shots", 6, 3, 12), **style(data)}


def post_settings(data: dict, key: str) -> dict[str, Any]:
    return {key: text_field(data, key, 10), "privacy": text_field(data, "privacy", 40, False), "kids": text_field(data, "kids", 3, False),
            **{name: data.get(name) is True for name in ("comments", "duet", "stitch")}}


def autopilot_settings(data: dict) -> dict[str, Any]:
    settings = {
        "theme": text_field(data, "theme", 300, False),
        "from_hour": number(data, "from_hour", 10, 0, 23), "to_hour": number(data, "to_hour", 20, 1, 24),
        **film(data), **post_settings(data, "delivery"),
        "youtube": text_field({"youtube": "private", **data}, "youtube", 10),
    }
    if settings["to_hour"] <= settings["from_hour"]:
        raise ValueError("The daily window must end after it starts.")
    if settings["delivery"] not in autopilot.DELIVERY:
        raise ValueError("Choose what happens with the finished film.")
    on = switches.states()
    if on["autopilot"] and settings["model"] not in llm_models():
        raise ValueError(f"The model {settings['model']} is not installed in Ollama.")
    if settings["youtube"] not in youtube.PRIVACY:
        raise ValueError("Choose who can see the YouTube video.")
    for platform, channel in autopilot.CHANNELS.items():
        if on[f"{platform.lower()}_auto"]:
            channel.check_settings(autopilot.channel_settings(channel, settings))
    return settings


def style(data: dict) -> dict[str, Any]:
    quality = data.get("quality", "fast")
    if quality not in studio_video.QUALITY:
        raise ValueError("Unknown quality preset.")
    settings = {
        "quality": quality, "voice": text_field(data, "voice", 80, False),
        "video_model": text_field(data, "video_model", 80, False),
        "strength": number(data, "strength", 0.8, 0.0, 1.5, integer=False),
        "vertical": data.get("vertical") is True, "captions": data.get("captions") is True,
    }
    tasks.voice_folder(settings["voice"])  # fail now rather than after the script is written
    return settings


# --- safety -------------------------------------------------------------------

@panel.before_request
def guard() -> Any:
    g.started = time.perf_counter()
    # Stops other websites open in the browser from driving this local server.
    port = request.environ["SERVER_PORT"]
    if request.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}") or (
            request.method not in ("GET", "HEAD") and request.headers.get("X-Studio") != "1"):
        return refuse("Request refused.", 403)
    if request.endpoint not in PUBLIC and session.get("admin") is not True:
        return refuse("Sign in first.", 401)
    return None


def refuse(message: str, status: int) -> tuple[Response, int]:
    g.reason = message
    return jsonify(error=message), status


@panel.errorhandler(Exception)
def failed(error: Exception) -> tuple[Response, int]:
    if isinstance(error, HTTPException):
        return refuse("Not found." if error.code == 404 else error.description or error.name, error.code or 500)
    if isinstance(error, ValueError):
        return refuse(str(error), 400)
    if isinstance(error, RuntimeError):
        return refuse(str(error), 503)
    log.error("%s %s failed", request.method, request.path, exc_info=error)
    return refuse(f"Unexpected error: {error}", 500)


@panel.after_request
def finish(response: Response) -> Response:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'"
    response.headers["Cache-Control"] = "no-store" if response.is_json else "no-cache"
    # Never the query: it can hold a sign-in code.
    line = f"{request.method} {request.path} {response.status_code} ({(time.perf_counter() - g.started) * 1000:.0f} ms)"
    if response.status_code >= 400:
        if response.status_code != 500:  # already logged with its cause
            log.warning("%s: %s", line, g.get("reason", ""))
    elif request.method != "GET" or (request.path.startswith("/api/") and not request.path.startswith(QUIET)):
        log.info(line)
    return response


def file(base: Path, relative: str) -> Response:
    path = (base / relative).resolve()
    if not path.is_relative_to(base.resolve()) or not path.is_file():
        abort(404)
    # Windows can have a wrong type for these in its registry.
    kind = {".js": "text/javascript", ".css": "text/css", ".md": "text/markdown"}.get(path.suffix)
    return send_file(path, mimetype=kind, conditional=True)  # conditional: lets the browser seek inside videos


def body() -> dict[str, Any]:
    if not 0 < (request.content_length or 0) <= MAX_JSON:
        raise ValueError("The request is empty or too large.")
    data = json.loads(request.get_data().decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("The request must be a JSON object.")
    return data


def start(kind: str, title: str, run) -> tuple[dict[str, str], int]:
    return {"job_id": JOBS.submit(kind, title, run).id}, 202


# --- sign-in ------------------------------------------------------------------

def open_session(key: str | None = None) -> dict[str, bool]:
    if key:
        panel.secret_key = key
    session.clear()
    session.permanent = True
    session["admin"] = True
    return {"ok": True}


def password_field(data: dict, key: str) -> str:
    if not isinstance(data.get(key), str) or not data[key]:
        raise ValueError("Enter the password.")
    return data[key]  # not trimmed: a space can be part of it


@panel.get("/")
def home() -> Any:
    if request.host.startswith("localhost"):  # TikTok and Google return to 127.0.0.1, where this cookie would be missing
        return redirect(f"http://127.0.0.1:{request.environ['SERVER_PORT']}/")
    return file(WEB, "index.html" if session.get("admin") is True else "login.html")


@panel.get("/<any('login.js', 'style.css'):name>")
def sign_in_file(name: str) -> Response:
    return file(WEB, name)


@panel.get("/favicon.ico")
def favicon() -> tuple[str, int]:
    return "", 204


@panel.get("/app.js")
def script() -> Response:
    return file(WEB, "app.js")


@panel.get("/api/session")
def session_state() -> dict[str, bool]:
    return {"password_exists": auth.exists()}


@panel.post("/api/session/create")
def create_password() -> dict[str, bool]:
    return open_session(auth.create(password_field(body(), "password")))


@panel.post("/api/session")
def sign_in() -> dict[str, bool]:
    auth.check(password_field(body(), "password"))
    log.info("The admin signed in")
    return open_session()


@panel.delete("/api/session")
def sign_out() -> dict[str, bool]:
    panel.secret_key = auth.end_sessions()
    session.clear()
    return {"ok": True}


@panel.post("/api/session/password")
def change_password() -> dict[str, bool]:
    data = body()
    return open_session(auth.change(password_field(data, "current"), password_field(data, "password")))


# --- overview, jobs and files -------------------------------------------------

@panel.get("/api/overview")
def show_overview() -> Any:
    return overview()


@panel.get("/api/jobs/<job_id>")
def show_job(job_id: str) -> Any:
    job = JOBS.get(job_id) if re.fullmatch(r"[0-9a-f-]+", job_id) else None
    return job or refuse("Unknown job.", 404)


@panel.post("/api/jobs/<job_id>/cancel")
def cancel_job(job_id: str) -> dict[str, bool]:
    JOBS.cancel(job_id)
    return {"ok": True}


@panel.get("/files/<path:name>")
def output_file(name: str) -> Response:
    return file(studio_video.OUTPUT_DIR, name)


@panel.get("/media/datasets/<dataset_id>/<name>")
def dataset_file(dataset_id: str, name: str) -> Response:
    return file(dataset_dir(dataset_id) / "clips", name)


@panel.get("/media/models/<path:name>")
def model_file(name: str) -> Response:
    if not name.endswith((".wav", ".mp4")):
        abort(404)
    return file(MODELS, name)


# --- datasets and training ----------------------------------------------------

@panel.get("/api/datasets")
def list_datasets() -> Any:
    return [dataset_summary(p.parent) for p in sorted(DATASETS.glob("*/dataset.json"))]


@panel.post("/api/datasets")
def create_dataset() -> Any:
    data = body()
    kind = data.get("kind")
    if kind not in KINDS:
        raise ValueError("Choose audio or video.")
    name = text_field(data, "name", 60)
    folder = DATASETS / slugify(f"{kind[:-1]}-{name}", "dataset")
    if folder.exists():
        raise ValueError("A dataset with this name already exists.")
    (folder / "raw").mkdir(parents=True)
    write_json(folder / "dataset.json", {"kind": kind, "name": name, "created_at": now()})
    return dataset_summary(folder), 201


@panel.get("/api/datasets/<dataset_id>")
def show_dataset(dataset_id: str) -> Any:
    return dataset_summary(dataset_dir(dataset_id), full=True)


@panel.delete("/api/datasets/<dataset_id>")
def delete_dataset(dataset_id: str) -> Any:
    folder = dataset_dir(dataset_id)
    if JOBS.busy_with(f"[{folder.name}]"):
        raise ValueError("Wait until the job using this dataset has finished.")
    shutil.rmtree(folder)
    return {"ok": True}


@panel.post("/api/datasets/<dataset_id>/files")
def upload(dataset_id: str) -> Any:
    folder = dataset_dir(dataset_id)
    allowed = AUDIO_EXT if read_json(folder / "dataset.json")["kind"] == "audios" else VIDEO_EXT
    name = Path(request.args.get("name", "").replace("\\", "/")).name
    suffix, length = Path(name).suffix.lower(), request.content_length or 0
    if suffix not in allowed:
        raise ValueError(f"Unsupported file type. Use one of: {', '.join(sorted(allowed))}")
    if not 0 < length <= MAX_UPLOAD:
        raise ValueError("Files must be between 1 byte and 2 GB.")
    stem = slugify(Path(name).stem, "file")
    target = folder / "raw" / f"{stem}{suffix}"
    counter = 2
    while target.exists():
        target = folder / "raw" / f"{stem}-{counter}{suffix}"
        counter += 1
    partial = target.with_name(target.name + ".part")
    try:
        with partial.open("wb") as handle:
            shutil.copyfileobj(request.stream, handle, 1 << 20)
        if partial.stat().st_size != length:
            raise ValueError("The upload was interrupted.")
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    return {"name": target.name}, 201


@panel.post("/api/datasets/<dataset_id>/items")
def save_items(dataset_id: str) -> Any:
    data, folder = body(), dataset_dir(dataset_id)
    if JOBS.busy_with(f"[{folder.name}]"):
        raise ValueError("Wait until the job using this dataset has finished.")
    changes = {c["id"]: c for c in data.get("items", []) if isinstance(c, dict) and "id" in c}
    items = read_json(folder / "items.json", [])
    for item in items:
        change = changes.get(item["id"])
        if change:
            item["text"] = str(change.get("text", item["text"]))[:600].strip()
            item["use"] = bool(change.get("use", item["use"])) and bool(item["text"])
    write_json(folder / "items.json", items)
    return dataset_summary(folder)


@panel.post("/api/datasets/<dataset_id>/prepare")
def prepare(dataset_id: str) -> Any:
    data, folder = body(), dataset_dir(dataset_id)
    whisper = data.get("whisper", "large-v3")
    vision_model = data.get("vision_model") or tasks.VISION_MODELS[0]
    if whisper not in ("large-v3", "turbo"):
        raise ValueError("Unknown speech-to-text model.")
    if read_json(folder / "dataset.json")["kind"] == "videos" and vision_model not in llm_models():
        raise ValueError(f"The vision model {vision_model} is not installed in Ollama.")
    if JOBS.busy_with(f"[{folder.name}]"):
        raise ValueError("Another job is already using this dataset.")
    return start("prepare", f"Cut and transcribe [{folder.name}]", lambda job: tasks.prepare(job, folder.name, whisper, vision_model))


@panel.post("/api/train/<any(audio, video):kind>")
def train(kind: str) -> Any:
    data = body()
    folder = dataset_dir(text_field(data, "dataset", 60))
    if read_json(folder / "dataset.json")["kind"] != f"{kind}s" and read_json(folder / "dataset.json")["kind"] != kind:
        raise ValueError(f"Choose a {kind} dataset.")
    name = slugify(text_field(data, "name", 40), "model")
    if JOBS.busy_with(f"[{folder.name}]"):
        raise ValueError("Another job is already using this dataset.")
    settings: dict[str, Any] = {"dataset": folder.name, "name": name, "rounds": number(data, "rounds", 3, 1, 10)}
    if kind == "audio":
        settings.update(
            steps=number(data, "steps", 300, 5, 5000), batch_size=number(data, "batch_size", 6, 1, 16),
            learning_rate=number(data, "learning_rate", 2e-5, 1e-6, 1e-3, integer=False),
            run_all_rounds=bool(data.get("run_all_rounds")),
        )
        return start("train audio", f"Voice '{name}' from [{folder.name}]", lambda job: tasks.train_audio(job, settings))
    studio_video.require_video_generator()
    vision_model = data.get("vision_model") or tasks.VISION_MODELS[0]
    if vision_model not in llm_models():
        raise ValueError(f"The vision model {vision_model} is not installed in Ollama.")
    width, height = {"small": (256, 256), "wide": (384, 224), "large": (480, 272)}.get(data.get("size", "wide"), (384, 224))
    settings.update(
        trigger=text_field(data, "trigger", 30, False) or f"{name.replace('-', '')}style",
        steps=number(data, "steps", 400, 5, 5000), rank=number(data, "rank", 16, 4, 64),
        learning_rate=number(data, "learning_rate", 1e-4, 1e-6, 1e-3, integer=False),
        frames=number(data, "frames", 17, 1, 33), width=width, height=height, vision_model=vision_model,
    )
    if (settings["frames"] - 1) % 4:
        raise ValueError("Frames must be 1, 5, 9, 13, 17, 21, 25, 29 or 33.")
    return start("train video", f"Video style '{name}' from [{folder.name}]", lambda job: tasks.train_video(job, settings))


@panel.delete("/api/models/<any(audios, videos):kind>/<name>/<version>")
def delete_model(kind: str, name: str, version: str) -> Any:
    registry.delete_version(kind, slugify(name), version)
    return {"ok": True}


# --- generating ---------------------------------------------------------------

@panel.post("/api/generate/story")
def generate_story() -> Any:
    data = body()
    settings = {"title": text_field(data, "title", 160), **film(data)}
    return start("story", settings["title"], lambda job: tasks.story(job, settings))


@panel.post("/api/generate/clip")
def generate_clip() -> Any:
    data = body()
    settings = {"prompt": text_field(data, "prompt", 800), **style(data)}
    return start("clip", settings["prompt"][:60], lambda job: tasks.clip(job, settings))


@panel.post("/api/speak")
def speak() -> Any:
    data = body()
    return tasks.speak(text_field(data, "text", 600), text_field(data, "voice", 80, False), number(data, "seed", 0, 0, 999999))


@panel.post("/api/topic")
def suggest_topic() -> Any:
    data = body()
    settings, theme = film(data), text_field(data, "theme", 300, False)
    if gpu.owner:
        raise ValueError("The GPU is busy with a job. Try again when it has finished.")
    with gpu.gpu_turn():
        return autopilot.think_of_topic(settings["model"], settings["language"], theme)


# --- library ------------------------------------------------------------------

@panel.get("/api/library")
def list_films() -> Any:
    return library.films()


@panel.delete("/api/library/<project>")
def delete_film(project: str) -> Any:
    if JOBS.busy_with(f"[{project}]"):
        raise ValueError("Wait until this film has been sent.")
    library.delete(project)
    return {"ok": True}


@panel.post("/api/library/<project>/caption")
def save_caption(project: str) -> Any:
    library.save_caption(project, text_field(body(), "caption", library.CAPTION_LIMIT, False))
    return {"ok": True}


@panel.post("/api/library/<project>/<any(tiktok, youtube):name>")
def send_film(project: str, name: str) -> Any:
    data = body()
    library.project_dir(project)
    platform, channel = {"tiktok": "TikTok", "youtube": "YouTube"}[name], management.CHANNELS[name]
    if JOBS.busy_with(f"{platform} [{project}]"):
        raise ValueError("This film is already being sent.")
    settings = post_settings(data, "mode")
    settings["caption"] = text_field(data, "caption", library.CAPTION_LIMIT, False)
    channel.check_request(settings)
    library.save_caption(project, settings["caption"])
    return {"job_id": autopilot.send(JOBS.submit, platform, project, settings).id}, 202


# --- autopilot, management and channels ---------------------------------------

@panel.get("/api/autopilot")
def show_autopilot() -> Any:
    return {**autopilot.load(), "switches": switches.states(), "tiktok": tiktok.status(), "youtube": youtube.status()}


@panel.post("/api/autopilot")
def save_autopilot() -> Any:
    return autopilot.save(autopilot_settings(body()))


@panel.post("/api/autopilot/run")
def run_autopilot() -> Any:
    settings = autopilot.load()["settings"]
    if not settings["model"]:
        raise ValueError("Save the autopilot settings first.")
    return {"job_id": autopilot.start(JOBS.submit, settings).id}, 202


@panel.get("/api/management")
def show_management() -> Any:
    page = management.page()
    if notices:
        page["notice"] = notices.pop()
        notices.clear()
    return page


@panel.post("/api/management/<any(switch, logging):what>")
def turn(what: str) -> Any:
    data = body()
    if not isinstance(data.get("on"), bool):
        raise ValueError("Choose on or off.")
    (management if what == "switch" else logs).turn(text_field(data, "name", 20), data["on"])
    log.info("%s '%s' was switched %s", "Feature" if what == "switch" else "Log", data["name"], "on" if data["on"] else "off")
    return management.page()


@panel.post("/api/management/database")
def use_database() -> Any:
    db.use(text_field(body(), "url", 1000, False))
    logs.refresh()
    return management.page()


@panel.post("/api/<any(tiktok, youtube):name>/app")
def save_app(name: str) -> Any:
    data, channel = body(), management.CHANNELS[name]
    channel.configure(text_field(data, *{"tiktok": ("client_key", 100), "youtube": ("client_id", 200)}[name]),
                      text_field(data, "client_secret", 200, False))
    management.switch_off_if_disconnected(name)
    return channel.status()


@panel.post("/api/tiktok/connect")
def connect_tiktok() -> Any:
    return {"url": tiktok.begin_login(body().get("direct") is True)}


@panel.post("/api/youtube/connect")
def connect_youtube() -> Any:
    return {"url": youtube.begin_login()}


@panel.post("/api/<any(tiktok, youtube):name>/test")
def test_channel(name: str) -> dict[str, str]:
    return {"message": management.CHANNELS[name].test()}


@panel.get("/<any(tiktok, youtube):name>/callback/")
def finish_login(name: str) -> Any:
    try:
        management.CHANNELS[name].finish_login(request.args.to_dict())
        log.info("%s was connected", name)
    except (ValueError, RuntimeError) as exc:  # the browser is on this address now, so an API answer would be a dead end
        log.warning("%s was not connected: %s", name, exc)
        notices.append(str(exc))
    return redirect("/#management")


@panel.delete("/api/<any(tiktok, youtube):name>", defaults={"forget": False})
@panel.delete("/api/<any(tiktok, youtube):name>/app", defaults={"forget": True})
def disconnect(name: str, forget: bool) -> Any:
    management.turn(name, False)
    management.CHANNELS[name].disconnect(forget_app=forget)
    return {"ok": True}


@panel.get("/api/tiktok/creator")
def tiktok_creator() -> Any:
    return tiktok.creator_info()


def serve(host: str, port: int) -> int:
    global JOBS
    logs.setup()
    logs.refresh()
    for folder in (studio_video.OUTPUT_DIR, SPEECH, DATASETS, MODELS / "audios", MODELS / "videos"):
        folder.mkdir(parents=True, exist_ok=True)
    panel.secret_key = auth.session_key()
    JOBS = JobQueue()
    server = waitress.create_server(panel, host=host, port=port, threads=32, ident=None, max_request_body_size=MAX_UPLOAD + 1)
    stop = threading.Event()
    threading.Thread(target=autopilot.run_forever, args=(JOBS.submit, stop), name="autopilot", daemon=True).start()
    print(f"Local AI Studio is running at http://{host}:{port}")
    print("Press Ctrl+C to stop.")
    log.info("The studio started at http://%s:%s", host, port)
    try:
        server.run()  # returns on Ctrl+C
    finally:
        print("Stopping Local AI Studio.")
        stop.set()
        for job in list(JOBS.jobs.values()):
            if job.process:
                job.process.kill()
        server.close()
        log.info("The studio stopped")
    return 0
