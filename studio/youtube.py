"""
Minimal YouTube Data API v3 client (OAuth2 + resumable upload) using httpx.

Setup (once): Google Cloud console -> enable "YouTube Data API v3" -> OAuth consent screen
-> Credentials -> OAuth client ID (type "Web application") with the redirect URI shown in
Studio's Settings page. Paste the client ID/secret into Studio and click Connect.
"""

from __future__ import annotations

import os
import time
import urllib.parse
from pathlib import Path
from typing import Callable, Optional

import httpx

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3"
SCOPES = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube"
CHUNK = 8 * 1024 * 1024  # multiple of 256 KiB


class YouTubeError(RuntimeError):
    pass


def _err(r: httpx.Response) -> str:
    try:
        j = r.json()
        e = j.get("error")
        if isinstance(e, dict):
            reasons = ",".join(x.get("reason", "") for x in e.get("errors", []))
            return f"{r.status_code} {e.get('message', '')} {reasons}".strip()
        return f"{r.status_code} {j.get('error_description') or e}"
    except Exception:
        return f"{r.status_code} {r.text[:300]}"


class YouTube:
    def __init__(self, store):
        self.store = store

    # ------------------------------------------------------------ config
    @property
    def client(self) -> dict:
        c = self.store.get_setting("yt_client") or {}
        if not c.get("client_id") and os.environ.get("YOUTUBE_CLIENT_ID"):
            c = {"client_id": os.environ["YOUTUBE_CLIENT_ID"], "client_secret": os.environ.get("YOUTUBE_CLIENT_SECRET", "")}
        return c

    @property
    def token(self) -> dict:
        return self.store.get_setting("yt_token") or {}

    def configured(self) -> bool:
        return bool(self.client.get("client_id") and self.client.get("client_secret"))

    def connected(self) -> bool:
        return bool(self.token.get("refresh_token"))

    def auth_url(self, redirect_uri: str, state: str) -> str:
        return AUTH_URL + "?" + urllib.parse.urlencode({
            "client_id": self.client["client_id"], "redirect_uri": redirect_uri, "response_type": "code",
            "scope": SCOPES, "access_type": "offline", "prompt": "consent", "include_granted_scopes": "true",
            "state": state,
        })

    def exchange(self, code: str, redirect_uri: str):
        r = httpx.post(TOKEN_URL, data={
            "code": code, "client_id": self.client["client_id"], "client_secret": self.client["client_secret"],
            "redirect_uri": redirect_uri, "grant_type": "authorization_code"}, timeout=30)
        if r.status_code != 200:
            raise YouTubeError(f"token exchange failed: {_err(r)}")
        j = r.json()
        tok = {"access_token": j["access_token"], "expires_at": time.time() + j.get("expires_in", 3600) - 60,
               "refresh_token": j.get("refresh_token") or self.token.get("refresh_token")}
        self.store.set_setting("yt_token", tok)
        self.store.set_setting("yt_channel", self.channel())

    def access_token(self) -> str:
        tok = self.token
        if not tok.get("refresh_token"):
            raise YouTubeError("YouTube is not connected (Settings → YouTube)")
        if tok.get("access_token") and tok.get("expires_at", 0) > time.time():
            return tok["access_token"]
        r = httpx.post(TOKEN_URL, data={
            "client_id": self.client["client_id"], "client_secret": self.client["client_secret"],
            "refresh_token": tok["refresh_token"], "grant_type": "refresh_token"}, timeout=30)
        if r.status_code != 200:
            raise YouTubeError(f"token refresh failed (reconnect YouTube): {_err(r)}")
        j = r.json()
        tok.update(access_token=j["access_token"], expires_at=time.time() + j.get("expires_in", 3600) - 60)
        self.store.set_setting("yt_token", tok)
        return tok["access_token"]

    def _h(self, **extra):
        return {"Authorization": f"Bearer {self.access_token()}", **extra}

    def disconnect(self):
        tok = self.token.get("refresh_token")
        if tok:
            try:
                httpx.post("https://oauth2.googleapis.com/revoke", params={"token": tok}, timeout=15)
            except httpx.HTTPError:
                pass
        self.store.set_setting("yt_token", None)
        self.store.set_setting("yt_channel", None)

    # --------------------------------------------------------------- API
    def channel(self) -> Optional[dict]:
        r = httpx.get(f"{API}/channels", params={"part": "snippet,statistics", "mine": "true"}, headers=self._h(), timeout=30)
        if r.status_code != 200:
            raise YouTubeError(_err(r))
        items = r.json().get("items", [])
        if not items:
            return None
        c = items[0]
        return {"id": c["id"], "title": c["snippet"]["title"],
                "thumbnail": c["snippet"].get("thumbnails", {}).get("default", {}).get("url"),
                "subscribers": c.get("statistics", {}).get("subscriberCount"),
                "videos": c.get("statistics", {}).get("videoCount")}

    def playlists(self) -> list:
        r = httpx.get(f"{API}/playlists", params={"part": "snippet,status", "mine": "true", "maxResults": 50},
                      headers=self._h(), timeout=30)
        if r.status_code != 200:
            raise YouTubeError(_err(r))
        return [{"id": p["id"], "title": p["snippet"]["title"], "privacy": p["status"]["privacyStatus"]}
                for p in r.json().get("items", [])]

    def create_playlist(self, title: str, description: str, privacy: str) -> str:
        r = httpx.post(f"{API}/playlists", params={"part": "snippet,status"}, headers=self._h(), timeout=30, json={
            "snippet": {"title": title[:150], "description": _clean(description)[:5000]},
            "status": {"privacyStatus": privacy}})
        if r.status_code not in (200, 201):
            raise YouTubeError(f"create playlist: {_err(r)}")
        return r.json()["id"]

    def add_to_playlist(self, playlist_id: str, video_id: str):
        r = httpx.post(f"{API}/playlistItems", params={"part": "snippet"}, headers=self._h(), timeout=30, json={
            "snippet": {"playlistId": playlist_id, "resourceId": {"kind": "youtube#video", "videoId": video_id}}})
        if r.status_code not in (200, 201):
            raise YouTubeError(f"add to playlist: {_err(r)}")

    def set_thumbnail(self, video_id: str, image: Path):
        ctype = "image/png" if image.suffix.lower() == ".png" else "image/jpeg"
        r = httpx.post(f"{UPLOAD}/thumbnails/set", params={"videoId": video_id},
                       headers=self._h(**{"Content-Type": ctype}), content=image.read_bytes(), timeout=120)
        if r.status_code != 200:
            raise YouTubeError(f"thumbnail: {_err(r)}")

    def video_status(self, video_id: str) -> Optional[dict]:
        r = httpx.get(f"{API}/videos", params={"part": "status,processingDetails,contentDetails", "id": video_id},
                      headers=self._h(), timeout=30)
        if r.status_code != 200:
            raise YouTubeError(_err(r))
        items = r.json().get("items", [])
        return items[0] if items else None

    def upload(self, video: Path, meta: dict, on_progress: Optional[Callable[[float], None]] = None) -> str:
        """Resumable upload with retries. meta = {snippet:..., status:...}. Returns video id."""
        size = video.stat().st_size
        r = httpx.post(f"{UPLOAD}/videos", params={"uploadType": "resumable", "part": "snippet,status"},
                       headers=self._h(**{"Content-Type": "application/json; charset=UTF-8",
                                          "X-Upload-Content-Length": str(size),
                                          "X-Upload-Content-Type": "video/mp4"}),
                       json=meta, timeout=60)
        if r.status_code != 200 or "location" not in r.headers:
            raise YouTubeError(f"start upload: {_err(r)}")
        url = r.headers["location"]
        pos, retries = 0, 0
        with open(video, "rb") as f, httpx.Client(timeout=httpx.Timeout(300, connect=30)) as http:
            while True:
                try:
                    f.seek(pos)
                    data = f.read(CHUNK)
                    end = pos + len(data) - 1
                    r = http.put(url, content=data, headers=self._h(**{
                        "Content-Length": str(len(data)), "Content-Range": f"bytes {pos}-{end}/{size}"}))
                except httpx.HTTPError as e:
                    r, err = None, str(e)
                if r is not None and r.status_code in (200, 201):
                    if on_progress:
                        on_progress(1.0)
                    return r.json()["id"]
                if r is not None and r.status_code == 308:
                    rng = r.headers.get("range")
                    pos = int(rng.split("-")[1]) + 1 if rng else 0
                    retries = 0
                    if on_progress:
                        on_progress(pos / size)
                    continue
                if r is not None and r.status_code not in (500, 502, 503, 504):
                    raise YouTubeError(f"upload: {_err(r)}")
                retries += 1
                if retries > 8:
                    raise YouTubeError(f"upload failed after retries: {err if r is None else _err(r)}")
                time.sleep(min(60, 2 ** retries))
                # ask the server how much it has
                try:
                    q = http.put(url, headers=self._h(**{"Content-Length": "0", "Content-Range": f"bytes */{size}"}))
                    if q.status_code in (200, 201):
                        return q.json()["id"]
                    if q.status_code == 308:
                        rng = q.headers.get("range")
                        pos = int(rng.split("-")[1]) + 1 if rng else 0
                except httpx.HTTPError:
                    pass


