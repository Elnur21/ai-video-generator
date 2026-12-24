"""Finished films in output/, with the post text and the posts made from each one (post.json)."""
from __future__ import annotations

import re
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from .common import ROOT, read_json, write_json

OUTPUT = ROOT / "output"
CAPTION_LIMIT = 2000  # TikTok allows 2200 UTF-16 units
_lock = threading.Lock()


def project_dir(project_id: str) -> Path:
    folder = OUTPUT / project_id
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", project_id) or not (folder / "video.mp4").is_file():
        raise ValueError("Unknown film.")
    return folder


def films() -> list[dict[str, Any]]:
    found = []
    for video in OUTPUT.glob("*/video.mp4"):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", video.parent.name):
            continue
        story = read_json(video.parent / "story.json", {}) or {}
        post = read_json(video.parent / "post.json", {}) or {}
        info = video.stat()
        found.append({
            "id": video.parent.name, "title": story.get("title") or video.parent.name, "size_mb": round(info.st_size / 1e6, 1),
            "created_at": datetime.fromtimestamp(info.st_mtime).astimezone().isoformat(timespec="seconds"),
            "caption": post.get("caption") or caption(story), "posts": post.get("posts", []),
            "video_url": f"/files/{video.parent.name}/video.mp4",
        })
    return sorted(found, key=lambda film: film["created_at"], reverse=True)


def recent_titles(limit: int = 40) -> list[str]:
    files = sorted(OUTPUT.glob("*/story.json"), key=lambda path: path.stat().st_mtime, reverse=True)[:limit]
    return [title for path in files if (title := (read_json(path, {}) or {}).get("title"))]


def caption(story: dict[str, Any], hashtags: list[str] | None = None) -> str:
    tags = " ".join(f"#{tag}" for tag in hashtags or [])
    return "\n".join(part for part in (story.get("title"), story.get("logline"), tags) if part)[:CAPTION_LIMIT]


def save_caption(project_id: str, text: str) -> None:
    with _lock:
        file = project_dir(project_id) / "post.json"
        write_json(file, {**(read_json(file, {}) or {}), "caption": text})


def record_post(project_id: str, post: dict[str, Any]) -> None:
    with _lock:
        file = project_dir(project_id) / "post.json"
        data = read_json(file, {}) or {}
        others = [item for item in data.get("posts", []) if item["publish_id"] != post["publish_id"]]
        write_json(file, {**data, "posts": others + [dict(post)]})


def remove_frames(project_id: str) -> None:
    """Drop the single pictures of each shot (hundreds of MB); the clips and the film stay."""
    for folder in project_dir(project_id).glob("shot-[0-9][0-9]"):
        shutil.rmtree(folder, ignore_errors=True)


def delete(project_id: str) -> None:
    shutil.rmtree(project_dir(project_id))
