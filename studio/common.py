"""Paths and helpers shared by the web server and the GPU workers. Standard library only."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DATASETS = DATA / "datasets"
JOBS_DIR = DATA / "jobs"
SPEECH = ROOT / "output" / "speech"
MODELS = ROOT / "models"
COMFY_URL = "http://127.0.0.1:8189"
BASE = MODELS / "_base"
BASE_VOICE = ROOT / "tts_models" / "azj-script_latin"
COMFY_ROOT = ROOT / "ComfyUI"
WORKER_PYTHON = COMFY_ROOT / ".venv" / "Scripts" / "python.exe"

KINDS = ("audios", "videos")
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".aac", ".wma"}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".avi", ".webm", ".m4v"}


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def slugify(text: str, fallback: str = "item") -> str:
    table = str.maketrans("əƏıİöÖüÜğĞşŞçÇ", "eEiIoOuUgGsScC")
    return re.sub(r"[^a-z0-9]+", "-", text.translate(table).lower()).strip("-")[:40] or fallback


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    for attempt in range(50):
        try:
            os.replace(temp, path)
            return
        except PermissionError:  # another thread is reading the file right now
            if attempt == 49:
                raise
            time.sleep(0.02)


def ffmpeg(*arguments: str) -> None:
    executable = shutil.which("ffmpeg")
    if not executable:
        raise RuntimeError("FFmpeg was not found. Install it and run setup.ps1 again.")
    result = subprocess.run(
        [executable, "-hide_banner", "-loglevel", "error", "-y", *arguments],
        capture_output=True, text=True, errors="replace", check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg failed: {result.stderr[-1000:]}")


def emit(**event: Any) -> None:
    """Report progress from a worker process to the server."""
    print("@@" + json.dumps(event, ensure_ascii=False), flush=True)


# --- Azerbaijani text ---------------------------------------------------------

_ONES = ["sıfır", "bir", "iki", "üç", "dörd", "beş", "altı", "yeddi", "səkkiz", "doqquz"]
_TENS = ["", "on", "iyirmi", "otuz", "qırx", "əlli", "altmış", "yetmiş", "səksən", "doxsan"]


def az_number(value: int) -> str:
    if value < 10:
        return _ONES[value]
    if value < 100:
        tens, ones = divmod(value, 10)
        return f"{_TENS[tens]} {_ONES[ones]}" if ones else _TENS[tens]
    for size, word in ((10**9, "milyard"), (10**6, "milyon"), (1000, "min"), (100, "yüz")):
        if value >= size:
            count, rest = divmod(value, size)
            head = word if count == 1 and size <= 1000 else f"{az_number(count)} {word}"
            return f"{head} {az_number(rest)}" if rest else head
    return str(value)


def az_lower(text: str) -> str:
    return text.replace("I", "ı").replace("İ", "i").lower()


def normalize_az(text: str) -> str:
    """Text as the voice model should read it: lowercase, numbers spelled out."""
    text = text.replace("%", " faiz ")

    def with_suffix(match: re.Match) -> str:
        word, suffix = az_number(int(match[1])), az_lower(match[2])
        if suffix in ("cı", "ci", "cu", "cü"):  # ordinals: 2026-cı -> ...altıncı, 9-cu -> doqquzuncu
            vowel = suffix[1]
            return word + ("" if word[-1] in "aeəıioöuü" else vowel) + "nc" + vowel
        return word + suffix

    text = re.sub(r"(\d{1,12})-([^\W\d_]+)", with_suffix, text)
    text = re.sub(r"\d{1,12}", lambda m: f" {az_number(int(m.group()))} ", text)
    text = re.sub(r"\d", lambda m: f" {_ONES[int(m.group())]} ", text)
    return " ".join(az_lower(text).split())


def comparable(text: str) -> str:
    """Normal form for scoring what a speech recogniser heard against what was meant."""
    return " ".join(re.sub(r"[^\w\s]", " ", normalize_az(text)).split())


def error_rate(expected: str, heard: str) -> float:
    """Character error rate: 0 is a perfect match."""
    a, b = comparable(expected), comparable(heard)
    if not a:
        return 0.0 if not b else 1.0
    row = list(range(len(b) + 1))
    for i, left in enumerate(a, 1):
        previous, row[0] = row[0], i
        for j, right in enumerate(b, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (left != right))
    return row[-1] / len(a)
