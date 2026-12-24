"""YouTube: connect the user's own Google Cloud app and upload finished films (YouTube Data API v3).

Keys and tokens are stored encrypted in MongoDB (see db.py) and are never sent to the page.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

from . import db, library, switches
from .common import now, read_json

REDIRECT_URI = "http://127.0.0.1:8765/youtube/callback/"
AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
OAUTH = "https://oauth2.googleapis.com"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPE = "https://www.googleapis.com/auth/youtube.upload"  # may only upload; cannot read or delete anything
PRIVACY = ("private", "unlisted", "public")
CHUNK = 32 * 256 * 1024  # YouTube requires multiples of 256 KB
ATTEMPTS = 6
RETRY_SECONDS = 2
EXPLAIN = {
    "youtubeSignupRequired": "This Google account has no YouTube channel yet. Create one on youtube.com first.",
    "uploadLimitExceeded": "This channel has reached YouTube's daily upload limit. Try again tomorrow.",
    "quotaExceeded": "Your Google Cloud app has used up today's YouTube quota. Try again tomorrow.",
    "rateLimitExceeded": "Too many requests to YouTube. Wait a minute and try again.",
    "authError": "Google no longer accepts the connection. Connect again.",
    "accessNotConfigured": "Switch on 'YouTube Data API v3' for your project in the Google Cloud console.",
    "insufficientPermissions": "The YouTube connection lacks the upload permission. Connect again and allow it.",
}

_lock = threading.RLock()
_pending: dict[str, Any] = {}


def _load() -> dict[str, Any]:
    return db.load("youtube")


def status() -> dict[str, Any]:
    data = _load()
    return {"client_id": data.get("client_id", ""), "configured": bool(data.get("client_secret")),
            "connected": bool(data.get("token")), "redirect_uri": REDIRECT_URI}


def configure(client_id: str, client_secret: str) -> None:
    with _lock:
        data = _load()
        if not client_id.endswith(".apps.googleusercontent.com"):
            raise ValueError("This is not a Google client ID. It ends with .apps.googleusercontent.com")
        secret = client_secret or (data.get("client_secret", "") if data.get("client_id") == client_id else "")
        if not secret:
            raise ValueError("Enter the client secret of your Google app.")
        if (client_id, secret) != (data.get("client_id"), data.get("client_secret")):
            db.save("youtube", {"client_id": client_id, "client_secret": secret})


def begin_login() -> str:
    data = _load()
    if not data.get("client_secret"):
        raise ValueError("Save your Google app keys first.")
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    with _lock:
        _pending.clear()
        _pending.update(state=state, verifier=verifier, until=time.time() + 900)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return AUTHORIZE_URL + "?" + urlencode({
        "client_id": data["client_id"], "response_type": "code", "redirect_uri": REDIRECT_URI, "scope": SCOPE, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256", "access_type": "offline",
        "prompt": "select_account consent",  # choose the account or channel; consent also makes Google send a refresh token
    })


def finish_login(query: dict[str, str]) -> None:
    with _lock:
        pending = dict(_pending)
        if not pending or time.time() > pending["until"] or not hmac.compare_digest(
                query.get("state", "").encode(), pending["state"].encode()):
            raise ValueError("This YouTube sign-in has expired or was not started here. Press Connect again.")
        _pending.clear()
        if query.get("error") == "access_denied":
            raise ValueError("The connection was not allowed on Google's page. Press Connect and choose Allow. "
                             "If Google blocked you: use the account that created the project, or add it as a test user.")
        if query.get("error") or not query.get("code"):
            raise ValueError(f"YouTube did not connect: {query.get('error') or 'no code received'}")
        result = _token(grant_type="authorization_code", code=query["code"], redirect_uri=REDIRECT_URI,
                        code_verifier=pending["verifier"])
        if SCOPE not in result.get("scope", "").split() or not result.get("refresh_token"):
            raise ValueError("Google did not grant the upload permission. Connect again and tick it if Google shows a box.")
        _store(result)


def disconnect(forget_app: bool = False) -> None:
    with _lock:
        data = _load()
        token = data.pop("token", None)
        db.save("youtube", {} if forget_app else data)
    if token:
        try:
            requests.post(f"{OAUTH}/revoke", data={"token": token["refresh_token"]}, timeout=30)
        except requests.RequestException:
            pass  # offline; the local copy is gone either way


def _token(**fields: str) -> dict[str, Any]:
    app = _load()
    try:
        answer = requests.post(f"{OAUTH}/token", timeout=30, data={
            "client_id": app["client_id"], "client_secret": app["client_secret"], **fields})
        result = answer.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError("Could not reach Google. Check the internet connection.") from None
    if result.get("error") == "invalid_grant" and fields["grant_type"] == "refresh_token":
        app.pop("token", None)
        db.save("youtube", app)
        raise RuntimeError("The YouTube connection has expired. Connect again on the Management page. "
                           "(Google ends it after 7 days while your app's status is 'Testing'.)")
    if result.get("error") == "invalid_client":
        raise RuntimeError("Google does not know these app keys. Copy the client ID and secret again.")
    if not answer.ok or not result.get("access_token"):
        raise RuntimeError(f"Google refused the sign-in: {result.get('error_description') or result.get('error') or answer.status_code}")
    return result


def _store(result: dict[str, Any]) -> None:
    data = _load()
    refresh = result.get("refresh_token") or (data.get("token") or {}).get("refresh_token")
    db.save("youtube", {**data, "token": {"access_token": result["access_token"], "refresh_token": refresh,
                                        "expires_at": time.time() + int(result.get("expires_in", 0))}})


def access_token() -> str:
    with _lock:
        token = _load().get("token")
        if not token:
            raise RuntimeError("YouTube is not connected. Connect it on the Management page.")
        if token["expires_at"] - 300 < time.time():
            _store(_token(grant_type="refresh_token", refresh_token=token["refresh_token"]))
        return _load()["token"]["access_token"]


def _start_session(body: dict[str, Any], size: int) -> str:
    """The address the file is then sent to. No video exists on YouTube before the file has arrived there."""
    try:
        started = requests.post(UPLOAD_URL, params={"uploadType": "resumable", "part": ",".join(body)}, json=body, timeout=60, headers={
            "Authorization": f"Bearer {access_token()}", "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": "video/mp4"})
    except requests.RequestException:
        raise RuntimeError("Could not reach YouTube. Check the internet connection.") from None
    if not started.ok or "Location" not in started.headers:
        raise _refusal(started)
    return started.headers["Location"]


def test() -> str:
    """Start an upload and never send the file: this checks the sign-in, the API switch and the channel together."""
    _start_session({"snippet": {"title": "Connection test"}, "status": {"privacyStatus": "private"}}, 1000)
    return "YouTube works: it accepts uploads from this studio. Nothing was uploaded."


def _tags(caption: str) -> list[str]:
    """The first hashtags; YouTube allows 500 characters for all together."""
    tags = list(dict.fromkeys(re.findall(r"#(\w+)", caption)))[:10]
    while len(",".join(tags)) > 500:
        tags.pop()
    return tags


def _refusal(answer: requests.Response) -> RuntimeError:
    try:
        error = answer.json()["error"]
        reason = (error.get("errors") or [{}])[0].get("reason", "")
        return RuntimeError(EXPLAIN.get(reason) or f"YouTube refused: {error.get('message') or reason}")
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return RuntimeError(f"YouTube refused the request ({answer.status_code}).")


def check_request(settings: dict[str, Any]) -> None:
    if not switches.on("youtube"):
        raise ValueError("YouTube is switched off. Switch it on on the Management page.")
    check_settings(settings)


def check_settings(settings: dict[str, Any]) -> None:
    if not status()["connected"]:
        raise ValueError("Connect YouTube first.")
    if settings["privacy"] not in PRIVACY:
        raise ValueError("Choose who can see the YouTube video.")
    if settings["kids"] not in ("yes", "no"):
        raise ValueError("Choose whether the video is made for kids. YouTube requires an answer.")


def _upload(job: Any, video: Path, session: str) -> dict[str, Any]:
    """Send the file in pieces. After a lost connection it asks YouTube what arrived, so nothing is uploaded twice."""
    size, sent, failures, ask = video.stat().st_size, 0, 0, False
    with video.open("rb") as handle:
        while True:
            job.update("Uploading to YouTube...", 0.05 + 0.9 * sent / size)
            handle.seek(sent)
            data = b"" if ask else handle.read(CHUNK)
            token, wait = access_token(), 0.0  # asked each time, because a long upload can outlive one token
            span = f"bytes */{size}" if ask else f"bytes {sent}-{sent + len(data) - 1}/{size}"
            try:
                answer = requests.put(session, data=data, timeout=600, allow_redirects=False,
                                      headers={"Authorization": f"Bearer {token}", "Content-Range": span, "Content-Length": str(len(data)), "Content-Type": "video/mp4"})
            except requests.RequestException:  # its text holds the secret upload address
                answer = None
            if answer is not None and answer.status_code in (200, 201):
                return answer.json()
            if answer is not None and answer.status_code == 308:
                match = re.fullmatch(r"bytes=0-(\d+)", answer.headers.get("Range", ""))
                arrived = int(match[1]) + 1 if match else 0
                failures = 0 if arrived > sent else failures + 1
                sent, ask = arrived, False
            elif answer is None or answer.status_code in (500, 502, 503, 504):
                failures, ask = failures + 1, True
                after = answer.headers.get("Retry-After", "") if answer is not None else ""
                wait = min(int(after), 300) if after.isdigit() else 0.0
            elif answer.status_code == 404:
                raise RuntimeError("YouTube has closed this upload because it took too long. Send the film again.")
            else:
                raise _refusal(answer)
            if failures >= ATTEMPTS:
                raise RuntimeError("The upload to YouTube was interrupted too often.")
            if failures:
                time.sleep(max(wait, RETRY_SECONDS * 2 ** (failures - 1)))


def publish(job: Any, project_id: str, settings: dict[str, Any]) -> dict[str, Any]:
    """settings: privacy, kids ('yes' or 'no'), caption."""
    check_request(settings)
    folder = library.project_dir(project_id)
    video = folder / "video.mp4"
    clean = lambda text: re.sub(r"[<>]", "", text).strip()  # YouTube refuses these two characters
    title = clean((read_json(folder / "story.json", {}) or {}).get("title") or settings["caption"].split("\n")[0])[:100] or project_id
    body = {
        "snippet": {"title": title, "description": clean(settings["caption"]).encode()[:5000].decode(errors="ignore"), "tags": _tags(settings["caption"])},
        "status": {"privacyStatus": settings["privacy"], "selfDeclaredMadeForKids": settings["kids"] == "yes", "containsSyntheticMedia": True},
        "paidProductPlacementDetails": {"hasPaidProductPlacement": False},
    }
    job.update("Contacting YouTube...", 0.02)
    session = _start_session(body, video.stat().st_size)

    post = {"publish_id": secrets.token_hex(8), "platform": "YouTube", "at": now(), "mode": "upload", "privacy": settings["privacy"], "status": "sending"}
    library.record_post(project_id, post)
    try:
        result = _upload(job, video, session)
        actual = (result.get("status") or {}).get("privacyStatus") or settings["privacy"]
        post.update(status="posted", privacy=actual, url=f"https://youtu.be/{result['id']}")
        note = "" if actual == settings["privacy"] else f" YouTube set it to {actual}, as your channel settings require."
        job.update(f"Uploaded to YouTube: {post['url']}.{note}")
        return {"project": project_id, "status": "posted", "url": post["url"]}
    finally:
        if post["status"] == "sending":
            post["status"] = "failed"
        library.record_post(project_id, post)
