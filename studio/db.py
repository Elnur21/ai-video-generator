"""Settings, switches and credentials in MongoDB: one small document per subject in the 'settings' collection.

The local MongoDB has no password, so any program on this computer could read it. Secrets are therefore encrypted
with the Windows account (DPAPI) before they are stored; another account or computer cannot read them.
"""
from __future__ import annotations

import base64
import ctypes
import json
import logging
import re
import threading
from ctypes import wintypes
from typing import Any, Callable

from pymongo import MongoClient
from pymongo.errors import ConfigurationError, InvalidURI, PyMongoError

from .common import DATA, read_json, write_json

LOCAL_URL = "mongodb://127.0.0.1:27017"
URL_FILE = DATA / "database.json"  # the only setting that cannot be in the database itself
NAME = "local_ai_studio"
SECRET = ("client_secret", "token")
OFFLINE = "The database (MongoDB) is not reachable. Start the studio with start.ps1, or check the address on the Management page."

_lock = threading.RLock()
_opened: tuple[str, MongoClient] | None = None
_reachable = True
log = logging.getLogger("studio")


class Unavailable(RuntimeError):
    pass


# --- encryption ---------------------------------------------------------------

class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def _dpapi(function: str, data: bytes) -> bytes:
    crypt32, kernel32 = ctypes.WinDLL("crypt32", use_last_error=True), ctypes.WinDLL("kernel32")
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    source, result = _Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char))), _Blob()
    if not getattr(crypt32, function)(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):  # 1: never ask
        raise OSError(ctypes.get_last_error(), "Windows could not encrypt or decrypt a secret")
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel32.LocalFree(result.data)


def lock(value: Any) -> str:
    return base64.b64encode(_dpapi("CryptProtectData", json.dumps(value).encode())).decode()


def unlock(text: str) -> Any:
    """None when it was locked by another Windows account or computer: the secret must be entered again."""
    try:
        return json.loads(_dpapi("CryptUnprotectData", base64.b64decode(text)))
    except (OSError, ValueError):
        return None


# --- connection ---------------------------------------------------------------

def _url() -> str:
    saved = (read_json(URL_FILE, {}) or {}).get("url")
    if not saved:
        return LOCAL_URL
    url = unlock(saved)
    if not url:
        raise Unavailable("The saved database address cannot be read by this Windows account. Enter it again on the Management page.")
    return url


def _client(url: str) -> MongoClient:
    # journal: a confirmed write survives a crash, which the once-a-day mark relies on.
    return MongoClient(url, serverSelectionTimeoutMS=2000 if url == LOCAL_URL else 6000, journal=True, appname="local-ai-studio")


def _collection() -> Any:
    global _opened
    with _lock:
        url = _url()
        if not _opened or _opened[0] != url:
            if _opened:
                _opened[1].close()
            _opened = (url, _client(url))
        return _opened[1][NAME]["settings"]


def _ask(action: Callable[[Any], Any]) -> Any:
    global _reachable
    try:
        result = action(_collection())
        if not _reachable:
            _reachable = True
            log.info("The database is reachable again")
        return result
    except PyMongoError as exc:
        if _reachable:  # once per outage; the panel asks every few seconds
            _reachable = False
            log.warning("The database is not reachable (%s)", type(exc).__name__)  # its text can hold the address
        raise Unavailable(OFFLINE) from None


def load(name: str) -> dict[str, Any]:
    found = _ask(lambda settings: settings.find_one({"_id": name})) or {}
    found.pop("_id", None)
    for key in SECRET:
        if key in found and (value := unlock(found.pop(key))) is not None:
            found[key] = value
    return found


def save(name: str, data: dict[str, Any]) -> None:
    stored = {key: lock(value) if key in SECRET else value for key, value in data.items()}
    _ask(lambda settings: settings.replace_one({"_id": name}, stored, upsert=True))


def status() -> dict[str, Any]:
    try:
        url = _url()
        shown = re.sub(r"//.*@", "//***@", url).split("?")[0]  # never show the password
        _ask(lambda settings: settings.database.command("ping"))
        return {"online": True, "local": url == LOCAL_URL, "address": shown, "error": None}
    except Unavailable as exc:
        return {"online": False, "local": not URL_FILE.is_file(), "address": "", "error": str(exc)}


def use(url: str) -> None:
    """Switch to another MongoDB (empty: the local one). An empty database receives the current settings."""
    url = url or LOCAL_URL
    if not re.match(r"mongodb(\+srv)?://\S+$", url):
        raise ValueError("The address must start with mongodb:// or mongodb+srv://")
    # Not under the lock: an unreachable address takes seconds, and the rest of the panel must keep working.
    client = None
    try:
        client = _client(url)
        target = client[NAME]["settings"]
        if url != _saved_url() and not target.find_one():
            try:
                current = list(_collection().find())
            except (Unavailable, PyMongoError):
                current = []  # the old database is gone; start fresh
            if current:
                target.insert_many(current)
    except (InvalidURI, ConfigurationError, ValueError):
        raise ValueError("This is not a valid MongoDB address. Special characters in the password must be percent-encoded.") from None
    except PyMongoError:
        raise ValueError("Could not connect to this database. Check the address, user, password and network access. Nothing was changed.") from None
    finally:
        if client:
            client.close()
    if url == LOCAL_URL:
        URL_FILE.unlink(missing_ok=True)
    else:
        write_json(URL_FILE, {"url": lock(url)})


def _saved_url() -> str | None:
    try:
        return _url()
    except Unavailable:
        return None
