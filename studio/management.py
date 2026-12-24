"""The Management page: a feature can only be switched on when everything it needs is ready."""
from __future__ import annotations

import threading
from typing import Any

import app as studio_video

from . import autopilot, db, logs, switches, tiktok, youtube

CHANNELS = {"tiktok": tiktok, "youtube": youtube}
_lock = threading.Lock()


def problem(name: str, settings: dict[str, Any], on: dict[str, bool]) -> str | None:
    """Why this feature cannot work right now, or None."""
    if name == "autopilot":
        try:
            studio_video.require_video_generator()
            installed = studio_video.installed_models()
        except RuntimeError as exc:
            return str(exc)
        if not settings["model"]:
            return "Choose the writer model on the Autopilot page and press Save."
        return None if settings["model"] in installed else f"The model {settings['model']} is not installed in Ollama."
    channel = CHANNELS[name.removesuffix("_auto")]
    title = {"tiktok": "TikTok", "youtube": "YouTube"}[name.removesuffix("_auto")]
    if not name.endswith("_auto"):
        current = channel.status()
        if not current["configured"]:
            return f"Enter your {title} app keys below."
        return None if current["connected"] else f"Press Connect in the {title} section below."
    if not on[name.removesuffix("_auto")]:
        return f"Switch on {title} first."
    try:
        channel.check_settings(autopilot.channel_settings(channel, settings))
    except ValueError as exc:
        return f"{exc} (Autopilot page)"
    return None


def page() -> dict[str, Any]:
    database = db.status()
    if not database["online"]:  # the page must open even then, so the address can be corrected
        return {"database": database, "switches": None}
    on, settings = switches.states(), autopilot.load()["settings"]
    return {"database": database, "tiktok": tiktok.status(), "youtube": youtube.status(), "logging": logs.settings,
            "switches": {name: {"on": on[name], "problem": problem(name, settings, on)} for name in switches.NAMES}}


def turn(name: str, on: bool) -> None:
    if name not in switches.NAMES:
        raise ValueError("Unknown feature.")
    with _lock:
        if on and (reason := problem(name, autopilot.load()["settings"], switches.states())):
            raise ValueError(reason)
        changes = {name: on}
        if not on and name in CHANNELS:
            changes[f"{name}_auto"] = False  # cannot work without its channel
        switches.write(changes)
        if name == "autopilot":
            autopilot.replan()


def switch_off_if_disconnected(name: str) -> None:
    if not CHANNELS[name].status()["connected"]:
        turn(name, False)
