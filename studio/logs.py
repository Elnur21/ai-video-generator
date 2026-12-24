"""Log files in logs/: info.log, warning.log and error.log. Each can be switched off on the Management page."""
from __future__ import annotations

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from typing import Any

from . import db
from .common import ROOT

FOLDER = ROOT / "logs"
LEVELS = {"info": logging.INFO, "warning": logging.WARNING, "error": logging.ERROR}
MAX_BYTES, OLD_FILES = 5_000_000, 3
settings = dict.fromkeys(LEVELS, True)  # the last known choice, so logging goes on while the database is away
log = logging.getLogger("studio")


class _Formatter(logging.Formatter):
    def formatMessage(self, record: logging.LogRecord) -> str:
        # One line per event: a title or address with a line break cannot fake another entry.
        return super().formatMessage(record).replace("\r", " ").replace("\n", " ")


def _wanted(name: str):
    def check(record: logging.LogRecord) -> bool:
        level = "error" if record.levelno >= logging.ERROR else "warning" if record.levelno >= logging.WARNING else "info"
        return level == name and settings[name]
    return check


def setup() -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    formatter = _Formatter("%(asctime)s %(levelname)s [%(threadName)s] %(message)s")
    handlers: list[logging.Handler] = []
    for name in LEVELS:
        handler = RotatingFileHandler(FOLDER / f"{name}.log", maxBytes=MAX_BYTES, backupCount=OLD_FILES, encoding="utf-8")
        handler.addFilter(_wanted(name))
        handlers.append(handler)
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    for handler in (*handlers, console):
        handler.setFormatter(formatter)
        log.addHandler(handler)
        logging.getLogger("waitress").addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False
    logging.getLogger("waitress").setLevel(logging.WARNING)
    sys.excepthook = lambda *error: log.error("The studio stopped unexpectedly", exc_info=error)
    threading.excepthook = lambda error: log.error(
        "A background task failed", exc_info=(error.exc_type, error.exc_value, error.exc_traceback))


def refresh() -> None:
    """Take over the choice saved in the database."""
    try:
        saved = db.load("logging")
    except db.Unavailable:
        return
    settings.update({name: saved.get(name) is not False for name in LEVELS})


def turn(name: str, on: bool) -> None:
    if name not in LEVELS:
        raise ValueError("Unknown log.")
    refresh()
    changed: dict[str, Any] = {**settings, name: on}
    db.save("logging", changed)
    settings.update(changed)
