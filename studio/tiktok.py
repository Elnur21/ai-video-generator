"""TikTok: connect the user's own developer app and send finished films (Login Kit + Content Posting API).

Keys and tokens are stored encrypted in MongoDB (see db.py) and are never sent to the page.
TikTok answers some errors with HTTP 200, so the body is always checked.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

from . import db, library, switches
from .common import now

REDIRECT_URI = "http://127.0.0.1:8765/tiktok/callback/"
AUTHORIZE_URL = "https://www.tiktok.com/v2/auth/authorize/"
API = "https://open.tiktokapis.com/v2"
PRIVACY = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY")
SCOPES = {"draft": "video.upload", "direct": "video.publish"}
WHOLE_UPLOAD = 50_000_000  # larger files are sent in chunks (TikTok allows 5 to 64 MB each)
CHUNK = 10_000_000
TRANSIENT = ("rate_limit_exceeded", "internal_error")
CAPTION_UNITS = 2200  # counted in UTF-16, so an emoji is two
POLL_SECONDS = 5
POLL_LIMIT = 600
EXPLAIN = {
    "unaudited_client_can_only_post_to_private_accounts":
        "TikTok has not audited your developer app, so it can only post 'Only me' videos to an account that is set to private.",
    "spam_risk_too_many_posts": "TikTok's daily posting limit for this account is reached. Try again tomorrow.",
    "spam_risk_too_many_pending_share": "There are already 5 unfinished drafts in TikTok from the last 24 hours. Finish some in the app first.",
    "spam_risk_user_banned_from_posting": "TikTok does not currently allow this account to post.",
    "reached_active_user_cap": "Your TikTok developer app has reached its daily user limit.",
    "privacy_level_option_mismatch": "This account does not allow the chosen audience.",
    "scope_not_authorized": "The TikTok connection lacks this permission. Connect again with it switched on.",
    "access_token_invalid": "TikTok no longer accepts the connection. Connect again.",
    "invalid_client": "TikTok does not know these app keys. Copy the client key and secret again. A sandbox has its own keys.",
    "access_denied": "The connection was not allowed on TikTok's page. Press Connect and choose Authorize. "
                     "With a sandbox app, the account must first be added under Target users.",
    "rate_limit_exceeded": "Too many requests to TikTok. Wait a minute and try again.",
    "url_ownership_unverified": "TikTok wants the web addresses of your developer app verified first (URL properties in the TikTok portal).",
    "file_format_check_failed": "TikTok does not accept the format of this video.",
    "duration_check_failed": "The film is too short or too long for this TikTok account.",
    "frame_rate_check_failed": "TikTok does not accept the frame rate of this video.",
    "picture_size_check_failed": "TikTok does not accept the picture size of this video.",
    "auth_removed": "The connection was removed in TikTok while the video was being processed. Connect again.",
    "spam_risk": "TikTok's spam protection refused the post. Try again tomorrow.",
    "spam_risk_text": "TikTok's spam protection refused the post text. Change it and try again.",
}

_lock = threading.RLock()  # a refresh token works once, so two jobs must never refresh together
_pending: dict[str, Any] = {}


def _load() -> dict[str, Any]:
    return db.load("tiktok")


def status() -> dict[str, Any]:
    data = _load()
    token = data.get("token") or {}
    scopes = token.get("scope", "").split(",")
    return {
        "client_key": data.get("client_key", ""), "configured": bool(data.get("client_key") and data.get("client_secret")),
        "connected": bool(token) and token.get("refresh_expires_at", 0) > time.time(),
        "can": {mode: scope in scopes for mode, scope in SCOPES.items()}, "redirect_uri": REDIRECT_URI,
    }


def configure(client_key: str, client_secret: str) -> None:
    with _lock:
        data = _load()
        secret = client_secret or (data.get("client_secret", "") if data.get("client_key") == client_key else "")
        if not secret:
            raise ValueError("Enter the client secret of your TikTok app.")
        if (client_key, secret) != (data.get("client_key"), data.get("client_secret")):
            db.save("tiktok", {"client_key": client_key, "client_secret": secret})  # old tokens belong to the old app


def begin_login(direct: bool) -> str:
    """The TikTok page where the user approves the connection."""
    data = _load()
    if not data.get("client_secret"):
        raise ValueError("Save your TikTok app keys first.")
    verifier = secrets.token_urlsafe(48)
    with _lock:
        _pending.clear()
        _pending.update(state=secrets.token_urlsafe(24), verifier=verifier, until=time.time() + 900)
        state = _pending["state"]
    return AUTHORIZE_URL + "?" + urlencode({
        "client_key": data["client_key"], "response_type": "code", "redirect_uri": REDIRECT_URI, "state": state,
        "scope": ",".join(["user.info.basic", "video.upload"] + (["video.publish"] if direct else [])),
        # TikTok's desktop login wants the challenge in hex, unlike the usual base64url.
        "code_challenge": hashlib.sha256(verifier.encode()).hexdigest(), "code_challenge_method": "S256",
    })


def finish_login(query: dict[str, str]) -> None:
    with _lock:
        pending = dict(_pending)
        if not pending or time.time() > pending["until"] or not hmac.compare_digest(
                query.get("state", "").encode(), pending["state"].encode()):
            raise ValueError("This TikTok sign-in has expired or was not started here. Press Connect again.")
        _pending.clear()
        if query.get("error") or not query.get("code"):
            raise ValueError(EXPLAIN.get(query.get("error", ""))
                             or f"TikTok did not connect: {query.get('error_description') or query.get('error') or 'no code received'}")
        result = _oauth("token", grant_type="authorization_code", code=query["code"], redirect_uri=REDIRECT_URI,
                        code_verifier=pending["verifier"])
        if not set(result.get("scope", "").split(",")) & set(SCOPES.values()):  # each permission can be refused on TikTok's page
            raise ValueError("TikTok did not grant the upload permission. Connect again and leave it switched on.")
        _store_token(result)


def disconnect(forget_app: bool = False) -> None:
    with _lock:
        data = _load()
        token = data.pop("token", None)
        db.save("tiktok", {} if forget_app else data)
        if token:
            try:
                _oauth("revoke", data, token=token["access_token"])
            except RuntimeError:
                pass  # already expired or offline; the local copy is gone either way


def _oauth(action: str, app: dict[str, Any] | None = None, **fields: str) -> dict[str, Any]:
    app = app or _load()
    try:
        answer = requests.post(f"{API}/oauth/{action}/", timeout=30, data={
            "client_key": app["client_key"], "client_secret": app["client_secret"], **fields})
        result = answer.json() if answer.content else {}
    except (requests.RequestException, ValueError):
        raise RuntimeError("Could not reach TikTok. Check the internet connection.") from None
    if result.get("error"):
        raise TikTokError(str(result["error"]), EXPLAIN.get(result["error"]) or f"TikTok refused the sign-in: {result.get('error_description') or result['error']}")
    if not answer.ok:
        raise RuntimeError(f"TikTok sign-in failed ({answer.status_code}).")
    return result


class TikTokError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _store_token(result: dict[str, Any]) -> None:
    if not result.get("access_token") or not result.get("refresh_token"):
        raise RuntimeError("TikTok returned an incomplete sign-in.")
    db.save("tiktok", {**_load(), "token": {
        "access_token": result["access_token"], "refresh_token": result["refresh_token"],
        "open_id": result.get("open_id"), "scope": result.get("scope", ""),
        "expires_at": time.time() + int(result.get("expires_in", 0)),
        "refresh_expires_at": time.time() + int(result.get("refresh_expires_in", 0)),
    }})


def access_token() -> str:
    with _lock:
        token = _load().get("token")
        if not token:
            raise RuntimeError("TikTok is not connected. Connect it on the Management page.")
        if token["expires_at"] - 300 > time.time():
            return token["access_token"]
        try:
            _store_token(_oauth("token", grant_type="refresh_token", refresh_token=token["refresh_token"]))
        except TikTokError as exc:
            if exc.code == "invalid_grant":
                data = _load()
                data.pop("token", None)
                db.save("tiktok", data)
                raise RuntimeError("The TikTok connection has expired. Connect again on the Management page.") from None
            raise
        return _load()["token"]["access_token"]


def _call(path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    token = access_token()
    try:
        if path == "user/info":
            answer = requests.get(f"{API}/user/info/", params={"fields": "display_name"}, timeout=60, headers={"Authorization": f"Bearer {token}"})
        else:
            answer = requests.post(f"{API}/post/publish/{path}/", json=payload or {}, timeout=60, headers={
                "Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"})
        result = answer.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError("Could not reach TikTok. Check the internet connection.") from None
    error = result.get("error") or {}
    code = error.get("code", "ok" if answer.ok else str(answer.status_code))
    if code == "ok" and not answer.ok:
        code = str(answer.status_code)
    if code != "ok":
        raise TikTokError(code, EXPLAIN.get(code) or f"TikTok refused: {error.get('message') or code}")
    return result.get("data") or {}


def test() -> str:
    """Ask TikTok whose account this is. Nothing is posted."""
    return f"TikTok works. Connected account: {_call('user/info')['user']['display_name']}."


def creator_info() -> dict[str, Any]:
    info = _call("creator_info/query")
    return {key: info.get(key) for key in (
        "creator_username", "creator_nickname", "privacy_level_options", "comment_disabled", "duet_disabled",
        "stitch_disabled", "max_video_post_duration_sec")}


def video_seconds(video: Path) -> float:
    probe = shutil.which("ffprobe")
    if not probe:
        raise RuntimeError("FFprobe was not found. Run setup.ps1 again.")
    result = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(video)],
                            capture_output=True, text=True, timeout=60, check=False)
    try:
        return float(result.stdout.strip())
    except ValueError:
        raise RuntimeError("The film cannot be read.") from None


def chunks(size: int) -> list[tuple[int, int]]:
    """Byte ranges (first, last). A small remainder joins the last chunk, as TikTok requires."""
    if size <= WHOLE_UPLOAD:
        return [(0, size - 1)]
    count = size // CHUNK
    return [(i * CHUNK, size - 1 if i == count - 1 else (i + 1) * CHUNK - 1) for i in range(count)]


def _send_file(job: Any, video: Path, upload_url: str) -> None:
    size, parts = video.stat().st_size, chunks(video.stat().st_size)
    with video.open("rb") as handle:
        for number, (first, last) in enumerate(parts):
            job.update("Uploading to TikTok...", 0.1 + 0.6 * number / len(parts))
            try:
                answer = requests.put(upload_url, data=handle.read(last - first + 1), timeout=600, headers={
                    "Content-Type": "video/mp4", "Content-Range": f"bytes {first}-{last}/{size}"})
            except requests.RequestException:  # its text holds the secret upload address
                raise RuntimeError("The upload to TikTok was interrupted.") from None
            if answer.status_code not in (200, 201, 206):
                raise RuntimeError(f"TikTok did not accept the upload ({answer.status_code}).")


def check_request(settings: dict[str, Any]) -> None:
    if not switches.on("tiktok"):
        raise ValueError("TikTok is switched off. Switch it on on the Management page.")
    check_settings(settings)


def check_settings(settings: dict[str, Any]) -> None:
    """Refuse early what TikTok would refuse after the upload."""
    current = status()
    if not current["connected"]:
        raise ValueError("Connect TikTok first.")
    if settings["mode"] not in SCOPES:
        raise ValueError("Choose a draft or a direct post.")
    if not current["can"][settings["mode"]]:
        raise ValueError(EXPLAIN["scope_not_authorized"])
    if settings["mode"] == "direct" and settings["privacy"] not in PRIVACY:
        raise ValueError("Choose who can see the video.")
    if settings["mode"] == "direct" and len(settings.get("caption", "").encode("utf-16-le")) // 2 > CAPTION_UNITS:
        raise ValueError(f"The post text is too long for TikTok ({CAPTION_UNITS} characters; an emoji counts as two).")


def publish(job: Any, project_id: str, settings: dict[str, Any]) -> dict[str, Any]:
    """settings: mode, privacy, caption, comments, duet, stitch. Never retried by itself: that could post twice."""
    check_request(settings)
    video = library.project_dir(project_id) / "video.mp4"
    size, parts = video.stat().st_size, chunks(video.stat().st_size)
    source = {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": size if len(parts) == 1 else CHUNK, "total_chunk_count": len(parts)}
    if settings["mode"] == "direct":
        job.update("Checking the TikTok account...", 0.05)
        creator = creator_info()
        if settings["privacy"] not in (creator["privacy_level_options"] or []):
            raise RuntimeError(EXPLAIN["privacy_level_option_mismatch"])
        limit = creator["max_video_post_duration_sec"]
        if limit and video_seconds(video) > limit:
            raise RuntimeError(f"The film is longer than this account may post ({limit} s).")
        started = _call("video/init", {"source_info": source, "post_info": {
            "title": settings["caption"], "privacy_level": settings["privacy"], "is_aigc": True,
            "disable_comment": bool(creator["comment_disabled"]) or not settings["comments"],
            "disable_duet": bool(creator["duet_disabled"]) or not settings["duet"],
            "disable_stitch": bool(creator["stitch_disabled"]) or not settings["stitch"],
            "brand_content_toggle": False, "brand_organic_toggle": False,
        }})
    else:
        started = _call("inbox/video/init", {"source_info": source})

    post = {"publish_id": started["publish_id"], "platform": "TikTok", "at": now(), "mode": settings["mode"],
            "privacy": settings["privacy"] if settings["mode"] == "direct" else None, "status": "sending"}
    library.record_post(project_id, post)
    try:
        _send_file(job, video, started["upload_url"])
        post["status"] = "processing"
        library.record_post(project_id, post)
        job.update("TikTok is processing the video...", 0.75)
        deadline = time.monotonic() + POLL_LIMIT
        while time.monotonic() < deadline:
            try:
                result = _call("status/fetch", {"publish_id": post["publish_id"]})
            except RuntimeError as exc:
                # TikTok already has the video: a short network problem must not make this look failed and be sent twice.
                if isinstance(exc, TikTokError) and exc.code not in TRANSIENT and not exc.code.startswith("5"):
                    raise
                result = {}
            if result.get("status") == "FAILED":
                post["status"] = "failed"
                reason = result.get("fail_reason") or "unknown reason"
                raise RuntimeError(f"TikTok could not publish the video: {EXPLAIN.get(reason, reason)}")
            if result.get("status") in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"):
                post["status"] = "posted" if result["status"] == "PUBLISH_COMPLETE" else "in your TikTok inbox"
                job.update("Posted on TikTok." if post["status"] == "posted" else "Sent. Open TikTok and finish the draft from your inbox.")
                return {"project": project_id, "status": post["status"]}
            time.sleep(POLL_SECONDS)
            job.update()  # stops here if the job was cancelled
        job.update("TikTok is still processing the video. Check the TikTok app.")
        return {"project": project_id, "status": post["status"]}
    except Exception:
        if post["status"] == "sending":
            post["status"] = "failed"
        raise
    finally:
        library.record_post(project_id, post)
