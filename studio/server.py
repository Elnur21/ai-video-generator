"""Local admin panel: static files from web/ and a small JSON API. Listens on this computer only."""
from __future__ import annotations

import json
import mimetypes
import re
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import app as studio_video

from . import autopilot, gpu, library, registry, tasks, tiktok, youtube
from .common import (AUDIO_EXT, BASE, DATASETS, KINDS, MODELS, ROOT, SPEECH, VIDEO_EXT, now, read_json, slugify,
                     write_json)
from .jobs import JobQueue

WEB = ROOT / "web"
MAX_JSON = 2_000_000
MAX_UPLOAD = 2 * 1024**3
JOBS: JobQueue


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
    plan = autopilot.load()
    return {
        "gpu": gpu_status(),
        "services": {"ollama": bool(llms), "comfyui": comfy},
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
        "autopilot": {"enabled": plan["settings"]["enabled"], "next": plan["next"]},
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


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalAIStudio/2.0"

    # -- responses -------------------------------------------------------------
    def reply(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, base: Path, relative: str) -> None:
        path = (base / relative).resolve()
        if not path.is_relative_to(base.resolve()) or not path.is_file():
            self.reply({"error": "Not found."}, 404)
            return
        size = path.stat().st_size
        start, end = 0, size - 1
        match = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        if match and int(match[1]) < size:  # lets the browser seek inside videos
            start, end = int(match[1]), min(int(match[2] or end), end)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        kind = {".js": "text/javascript", ".md": "text/markdown"}.get(path.suffix) or mimetypes.guess_type(path.name)[0]
        self.send_header("Content-Type", f"{kind or 'application/octet-stream'}; charset=utf-8" if path.suffix in (".html", ".css", ".js", ".md") else kind or "application/octet-stream")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'")
        self.end_headers()
        with path.open("rb") as handle:
            handle.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = handle.read(min(remaining, 1 << 20))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    # -- safety ----------------------------------------------------------------
    def allowed(self, changes: bool) -> bool:
        # Stops other websites open in the browser from driving this local server.
        port = self.server.server_address[1]
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}") or (changes and self.headers.get("X-Studio") != "1"):
            self.reply({"error": "Request refused."}, 403)
            return False
        return True

    def handle_safely(self, action) -> None:
        try:
            action(urlsplit(self.path))
        except ValueError as exc:
            self.reply({"error": str(exc)}, 400)
        except RuntimeError as exc:
            self.reply({"error": str(exc)}, 503)
        except ConnectionError:
            pass
        except Exception as exc:
            print(f"Request failed: {exc!r}")
            self.reply({"error": f"Unexpected error: {exc}"}, 500)

    def do_GET(self) -> None:
        if self.allowed(False):
            self.handle_safely(self.get)

    def do_POST(self) -> None:
        if self.allowed(True):
            self.handle_safely(self.post)

    def do_DELETE(self) -> None:
        if self.allowed(True):
            self.handle_safely(self.delete)

    # -- routes ----------------------------------------------------------------
    def get(self, url) -> None:
        path = unquote(url.path)
        parts = path.strip("/").split("/")
        if path == "/":
            self.send_file(WEB, "index.html")
        elif path in ("/app.js", "/style.css"):
            self.send_file(WEB, path[1:])
        elif path == "/api/overview":
            self.reply(overview())
        elif path == "/api/datasets":
            self.reply([dataset_summary(p.parent) for p in sorted(DATASETS.glob("*/dataset.json"))])
        elif len(parts) == 3 and parts[:2] == ["api", "datasets"]:
            self.reply(dataset_summary(dataset_dir(parts[2]), full=True))
        elif len(parts) == 3 and parts[:2] == ["api", "jobs"] and re.fullmatch(r"[0-9a-f-]+", parts[2]):
            job = JOBS.get(parts[2])
            self.reply(job or {"error": "Unknown job."}, 200 if job else 404)
        elif path == "/api/library":
            self.reply(library.films())
        elif path == "/api/autopilot":
            self.reply({**autopilot.load(), "tiktok": tiktok.status(), "youtube": youtube.status()})
        elif path == "/api/tiktok/creator":
            self.reply(tiktok.creator_info())
        elif path in ("/tiktok/callback/", "/youtube/callback/"):
            (tiktok if parts[0] == "tiktok" else youtube).finish_login({key: value[0] for key, value in parse_qs(url.query).items()})
            self.send_response(302)
            self.send_header("Location", "/#autopilot")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif parts[0] == "files":
            self.send_file(studio_video.OUTPUT_DIR, "/".join(parts[1:]))
        elif parts[:2] == ["media", "datasets"] and len(parts) == 4:
            self.send_file(dataset_dir(parts[2]) / "clips", parts[3])
        elif parts[:2] == ["media", "models"] and path.endswith((".wav", ".mp4")):
            self.send_file(MODELS, "/".join(parts[2:]))
        else:
            self.reply({"error": "Not found."}, 404)

    def body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= MAX_JSON:
            raise ValueError("The request is empty or too large.")
        data = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("The request must be a JSON object.")
        return data

    def upload(self, folder: Path, query: str) -> None:
        kind = read_json(folder / "dataset.json")["kind"]
        name = Path(parse_qs(query).get("name", [""])[0].replace("\\", "/")).name
        suffix = Path(name).suffix.lower()
        allowed = AUDIO_EXT if kind == "audios" else VIDEO_EXT
        length = int(self.headers.get("Content-Length", "0"))
        if suffix not in allowed:
            # Closing with unread data resets the connection, and the browser would never see the reason.
            while 0 < length <= MAX_UPLOAD and (chunk := self.rfile.read(min(length, 1 << 20))):
                length -= len(chunk)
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
                while length:
                    chunk = self.rfile.read(min(length, 1 << 20))
                    if not chunk:
                        raise ValueError("The upload was interrupted.")
                    handle.write(chunk)
                    length -= len(chunk)
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)
        self.reply({"name": target.name}, 201)

    def post(self, url) -> None:
        parts = url.path.strip("/").split("/")
        if len(parts) == 4 and parts[:2] == ["api", "datasets"] and parts[3] == "files":
            self.upload(dataset_dir(parts[2]), url.query)
            return
        if len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[3] == "cancel":
            JOBS.cancel(parts[2])
            self.reply({"ok": True})
            return
        data = self.body()
        if url.path == "/api/datasets":
            kind = data.get("kind")
            if kind not in KINDS:
                raise ValueError("Choose audio or video.")
            name = text_field(data, "name", 60)
            dataset_id = slugify(f"{kind[:-1]}-{name}", "dataset")
            folder = DATASETS / dataset_id
            if folder.exists():
                raise ValueError("A dataset with this name already exists.")
            (folder / "raw").mkdir(parents=True)
            write_json(folder / "dataset.json", {"kind": kind, "name": name, "created_at": now()})
            self.reply(dataset_summary(folder), 201)
        elif len(parts) == 4 and parts[:2] == ["api", "datasets"] and parts[3] == "items":
            folder = dataset_dir(parts[2])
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
            self.reply(dataset_summary(folder))
        elif len(parts) == 4 and parts[:2] == ["api", "datasets"] and parts[3] == "prepare":
            folder = dataset_dir(parts[2])
            whisper = data.get("whisper", "large-v3")
            vision_model = data.get("vision_model") or tasks.VISION_MODELS[0]
            if whisper not in ("large-v3", "turbo"):
                raise ValueError("Unknown speech-to-text model.")
            if read_json(folder / "dataset.json")["kind"] == "videos" and vision_model not in llm_models():
                raise ValueError(f"The vision model {vision_model} is not installed in Ollama.")
            if JOBS.busy_with(f"[{folder.name}]"):
                raise ValueError("Another job is already using this dataset.")
            self.start("prepare", f"Cut and transcribe [{folder.name}]",
                       lambda job: tasks.prepare(job, folder.name, whisper, vision_model))
        elif url.path in ("/api/train/audio", "/api/train/video"):
            self.train(url.path.rsplit("/", 1)[1], data)
        elif url.path == "/api/generate/story":
            settings = {"title": text_field(data, "title", 160), **self.film(data)}
            self.start("story", settings["title"], lambda job: tasks.story(job, settings))
        elif url.path == "/api/generate/clip":
            settings = {"prompt": text_field(data, "prompt", 800), **self.style(data)}
            self.start("clip", settings["prompt"][:60], lambda job: tasks.clip(job, settings))
        elif url.path == "/api/speak":
            self.reply(tasks.speak(text_field(data, "text", 600), text_field(data, "voice", 80, False),
                                   number(data, "seed", 0, 0, 999999)))
        elif url.path == "/api/topic":
            settings = self.film(data)
            if gpu.owner:
                raise ValueError("The GPU is busy with a job. Try again when it has finished.")
            with gpu.gpu_turn():
                self.reply(autopilot.think_of_topic(settings["model"], settings["language"], text_field(data, "theme", 300, False)))
        elif url.path == "/api/autopilot":
            self.reply(autopilot.save(self.autopilot_settings(data)))
        elif url.path == "/api/autopilot/run":
            settings = autopilot.load()["settings"]
            if not settings["model"]:
                raise ValueError("Save the autopilot settings first.")
            self.reply({"job_id": autopilot.start(JOBS.submit, settings).id}, 202)
        elif url.path == "/api/tiktok/app":
            tiktok.configure(text_field(data, "client_key", 100), text_field(data, "client_secret", 200, False))
            self.reply(tiktok.status())
        elif url.path == "/api/tiktok/connect":
            self.reply({"url": tiktok.begin_login(data.get("direct") is True)})
        elif url.path == "/api/youtube/app":
            youtube.configure(text_field(data, "client_id", 200), text_field(data, "client_secret", 200, False))
            self.reply(youtube.status())
        elif url.path == "/api/youtube/connect":
            self.reply({"url": youtube.begin_login()})
        elif len(parts) == 4 and parts[:2] == ["api", "library"] and parts[3] == "caption":
            library.save_caption(parts[2], text_field(data, "caption", library.CAPTION_LIMIT, False))
            self.reply({"ok": True})
        elif len(parts) == 4 and parts[:2] == ["api", "library"] and parts[3] in ("tiktok", "youtube"):
            library.project_dir(parts[2])
            platform, channel = {"tiktok": ("TikTok", tiktok), "youtube": ("YouTube", youtube)}[parts[3]]
            if JOBS.busy_with(f"{platform} [{parts[2]}]"):
                raise ValueError("This film is already being sent.")
            settings = self.post_settings(data, "mode")
            settings["caption"] = text_field(data, "caption", library.CAPTION_LIMIT, False)
            channel.check_request(settings)
            library.save_caption(parts[2], settings["caption"])
            self.reply({"job_id": autopilot.send(JOBS.submit, platform, parts[2], settings).id}, 202)
        else:
            self.reply({"error": "Not found."}, 404)

    def film(self, data: dict) -> dict[str, Any]:
        language = text_field({"language": "az", **data}, "language", 5)
        if language not in studio_video.LANGUAGES:
            raise ValueError("Unknown language.")
        return {"model": text_field(data, "model", 160), "language": language, "shots": number(data, "shots", 6, 3, 12), **self.style(data)}

    def post_settings(self, data: dict, key: str) -> dict[str, Any]:
        return {key: text_field(data, key, 10), "privacy": text_field(data, "privacy", 40, False), "kids": text_field(data, "kids", 3, False),
                **{name: data.get(name) is True for name in ("comments", "duet", "stitch")}}

    def autopilot_settings(self, data: dict) -> dict[str, Any]:
        settings = {
            "enabled": data.get("enabled") is True, "theme": text_field(data, "theme", 300, False),
            "from_hour": number(data, "from_hour", 10, 0, 23), "to_hour": number(data, "to_hour", 20, 1, 24),
            **self.film(data), **self.post_settings(data, "delivery"),
            "youtube": text_field({"youtube": "off", **data}, "youtube", 10),
        }
        if settings["to_hour"] <= settings["from_hour"]:
            raise ValueError("The daily window must end after it starts.")
        if settings["delivery"] not in autopilot.DELIVERY:
            raise ValueError("Choose what happens with the finished film.")
        if settings["enabled"] and settings["model"] not in llm_models():
            raise ValueError(f"The model {settings['model']} is not installed in Ollama.")
        if settings["youtube"] not in ("off", *youtube.PRIVACY):
            raise ValueError("Choose what happens on YouTube.")
        if settings["enabled"] and settings["youtube"] != "off":
            youtube.check_request({**settings, "privacy": settings["youtube"]})
        if settings["enabled"] and settings["delivery"] != "hold":  # switching off must always work
            tiktok.check_request({**settings, "mode": settings["delivery"]})
        return settings

    def style(self, data: dict) -> dict[str, Any]:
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

    def train(self, kind: str, data: dict) -> None:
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
            self.start("train audio", f"Voice '{name}' from [{folder.name}]", lambda job: tasks.train_audio(job, settings))
            return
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
        self.start("train video", f"Video style '{name}' from [{folder.name}]", lambda job: tasks.train_video(job, settings))

    def start(self, kind: str, title: str, run) -> None:
        self.reply({"job_id": JOBS.submit(kind, title, run).id}, 202)

    def delete(self, url) -> None:
        parts = url.path.strip("/").split("/")
        if len(parts) == 3 and parts[:2] == ["api", "datasets"]:
            folder = dataset_dir(parts[2])
            if JOBS.busy_with(f"[{folder.name}]"):
                raise ValueError("Wait until the job using this dataset has finished.")
            shutil.rmtree(folder)
        elif len(parts) == 5 and parts[:2] == ["api", "models"] and parts[2] in KINDS:
            registry.delete_version(parts[2], slugify(parts[3]), parts[4])
        elif len(parts) == 3 and parts[:2] == ["api", "library"]:
            if JOBS.busy_with(f"[{parts[2]}]"):
                raise ValueError("Wait until this film has been sent.")
            library.delete(parts[2])
        elif parts in (["api", "tiktok"], ["api", "youtube"]):
            (tiktok if parts[1] == "tiktok" else youtube).disconnect()
        else:
            self.reply({"error": "Not found."}, 404)
            return
        self.reply({"ok": True})

    def log_message(self, format_string: str, *args: Any) -> None:
        if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            print(f"[{self.log_date_time_string()}] {re.sub(r'[?][^ ]*', '', format_string % args)}")  # a query can hold a sign-in code


def serve(host: str, port: int) -> int:
    global JOBS
    for folder in (studio_video.OUTPUT_DIR, SPEECH, DATASETS, MODELS / "audios", MODELS / "videos"):
        folder.mkdir(parents=True, exist_ok=True)
    JOBS = JobQueue()
    server = ThreadingHTTPServer((host, port), Handler)
    stop = threading.Event()
    threading.Thread(target=autopilot.run_forever, args=(JOBS.submit, stop), daemon=True).start()
    print(f"Local AI Studio is running at http://{host}:{port}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Local AI Studio.")
    finally:
        stop.set()
        for job in JOBS.jobs.values():
            if job.process:
                job.process.kill()
        server.server_close()
    return 0
