"""The admin password. It is in a file and not in MongoDB: the page that repairs a lost database needs the sign-in too."""
from __future__ import annotations

import json
import secrets
import threading
import time

from werkzeug.security import check_password_hash, generate_password_hash

from . import db
from .common import DATA, write_json
from .logs import log

FILE = DATA / "admin.json"
MIN_LENGTH, MAX_LENGTH = 8, 200
ATTEMPTS, PAUSE_SECONDS = 5, 30
_lock = threading.Lock()
_failures, _blocked_until = 0, 0.0


def _load() -> dict[str, str] | None:
    try:
        text = FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    # Anything else must fail: a damaged file may not reopen the first-time setup to whoever comes next.
    try:
        data = json.loads(text)
        return {"password": data["password"], "key": data["key"]}
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("data/admin.json is damaged. Delete it and restart the studio to choose a new password.") from None


def exists() -> bool:
    with _lock:
        return _load() is not None


def _store(password_hash: str) -> str:
    """Saving always makes a new key, which ends every existing sign-in."""
    key = secrets.token_hex(32)
    write_json(FILE, {"password": password_hash, "key": db.lock(key)})
    return key


def session_key() -> str:
    """The key that signs the cookies. A random one until there is a password, so no cookie is valid before that."""
    with _lock:
        account = _load()
        if not account:
            return secrets.token_hex(32)
        return db.unlock(account["key"]) or _store(account["password"])  # the file came from another computer


def _hash(password: str) -> str:
    if not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        raise ValueError(f"The password must have {MIN_LENGTH} to {MAX_LENGTH} characters.")
    return generate_password_hash(password)


def create(password: str) -> str:
    with _lock:
        if _load():
            raise ValueError("The admin password is already set.")
        key = _store(_hash(password))
    log.info("The admin password was created")
    return key


def _check(password: str) -> dict[str, str]:
    """Call with the lock held, so guesses cannot run side by side."""
    global _failures, _blocked_until
    if time.monotonic() < _blocked_until:
        raise ValueError(f"Too many wrong passwords. Wait {PAUSE_SECONDS} seconds and try again.")
    account = _load()
    if not account:
        raise ValueError("Create the admin password first.")
    if len(password) > MAX_LENGTH or not check_password_hash(account["password"], password):
        _failures += 1
        if _failures >= ATTEMPTS:
            _failures, _blocked_until = 0, time.monotonic() + PAUSE_SECONDS
        raise ValueError("Wrong password.")
    _failures = 0
    return account


def check(password: str) -> None:
    with _lock:
        _check(password)


def change(current: str, new: str) -> str:
    with _lock:
        _check(current)
        key = _store(_hash(new))
    log.info("The admin password was changed")
    return key


def end_sessions() -> str:
    with _lock:
        account = _load()
        return _store(account["password"]) if account else secrets.token_hex(32)