def _clean(s: str) -> str:
    """YouTube rejects '<' and '>' in titles/descriptions."""
    return (s or "").replace("<", "‹").replace(">", "›")


def build_metadata(title, description, tags, category, privacy, publish_at, kids, synthetic, language) -> dict:
    snippet = {"title": _clean(title)[:100] or "Untitled", "description": _clean(description)[:4900],
               "categoryId": str(category or "24")}
    tag_list = [t.strip()[:100] for t in (tags or "").split(",") if t.strip()]
    if tag_list:
        snippet["tags"] = tag_list[:30]
    lang_codes = {"english": "en", "chinese": "zh", "french": "fr", "german": "de", "italian": "it",
                  "japanese": "ja", "korean": "ko", "portuguese": "pt", "russian": "ru", "spanish": "es"}
    if language and language.lower() in lang_codes:
        snippet["defaultLanguage"] = snippet["defaultAudioLanguage"] = lang_codes[language.lower()]
    status = {"privacyStatus": privacy, "selfDeclaredMadeForKids": bool(kids), "containsSyntheticMedia": bool(synthetic)}
    if publish_at:
        status["privacyStatus"] = "private"  # required by YouTube for scheduled publishing
        status["publishAt"] = publish_at
    return {"snippet": snippet, "status": status}
