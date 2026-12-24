"""One film a day: at a random time inside a chosen window, think of a topic, film it and publish it."""
from __future__ import annotations

import json
import random
import re
import threading
from datetime import datetime, timedelta
from typing import Any, Callable

import app as studio_video

from . import db, library, logs, switches, tasks, tiktok, youtube
from .common import read_json
from .gpu import gpu_turn
from .logs import log

DELIVERY = ("draft", "direct")
DEFAULTS: dict[str, Any] = {
    "from_hour": 10, "to_hour": 20, "theme": "", "language": "az", "shots": 6, "model": "",
    "quality": "fast", "voice": "", "video_model": "", "strength": 0.8, "vertical": True, "captions": True,
    "delivery": "draft", "privacy": "", "comments": False, "duet": False, "stitch": False,
    "youtube": "private", "kids": "",
}
CHANNELS = {"TikTok": tiktok, "YouTube": youtube}
_lock = threading.RLock()


# --- topic --------------------------------------------------------------------

def think_of_topic(model: str, language: str, theme: str = "") -> dict[str, Any]:
    name = studio_video.LANGUAGES[language]["name"]
    used = library.recent_titles()
    schema = {"type": "object", "required": ["title", "hashtags"], "properties": {
        "title": {"type": "string"}, "hashtags": {"type": "array", "minItems": 3, "maxItems": 5, "items": {"type": "string"}}}}
    prompt = f"""Think of one fresh idea for a 30-second live-action short film that makes people stop scrolling.
{f'It must fit this theme: {theme}' if theme else 'Choose any theme: adventure, mystery, kindness, humour, nature, sport, history, science or everyday life.'}
It needs one main character, a clear goal, visible physical action and a surprising or touching ending.
Suitable for all ages. No real people, brands, politics, religion, violence or existing films and characters.
Direction for variety: {random.choice(['an unexpected discovery', 'a race against time', 'a small act of courage', 'a funny misunderstanding', 'a journey', 'a secret', 'a second chance'])}.
Do not repeat or closely resemble these earlier titles: {json.dumps(used, ensure_ascii=False)}

Return JSON. "title": 3 to 8 words in correct {name}. "hashtags": 3 to 5 single words without #, in {name} or English."""
    for _ in range(3):
        answer = studio_video._read_json(f"{studio_video.OLLAMA_URL}/api/generate", {
            "model": model, "prompt": prompt, "stream": False, "think": False, "format": schema, "keep_alive": 0,
            "options": {"temperature": 1.0, "num_ctx": 4096, "num_predict": 300},
        }, timeout=600).get("response", "")
        try:
            data = json.loads(answer)
            title = " ".join(str(data["title"]).split()).strip("\"'“”«» ")[:160]
            tags = [tag for raw in data["hashtags"] if (tag := re.sub(r"[^\w]", "", str(raw))[:40])][:5]
        except (ValueError, KeyError, TypeError):
            continue
        if title and title.casefold() not in {old.casefold() for old in used}:
            return {"title": title, "hashtags": tags}
    raise RuntimeError("The local model did not come up with a new topic. Try another model or theme.")


# --- schedule -----------------------------------------------------------------

def next_time(settings: dict[str, Any], last_run: str | None, now: datetime) -> datetime:
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for day in range(3):
        start = midnight + timedelta(days=day, hours=settings["from_hour"])
        end = midnight + timedelta(days=day, hours=settings["to_hour"])
        start = max(start, now)
        if start < end and start.date().isoformat() != last_run:
            return (start + timedelta(seconds=random.uniform(0, (end - start).total_seconds()))).replace(microsecond=0)
    raise ValueError("The daily window must end after it starts.")


def load() -> dict[str, Any]:
    data = db.load("autopilot")
    return {"settings": {**DEFAULTS, **data.get("settings", {})}, "next": data.get("next"), "last_run": data.get("last_run")}


def save(settings: dict[str, Any]) -> dict[str, Any]:
    with _lock:
        state = load()
        moved = any(settings[key] != state["settings"][key] for key in ("from_hour", "to_hour"))
        state["settings"] = settings
        db.save("autopilot", state)
        return replan() if moved else state


def replan() -> dict[str, Any]:
    """Draw a new random time, or none while the daily film is switched off."""
    with _lock:
        state = load()
        state["next"] = next_time(state["settings"], state["last_run"], datetime.now()).isoformat() if switches.on("autopilot") else None
        db.save("autopilot", state)
        return state


def take_due(now: datetime) -> dict[str, Any] | None:
    """The settings if today's film should start now. The day is marked first, so a crash cannot make two."""
    with _lock:
        if not switches.on("autopilot"):
            return None
        state = load()
        settings, today = state["settings"], now.date().isoformat()
        planned = datetime.fromisoformat(state["next"]) if state["next"] else None
        due = bool(planned) and planned.date() == now.date() and now >= planned and state["last_run"] != today
        if due:
            state["last_run"] = today
        elif planned and planned > now:
            return None
        # Also reached when the computer was off on the planned day: that film is skipped, not made twice.
        state["next"] = next_time(settings, state["last_run"], now).isoformat()
        db.save("autopilot", state)
        return settings if due else None


# --- the job ------------------------------------------------------------------

def make_film(job: Any, settings: dict[str, Any], submit: Callable[..., Any]) -> dict[str, Any]:
    studio_video.require_video_generator()  # before spending time on an idea
    job.update("Thinking of today's topic...")
    with gpu_turn():
        topic = think_of_topic(settings["model"], settings["language"], settings["theme"])
    job.data["title"] = topic["title"]
    job.update(f"Topic: {topic['title']}")
    result = tasks.story(job, {**settings, "title": topic["title"]})
    project = result["project"]
    text = library.caption(read_json(library.project_dir(project) / "story.json", {}), topic["hashtags"])
    library.save_caption(project, text)
    library.remove_frames(project)
    on = switches.states()  # read now: a switch turned off while filming still counts
    for platform, channel in CHANNELS.items():
        if on[f"{platform.lower()}_auto"]:
            send(submit, platform, project, {**channel_settings(channel, settings), "caption": text})
    return result


def channel_settings(channel: Any, settings: dict[str, Any]) -> dict[str, Any]:
    """The saved autopilot choices in the form a channel expects."""
    return {**settings, "mode": settings["delivery"]} if channel is tiktok else {**settings, "privacy": settings["youtube"]}


def send(submit: Callable[..., Any], platform: str, project: str, settings: dict[str, Any]) -> Any:
    channel = CHANNELS[platform]
    return submit("publish", f"Send to {platform} [{project}]", lambda job: channel.publish(job, project, settings))


def start(submit: Callable[..., Any], settings: dict[str, Any]) -> Any:
    return submit("autopilot", "Film of the day", lambda job: make_film(job, settings, submit))


def run_forever(submit: Callable[..., Any], stop: threading.Event) -> None:
    while not stop.wait(20):
        try:
            logs.refresh()  # also catches up after the database was away
            settings = take_due(datetime.now())
            if settings:
                log.info("Time for the film of the day")
                start(submit, settings)
        except db.Unavailable:
            pass  # the panel shows it; try again in a moment
        except Exception:  # keep the schedule alive
            log.exception("The daily schedule failed")
