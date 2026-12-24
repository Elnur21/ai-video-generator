"""On/off state of the optional features. Everything is off until someone switches it on."""
from __future__ import annotations

from . import db

NAMES = ("autopilot", "tiktok", "tiktok_auto", "youtube", "youtube_auto")


def states() -> dict[str, bool]:
    saved = db.load("switches")
    return {name: saved.get(name) is True for name in NAMES}


def on(name: str) -> bool:
    return states()[name]


def write(changes: dict[str, bool]) -> None:
    db.save("switches", {**states(), **changes})
