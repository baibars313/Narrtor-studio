"""
Narrator Studio: API + web app (React build served from studio/web/dist).

  ./studio/run.sh         ->  http://127.0.0.1:8010      (API docs: /docs)
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Optional

import uvicorn
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .cleanup import dedupe_paragraphs, rule_clean, split_chapters, tidy_title
from .db import Store, new_id
from .engine import Engine
from .textsplit import estimate_seconds, split_text
from .workers import Workers, part_starts, text_hash
from .youtube import YouTube, YouTubeError

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
DIST = ROOT / "web" / "dist"
log = logging.getLogger("studio")

MAX_TEXT = 500_000
# steady audiobook delivery: the model follows this style for every segment
# Positive wording only: naming "whispering"/"shouting" in the style measurably primed breathy, harsher speech.
DEFAULT_STYLE = "A calm, composed male narrator reading an audiobook. Clear articulation, steady medium pace, warm and even tone."
IMG_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
TXT_EXTS = {".txt", ".md", ".markdown", ".text"}
# =============================================================== models
class BookIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    author: str = Field("", max_length=200)
    description: str = Field("", max_length=5000)
    speaker: str = "Aiden"     # Ryan is the model's "dynamic" voice: ~25% whispered frames, unsteady pace
    language: str = "English"  # "Auto" doubled word errors on Chinese names
    instruct: str = Field(DEFAULT_STYLE, max_length=500)
    temperature: float = Field(0.6, ge=0.1, le=1.5)
    yt_niche: str = Field("", max_length=120)


class BookPatch(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    author: Optional[str] = Field(None, max_length=200)
    description: Optional[str] = Field(None, max_length=5000)
    speaker: Optional[str] = None
    language: Optional[str] = None
    instruct: Optional[str] = Field(None, max_length=500)
    temperature: Optional[float] = Field(None, ge=0.1, le=1.5)
    yt_playlist_id: Optional[str] = None
    yt_niche: Optional[str] = Field(None, max_length=120)
    yt_playlist_privacy: Optional[str] = Field(None, pattern="^(private|unlisted|public)$")


class ChapterIn(BaseModel):
    title: str = Field("", max_length=200)
    description: str = Field("", max_length=5000)
    text: str = Field("", max_length=MAX_TEXT)
    speaker: Optional[str] = None
    language: Optional[str] = None
    instruct: Optional[str] = Field(None, max_length=500)
    temperature: Optional[float] = Field(None, ge=0.1, le=1.5)
    queue: bool = False
    clean: Optional[bool] = None  # None = use the auto_cleanup setting


class ChapterPatch(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    description: Optional[str] = Field(None, max_length=5000)
    text: Optional[str] = Field(None, max_length=MAX_TEXT)
    speaker: Optional[str] = None
    language: Optional[str] = None
    instruct: Optional[str] = Field(None, max_length=500)
    temperature: Optional[float] = Field(None, ge=0.1, le=1.5)
    seed: Optional[int] = None
    clear_seed: bool = False
    chunk_chars: Optional[int] = Field(None, ge=80, le=600)
    speed: Optional[float] = Field(None, ge=0.5, le=2.0)
    video_style: Optional[str] = Field(None, pattern="^(still|waveform)$")
    video_title_overlay: Optional[bool] = None
    yt_title: Optional[str] = Field(None, max_length=100)
    yt_description: Optional[str] = Field(None, max_length=5000)
    yt_tags: Optional[str] = Field(None, max_length=500)
    yt_privacy: Optional[str] = Field(None, pattern="^(private|unlisted|public)$")
    yt_publish_at: Optional[str] = None
    yt_category: Optional[str] = None
    yt_made_for_kids: Optional[bool] = None
    yt_synthetic: Optional[bool] = None
    yt_playlist: Optional[bool] = None


class ImportIn(BaseModel):
    text: str = Field(..., max_length=MAX_TEXT * 10)
    title: str = Field("", max_length=200)   # used when the paste has no chapter heading
    split_headings: bool = True
    queue: bool = False
    clean: Optional[bool] = None


class MergeIn(BaseModel):
    ids: list[str] = Field(..., min_length=2, max_length=200)
    title: str = Field("", max_length=200)
    delete_sources: bool = False


YT_MAX_SECONDS = 11.9 * 3600


def fmt_h(sec: float) -> str:
    return f"{int(sec // 3600)} h {int(sec % 3600 // 60):02d} min"   # YouTube refuses videos of 12 hours or more


class DeleteIn(BaseModel):
    ids: list[str] = Field(..., min_length=1, max_length=2000)


class UploadIn(BaseModel):
    privacy: str = Field("private", pattern="^(private|unlisted|public)$")
    publish_at: Optional[str] = None          # ISO time: uploads private, YouTube publishes it then
    playlist: bool = True                     # add to the book's playlist (created if needed)
    title: Optional[str] = Field(None, max_length=100)
    description: Optional[str] = Field(None, max_length=5000)
    tags: Optional[str] = Field(None, max_length=500)
    ai_meta: bool = True                      # empty title/description -> AI writes them before upload
    fresh_meta: bool = True                   # always let the AI rewrite metadata unless the user keeps their own
    again: bool = False                       # must be true to upload a chapter that is already on YouTube


class BulkUploadIn(UploadIn):
    ids: list[str] = Field(..., min_length=1, max_length=500)
    every_hours: float = Field(0, ge=0, le=24 * 30)   # with publish_at: one video every N hours


class PlaylistIn(BaseModel):
    privacy: str = Field("public", pattern="^(private|unlisted|public)$")


class DetectIn(BaseModel):
    text: str = Field(..., max_length=MAX_TEXT * 10)


class SplitIn(BaseModel):
    text: str = Field(..., max_length=MAX_TEXT)
    chunk_chars: int = Field(280, ge=80, le=600)


class OrderIn(BaseModel):
    ids: list[str]


class SettingsIn(BaseModel):
    stream_threshold: Optional[int] = Field(None, ge=0, le=600)
    loudness_target: Optional[float] = Field(None, ge=-30, le=-8)
    voice_tone: Optional[float] = Field(None, ge=0, le=2)
    narration_speed: Optional[float] = Field(None, ge=0.7, le=1.5)
    video_encoder: Optional[str] = Field(None, pattern="^(libx264|h264_nvenc)$")
    auto_cleanup: Optional[bool] = None
    yt_auto_meta: Optional[bool] = None


class YTClientIn(BaseModel):
    client_id: str = ""
    client_secret: str = ""
    json_blob: str = ""


class LoginIn(BaseModel):
    password: str


# ================================================================= app
def create_app(store: Store, engine: Engine, password: Optional[str]) -> FastAPI:
    app = FastAPI(title="Narrator Studio", version="2.0")
    yt = YouTube(store)
    workers = Workers(store, engine, yt)
    secret = store.get_setting("session_secret").encode()
    session_value = hmac.new(secret, b"admin:" + (password or "").encode(), hashlib.sha256).hexdigest()

    # ---------------------------------------------------------- auth
    PUBLIC_PREFIXES = ("/api/public/", "/api/auth/", "/api/youtube/callback")

    @app.middleware("http")
    async def auth(request: Request, call_next):
        p = request.url.path
        if password and p.startswith("/api/") and not p.startswith(PUBLIC_PREFIXES):
            if not hmac.compare_digest(request.cookies.get("studio_session", ""), session_value):
                return JSONResponse({"detail": "login required"}, status_code=401)
        return await call_next(request)

    @app.get("/api/auth/me")
    def me(request: Request):
        ok = not password or hmac.compare_digest(request.cookies.get("studio_session", ""), session_value)
        return {"authenticated": ok, "password_required": bool(password)}

    @app.post("/api/auth/login")
    def login(body: LoginIn):
        if not password or not hmac.compare_digest(body.password, password):
            raise HTTPException(401, "wrong password")
        r = JSONResponse({"ok": True})
        r.set_cookie("studio_session", session_value, httponly=True, samesite="lax", max_age=60 * 60 * 24 * 30)
        return r

    @app.post("/api/auth/logout")
    def logout():
        r = JSONResponse({"ok": True})
        r.delete_cookie("studio_session")
        return r

    # ------------------------------------------------------- helpers
    def book_or_404(bid):
        b = store.q("SELECT * FROM books WHERE id=?", (bid,), one=True)
        if not b:
            raise HTTPException(404, "book not found")
        return b

    def chapter_or_404(cid):
        c = store.q("SELECT * FROM chapters WHERE id=?", (cid,), one=True)
        if not c:
            raise HTTPException(404, "chapter not found")
        return c

    def check_voice(speaker, language):
        if engine.status != "ready":
            return
        if speaker and Engine.speaker_id(speaker) not in {Engine.speaker_id(s) for s in engine.speakers()}:
            raise HTTPException(400, f"unknown voice '{speaker}'")
        if language and language.lower() not in {l.lower() for l in engine.languages()}:
            raise HTTPException(400, f"unknown language '{language}'")

    def pub_book(b, with_counts=True):
        b = dict(b)
        b["has_cover"] = bool(b["cover"])
        if with_counts:
            c = store.q("""SELECT COUNT(*) n, SUM(status='done') done, SUM(status IN ('queued','generating')) active,
                           COALESCE(SUM(CASE WHEN status='done' THEN audio_seconds END),0) audio,
                           COALESCE(SUM(LENGTH(text)),0) chars, SUM(yt_status='done') uploaded
                           FROM chapters WHERE book_id=?""", (b["id"],), one=True)
            b.update(chapters=c["n"], done=c["done"] or 0, active=c["active"] or 0, audio_seconds=c["audio"],
                     chars=c["chars"], uploaded=c["uploaded"] or 0)
        return b

    def pub_chapter(c, with_text=False):
        c = dict(c)
        c["stale"] = bool(c["built_hash"]) and c["built_hash"] != text_hash(c)
        c["chars"] = len(c["text"])
        c["estimated_seconds"] = round(estimate_seconds(c["text"]) / max(0.5, c["speed"]), 1)
        c["has_image"] = bool(c["image"])
        c["has_master"] = c["master_status"] == "done"
        c["markers"] = json.loads(c["markers"]) if c.get("markers") else None
        c["yt_extra"] = json.loads(c["yt_extra"]) if c.get("yt_extra") else None
        c["yt_live"] = json.loads(c["yt_live"]) if c.get("yt_live") else None
        c["has_original"] = bool(c.get("original_text")) and c["original_text"] != c["text"]
        if not with_text:
            c.pop("original_text", None)
        c["yt_url"] = f"https://youtu.be/{c['yt_video_id']}" if c["yt_video_id"] else None
        thr = float(store.get_setting("stream_threshold"))
        c["streamable"] = c["seg_done"] > 0 and (c["status"] == "done" or c["audio_seconds"] >= thr
                                                 or c["seg_done"] == c["seg_total"])
        for k in ("pause_requested", "cancel_requested", "built_hash"):
            c.pop(k, None)
        if not with_text:
            c["preview"] = c.pop("text")[:200]
        return c

    def next_order():
        r = store.q("SELECT MAX(queue_order) m FROM chapters", one=True)
        return (r["m"] or 0) + 1

    def make_chapter(book, body: ChapterIn, position=None):
        cid = new_id()
        if position is None:
            r = store.q("SELECT MAX(position) m FROM chapters WHERE book_id=?", (book["id"],), one=True)
            position = (r["m"] or 0) + 1
        text = body.text.strip()
        if not body.title.strip() and text:
            # no title given: a heading on the first line becomes the title
            found = split_chapters(text)
            if len(found) == 1 and found[0][0]:
                body.title = found[0][0]
        title = body.title.strip() or (text.split("\n", 1)[0][:80] if text else f"Chapter {position}")
        now = time.time()
        queue = body.queue and bool(text)
        clean = store.get_setting("auto_cleanup") if body.clean is None else body.clean
        original, clean_status = None, "none"
        if clean and text:
            original = text
            text = rule_clean(text)
            clean_status = "pending" if workers.cleaner.available else "none"
        store.q("""INSERT INTO chapters (id, book_id, position, title, description, text, speaker, language, instruct,
                   temperature, speed, status, queue_order, created_at, updated_at, original_text, clean_status)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cid, book["id"], position, title, body.description.strip(), text,
                 body.speaker or book["speaker"], body.language or book["language"],
                 book["instruct"] if body.instruct is None else body.instruct.strip(),
                 body.temperature or book["temperature"], float(store.get_setting("narration_speed")),
                 "queued" if queue else "draft", next_order() if queue else None, now, now, original, clean_status))
        if clean_status == "pending":
            workers.clean_wake.set()
        if queue:
            workers.poke()
        return cid

    def save_upload(file: UploadFile, data: bytes) -> str:
        ext = Path(file.filename or "").suffix.lower()
        if ext not in IMG_EXTS:
            raise HTTPException(400, "image must be png, jpg or webp")
        if len(data) > 20 * 2**20:
            raise HTTPException(413, "image too large (max 20 MB)")
        from io import BytesIO
        from PIL import Image
        try:
            img = Image.open(BytesIO(data))
            img.verify()
        except Exception:
            raise HTTPException(400, "not a valid image")
        name = new_id() + ".png"
        Image.open(BytesIO(data)).convert("RGB").save(store.image_path(name), "PNG", optimize=True)
        return name

    # ------------------------------------------------------- status
    @app.get("/api/status")
    def status():
        import torch
        gpu = None
        if torch.cuda.is_available():
            free, total = torch.cuda.mem_get_info()
            gpu = {"name": torch.cuda.get_device_name(0), "used_gb": round((total - free) / 2**30, 2),
                   "total_gb": round(total / 2**30, 2)}
        counts = {r["status"]: r["n"] for r in store.q("SELECT status, COUNT(*) n FROM chapters GROUP BY status")}
        runs = store.q("SELECT SUM(segments) s, SUM(gen_seconds) g, SUM(audio_seconds) a FROM "
                       "(SELECT * FROM runs ORDER BY id DESC LIMIT 30)", one=True)
        per_seg = (runs["g"] / runs["s"]) if runs and runs["s"] else 1.2
        cur = None
        if workers.current:
            c = store.q("SELECT * FROM chapters WHERE id=?", (workers.current["chapter_id"],), one=True)
            if c:
                remaining = c["seg_total"] - c["seg_done"]
                cur = {"chapter_id": c["id"], "book_id": c["book_id"], "title": c["title"], "seg_done": c["seg_done"],
                       "seg_total": c["seg_total"], "audio_seconds": c["audio_seconds"],
                       "eta_seconds": round(remaining * per_seg, 1), "batch": workers.current["batch"]}
        queued_segments = store.q("""SELECT COALESCE(SUM(CASE WHEN seg_total>0 THEN seg_total-seg_done
                                     ELSE LENGTH(text)/280+1 END),0) n FROM chapters WHERE status IN ('queued','generating')""",
                                  one=True)["n"]
        media = store.q("""SELECT id, title, master_status, video_status, video_progress, yt_status, yt_progress FROM chapters
                           WHERE master_status IN ('pending','running') OR video_status IN ('queued','rendering')
                           OR yt_status IN ('queued','uploading') ORDER BY updated_at""")
        return {"engine": engine.status, "engine_error": engine.error, "fast": engine.fast,
                "batch_size": (engine.slots or engine.slot_limit) if engine.stream_mode else engine.batch_size,
                "stream": engine.stream_mode, "gpu": gpu, "queue_paused": store.get_setting("queue_paused"),
                "counts": counts, "current": cur, "media": media, "version": store.version,
                "queue_eta_seconds": round(queued_segments * per_seg, 1),
                "speed": round(runs["a"] / runs["g"], 2) if runs and runs["g"] else None,
                "youtube_connected": yt.connected(), "youtube_api_key": bool(os.environ.get("YOUTUBE_API_KEY")),
                "cleanup": {**workers.cleaner.describe(), "enabled": bool(store.get_setting("auto_cleanup")),
                            "pending": store.q("SELECT COUNT(*) n FROM chapters WHERE clean_status IN ('pending','running')", one=True)["n"]}, "password_required": bool(password)}

    @app.get("/api/stream")
    async def stream(request: Request):
        """Server-sent events: emits the store version whenever anything changes."""
        async def gen():
            v = -1
            while not await request.is_disconnected():
                nv = await asyncio.to_thread(store.wait_change, v, 15.0)
                if nv != v:
                    v = nv
                    yield f"data: {json.dumps({'v': v})}\n\n"
                    await asyncio.sleep(0.4)  # coalesce bursts
                else:
                    yield ": ping\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/stats")
    def stats():
        tot = store.q("""SELECT COUNT(*) chapters, SUM(status='done') done, COALESCE(SUM(CASE WHEN status='done'
                         THEN audio_seconds END),0) audio, COALESCE(SUM(LENGTH(text)),0) chars,
                         SUM(yt_status='done') uploaded, SUM(video_status='done') videos,
                         SUM(status='failed') + SUM(master_status='failed') + SUM(video_status='failed') + SUM(yt_status='failed') failures
                         FROM chapters""", one=True)
        books = store.q("SELECT COUNT(*) n FROM books", one=True)["n"]
        runs = store.q("SELECT COALESCE(SUM(audio_seconds),0) a, COALESCE(SUM(gen_seconds),0) g, COUNT(*) n FROM runs", one=True)
        daily = store.q("""SELECT date(ts, 'unixepoch', 'localtime') day, SUM(audio_seconds) audio, SUM(gen_seconds) gen
                           FROM runs WHERE ts > ? GROUP BY day ORDER BY day""", (time.time() - 14 * 86400,))
        recent = store.q("SELECT ts, batch, segments, audio_seconds, gen_seconds FROM runs ORDER BY id DESC LIMIT 60")[::-1]
        size = sum(f.stat().st_size for f in store.dir.rglob("*") if f.is_file())
        return {"books": books, "chapters": tot["chapters"], "done": tot["done"] or 0, "audio_seconds": tot["audio"],
                "chars": tot["chars"], "uploaded": tot["uploaded"] or 0, "videos": tot["videos"] or 0,
                "failures": tot["failures"] or 0, "gen_seconds": runs["g"], "generated_audio_seconds": runs["a"],
                "speed": round(runs["a"] / runs["g"], 2) if runs["g"] else None, "batches": runs["n"],
                "daily": daily, "recent": recent, "storage_bytes": size,
                "status_counts": {r["status"]: r["n"] for r in store.q("SELECT status, COUNT(*) n FROM chapters GROUP BY status")},
                "per_book": store.q("""SELECT b.id, b.title, COUNT(c.id) chapters, SUM(c.status='done') done,
                        COALESCE(SUM(CASE WHEN c.status='done' THEN COALESCE(c.master_seconds, c.audio_seconds) END),0) audio,
                        COALESCE(SUM(c.gen_seconds),0) gen, COALESCE(SUM(LENGTH(c.text)),0) chars,
                        SUM(c.yt_status='done') uploaded, SUM(c.video_status='done') videos, MAX(c.finished_at) last_done
                        FROM books b LEFT JOIN chapters c ON c.book_id=b.id GROUP BY b.id ORDER BY last_done DESC NULLS LAST, b.created_at DESC"""),
                "slowest": store.q("""SELECT id, title, audio_seconds, gen_seconds FROM chapters WHERE gen_seconds>0
                        ORDER BY audio_seconds/gen_seconds LIMIT 5"""),
                "longest": store.q("""SELECT id, title, COALESCE(master_seconds, audio_seconds) seconds FROM chapters
                        WHERE status='done' ORDER BY seconds DESC LIMIT 5"""),
                "cleanup": {**(store.get_setting("cleanup_usage") or {}),
                            "cleaned": store.q("SELECT COUNT(*) n FROM chapters WHERE clean_status='done'", one=True)["n"],
                            "failed": store.q("SELECT COUNT(*) n FROM chapters WHERE clean_status='failed'", one=True)["n"]},
                "uploads": store.q("""SELECT date(yt_uploaded_at, 'unixepoch', 'localtime') day, COUNT(*) n FROM chapters
                        WHERE yt_uploaded_at > ? GROUP BY day ORDER BY day""", (time.time() - 30 * 86400,))}

    @app.get("/api/voices")
    def voices():
        return {"speakers": engine.speakers(), "languages": engine.languages(), "ready": engine.status == "ready"}

    @app.post("/api/split")
    def split(body: SplitIn):
        ch = split_text(body.text, body.chunk_chars, int(body.chunk_chars * 1.5))
        return {"count": len(ch), "estimated_seconds": round(sum(estimate_seconds(c.text) + c.pause_after for c in ch), 1),
                "chunks": [c.to_dict() for c in ch[:400]]}

    # -------------------------------------------------------- books
    @app.get("/api/books")
    def list_books(q: str = ""):
        rows = store.q("SELECT * FROM books WHERE title LIKE ? OR author LIKE ? ORDER BY updated_at DESC",
                       (f"%{q}%", f"%{q}%"))
        return [pub_book(b) for b in rows]

    @app.post("/api/books", status_code=201)
    def create_book(body: BookIn):
        check_voice(body.speaker, body.language)
        bid, now = new_id(), time.time()
        store.q("""INSERT INTO books (id, title, author, description, speaker, language, instruct, temperature,
                   created_at, updated_at, yt_niche) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (bid, body.title.strip(), body.author.strip(), body.description.strip(), body.speaker,
                 body.language, body.instruct.strip(), body.temperature, now, now, body.yt_niche.strip()))
        store.event("info", "library", f"Created book “{body.title.strip()}”", book_id=bid)
        return pub_book(book_or_404(bid))

    @app.get("/api/books/{bid}")
    def get_book(bid: str):
        b = pub_book(book_or_404(bid))
        b["chapter_list"] = [pub_chapter(c) for c in
                             store.q("SELECT * FROM chapters WHERE book_id=? ORDER BY position, created_at", (bid,))]
        return b

    @app.patch("/api/books/{bid}")
    def patch_book(bid: str, body: BookPatch):
        book_or_404(bid)
        f = body.model_dump(exclude_none=True)
        check_voice(f.get("speaker"), f.get("language"))
        store.update("books", bid, **f)
        return pub_book(book_or_404(bid))

    @app.delete("/api/books/{bid}", status_code=204)
    def delete_book(bid: str):
        b = book_or_404(bid)
        for c in store.q("SELECT id FROM chapters WHERE book_id=?", (bid,)):
            shutil.rmtree(store.dir / "chapters" / c["id"], ignore_errors=True)
        store.q("DELETE FROM chapters WHERE book_id=?", (bid,))
        store.q("DELETE FROM books WHERE id=?", (bid,))
        store.event("warn", "library", f"Deleted book “{b['title']}”")

    @app.post("/api/books/{bid}/cover")
    async def book_cover(bid: str, file: UploadFile = File(...)):
        book_or_404(bid)
        store.update("books", bid, cover=save_upload(file, await file.read()))
        return pub_book(book_or_404(bid))

    @app.delete("/api/books/{bid}/cover")
    def delete_cover(bid: str):
        book_or_404(bid)
        store.update("books", bid, cover=None)
        return pub_book(book_or_404(bid))

    @app.get("/api/books/{bid}/cover")
    def get_cover(bid: str):
        b = book_or_404(bid)
        if not b["cover"] or not store.image_path(b["cover"]).exists():
            raise HTTPException(404, "no cover")
        return FileResponse(store.image_path(b["cover"]))

    @app.post("/api/books/{bid}/chapters", status_code=201)
    def add_chapter(bid: str, body: ChapterIn):
        b = book_or_404(bid)
        check_voice(body.speaker, body.language)
        return pub_chapter(chapter_or_404(make_chapter(b, body)), with_text=True)

    @app.post("/api/books/{bid}/import", status_code=201)
    def import_text(bid: str, body: ImportIn):
        """Paste one chapter or many: split at headings (Chapter 1, # Title, 第一章...), titles extracted."""
        b = book_or_404(bid)
        text = body.text.replace("\r\n", "\n").strip()
        parts = split_chapters(text) if body.split_headings else [("", text)]
        if len(parts) == 1 and not parts[0][0] and body.title.strip():
            parts = [(body.title.strip(), parts[0][1])]
        ids = [make_chapter(b, ChapterIn(title=t[:200], text=dedupe_paragraphs(f"{t}\n\n{x}" if t else x), queue=body.queue, clean=body.clean))
               for t, x in parts if x.strip()]
        if not ids:
            raise HTTPException(400, "no text")
        store.event("info", "library", f"Added {len(ids)} chapter(s) to “{b['title']}”" + (" and queued them" if body.queue else ""), book_id=bid)
        return {"created": len(ids), "ids": ids}

    def fill_merged(cid: str, rows: list, markers: list):
        """
        Segments of a merged chapter, part by part: every finished segment of every source chapter is reused
        (hard link, no extra disk); only what a source never finished is left pending and gets generated.
        """
        from .textsplit import split_text
        store.q("DELETE FROM segments WHERE chapter_id=?", (cid,))
        for f in store.chapter_dir(cid).glob("seg_*.wav"):
            f.unlink()
        idx, gen, done_n, audio, todo_chars = 0, 0.0, 0, 0.0, 0
        for m, r in zip(markers, rows):
            m["start"] = None
            segs = store.q("SELECT * FROM segments WHERE chapter_id=? ORDER BY idx", (r["id"],))
            if not segs or r["built_hash"] != text_hash(r):   # no usable audio plan: split its text fresh
                segs = [{"text": c.text, "pause_after": c.pause_after, "status": "pending", "duration": None, "idx": None}
                        for c in split_text(r["text"], r["chunk_chars"], int(r["chunk_chars"] * 1.5))]
            # every part must announce its chapter: if the audio doesn't start with the heading, add a short title segment
            head = re.sub(r"\s+", " ", r["title"]).strip()
            first = re.sub(r"[^a-z0-9]", "", (segs[0]["text"] if segs else "").lower())
            if head and not first.startswith(re.sub(r"[^a-z0-9]", "", head.lower())[:16]):
                spoken = re.sub(r"^(chapter\s*\d+)\s*[:.\-–—]?\s*", r"\1. ", head, flags=re.I).rstrip(".") + "."
                segs = [{"text": spoken, "pause_after": 0.9, "status": "pending", "duration": None, "idx": None}] + list(segs)
            for sg in segs:
                ok = sg["status"] == "done" and sg["idx"] is not None and store.segment_path(r["id"], sg["idx"]).exists()
                if ok:
                    src, out = store.segment_path(r["id"], sg["idx"]), store.segment_path(cid, idx)
                    try:
                        os.link(src, out)
                    except OSError:
                        shutil.copy2(src, out)
                    done_n += 1; audio += sg["duration"] or 0
                else:
                    todo_chars += len(sg["text"])
                store.q("INSERT INTO segments (chapter_id, idx, text, pause_after, status, duration) VALUES (?,?,?,?,?,?)",
                        (cid, idx, sg["text"], sg["pause_after"], "done" if ok else "pending", sg["duration"] if ok else None))
                idx += 1
            gen += r["gen_seconds"]
        row = chapter_or_404(cid)
        f = dict(seg_total=idx, seg_done=done_n, audio_seconds=audio, gen_seconds=gen, built_hash=text_hash(row),
                 markers=json.dumps(markers))
        if done_n == idx:
            f.update(status="done", master_status="pending", finished_at=time.time())
        store.update("chapters", cid, **f)
        return idx - done_n, todo_chars

    @app.post("/api/chapters/{cid}/remerge")
    def remerge(cid: str):
        """Rebuild a merged chapter from its source chapters, reusing all finished audio."""
        c = chapter_or_404(cid)
        if not c["markers"]:
            raise HTTPException(400, "not a merged chapter")
        if c["status"] == "generating":
            raise HTTPException(409, "pause it first")
        markers = list({m["title"].strip().lower(): m for m in json.loads(c["markers"])}.values())  # drop duplicate parts
        rows = []
        for m in markers:
            r = store.q("SELECT * FROM chapters WHERE book_id=? AND title=? AND id!=? AND markers IS NULL", (c["book_id"], m["title"], cid), one=True)
            if not r:
                raise HTTPException(409, f"source chapter “{m['title']}” no longer exists")
            rows.append(r)
        missing, chars = fill_merged(cid, rows, markers)
        store.event("info", "library", f"Rebuilt “{c['title']}” from its chapters: reused all finished audio, "
                    f"{missing} segment(s) left to generate", chapter_id=cid)
        workers.poke()
        return {"missing_segments": missing, **pub_chapter(chapter_or_404(cid))}

    @app.post("/api/chapters/{cid}/split")
    def split_merged(cid: str, parts: int = Query(2, ge=2, le=8)):
        """Split a merged chapter into merged chapters of about equal length (e.g. a 13 h video into two of 6.5 h),
        cut at chapter boundaries. Its own finished audio is reused (hard links), so the separate chapters it was
        made from are not needed. The original is kept; delete it when you are happy with the halves."""
        c = chapter_or_404(cid)
        marks = json.loads(c["markers"]) if c["markers"] else []
        if len(marks) < 2 * parts - 1:
            raise HTTPException(400, "not a merged chapter with enough chapters to split")
        if c["status"] != "done":
            raise HTTPException(409, "finish generating it first")
        segs = store.q("SELECT * FROM segments WHERE chapter_id=? ORDER BY idx", (cid,))
        if not segs or any(sg["status"] != "done" or not store.segment_path(cid, sg["idx"]).exists() for sg in segs):
            raise HTTPException(409, "some of its audio is missing: regenerate it first")
        first = part_starts(marks, segs)
        cum, t = [], 0.0
        for sg in segs:
            cum.append(t); t += (sg["duration"] or 0) + (sg["pause_after"] or 0)
        cuts = sorted({min(range(1, len(marks)), key=lambda i: abs(cum[first[i]] - t * k / parts)) for k in range(1, parts)})
        bounds = [0, *cuts, len(marks)]
        num = lambda x: (m.group() if (m := re.search(r"\d+", x)) else None)
        made, now = [], time.time()
        for n, (a, b) in enumerate(zip(bounds, bounds[1:])):
            s0, s1 = first[a], (first[b] if b < len(marks) else len(segs))
            c0, c1 = marks[a]["char"], (marks[b]["char"] if b < len(marks) else len(c["text"]))
            na, nb = num(marks[a]["title"]), num(marks[b - 1]["title"])
            title = f"Chapters {na}–{nb}" if na and nb else f"{c['title']} (part {n + 1})"
            sub = [dict(m, char=m["char"] - c0, start=None) for m in marks[a:b]]
            nid = new_id()
            store.q("""INSERT INTO chapters (id, book_id, position, title, description, text, speaker, language, instruct,
                       temperature, chunk_chars, speed, status, created_at, updated_at, markers, clean_status)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (nid, c["book_id"], c["position"] + (n + 1) / 100, title, "", c["text"][c0:c1].strip(), c["speaker"],
                     c["language"], c["instruct"], c["temperature"], c["chunk_chars"], c["speed"], "draft", now, now,
                     json.dumps(sub), c["clean_status"]))
            audio = 0.0
            for k, sg in enumerate(segs[s0:s1]):
                src, out = store.segment_path(cid, sg["idx"]), store.segment_path(nid, k)
                try:
                    os.link(src, out)
                except OSError:
                    shutil.copy2(src, out)
                store.q("INSERT INTO segments (chapter_id, idx, text, pause_after, status, duration) VALUES (?,?,?,?,?,?)",
                        (nid, k, sg["text"], sg["pause_after"], "done", sg["duration"]))
                audio += sg["duration"] or 0
            row = chapter_or_404(nid)
            store.update("chapters", nid, seg_total=s1 - s0, seg_done=s1 - s0, audio_seconds=audio,
                         gen_seconds=(c["gen_seconds"] or 0) * audio / max(1e-6, c["audio_seconds"] or audio),
                         built_hash=text_hash(row), status="done", master_status="pending", finished_at=now)
            made.append(nid)
        ids = [r["id"] for r in store.q("SELECT id FROM chapters WHERE book_id=? ORDER BY position, created_at", (c["book_id"],))]
        with store.lock:
            store.db.executemany("UPDATE chapters SET position=? WHERE id=?", [(n + 1, i) for n, i in enumerate(ids)])
        store.bump()
        out = [pub_chapter(chapter_or_404(i)) for i in made]
        store.event("info", "library", f"Split “{c['title']}” into " + ", ".join(f"“{x['title']}” ({fmt_h(x['audio_seconds'] / (c['speed'] or 1))})" for x in out)
                    + ": audio reused, mastering now", chapter_id=cid)
        workers.poke()
        return {"chapters": out}

    @app.post("/api/books/{bid}/merge", status_code=201)
    def merge_chapters(bid: str, body: MergeIn):
        """Join chapters into one (one long video). Finished audio is reused, so nothing is generated again."""
        b = book_or_404(bid)
        rows = [chapter_or_404(i) for i in dict.fromkeys(body.ids)]
        if any(r["book_id"] != bid for r in rows):
            raise HTTPException(400, "all chapters must belong to this book")
        if len(rows) < 2:
            raise HTTPException(400, "pick at least two chapters")
        if any(r["status"] in ("generating", "queued") for r in rows):
            raise HTTPException(409, "wait until the selected chapters are not queued or generating")
        rows.sort(key=lambda r: (r["position"], r["created_at"]))
        # the same chapter imported twice must not be read twice: keep one per chapter number / title
        best: dict = {}
        for r in rows:
            m = re.match(r"\s*chapter\s*(\d+)", r["title"], re.I)
            key = ("n", int(m.group(1))) if m else ("t", r["title"].strip().lower())
            cur = best.get(key)
            score = lambda x: (x["status"] == "done", x["seg_done"] or 0, len(x["text"] or ""))
            if cur is None or score(r) > score(cur):
                best[key] = r
        dropped = len(rows) - len(best)
        keep = {id(v) for v in best.values()}
        rows = [r for r in rows if id(r) in keep]
        if dropped:
            store.event("info", "library", f"Merge skipped {dropped} duplicate chapter(s)")
        nums = [re.search(r"\d+", r["title"]) for r in rows]
        title = body.title.strip() or (f"Chapters {nums[0].group(0)}–{nums[-1].group(0)}" if all(nums)
                                       else f"{rows[0]['title']} – {rows[-1]['title']}")[:200]
        first = rows[0]
        voice = ("speaker", "language", "instruct", "temperature", "chunk_chars")
        reuse = all(r["status"] == "done" and r["seg_total"] and r["seg_done"] == r["seg_total"] for r in rows)
        texts, markers, off = [], [], 0
        for r in rows:
            t = r["text"].strip()
            if not t.lower().startswith(r["title"].lower()[:20]):
                t = f"{r['title']}\n\n{t}"  # every part announces its chapter
            markers.append({"title": r["title"], "char": off, "start": 0.0, "id": r["id"]})  # id: which chapter it came from
            texts.append(t); off += len(t) + 2
        text = "\n\n".join(texts)
        cid, now = new_id(), time.time()
        store.q("""INSERT INTO chapters (id, book_id, position, title, description, text, speaker, language, instruct,
                   temperature, chunk_chars, speed, status, created_at, updated_at, markers, clean_status)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cid, bid, first["position"] - 0.5, title, "", text, first["speaker"], first["language"], b["instruct"],
                 b["temperature"], first["chunk_chars"], float(store.get_setting("narration_speed")), "draft", now, now, json.dumps(markers),
                 "done" if any(r["clean_status"] == "done" for r in rows) else "none"))
        fill_merged(cid, rows, markers)
        # renumber positions so the merged chapter sits where the first one was
        ids = [r["id"] for r in store.q("SELECT id FROM chapters WHERE book_id=? ORDER BY position, created_at", (bid,))]
        if body.delete_sources:
            for r in rows:
                store.q("DELETE FROM chapters WHERE id=?", (r["id"],))
                shutil.rmtree(store.dir / "chapters" / r["id"], ignore_errors=True)
            ids = [i for i in ids if i not in {r["id"] for r in rows}]
        with store.lock:
            store.db.executemany("UPDATE chapters SET position=? WHERE id=?", [(n + 1, i) for n, i in enumerate(ids)])
        store.bump()
        store.event("info", "library", f"Merged {len(rows)} chapters into “{title}”"
                    + (" (audio reused, mastering now)" if reuse else " (finished audio reused; only the missing parts are generated)"), chapter_id=cid)
        workers.poke()
        return pub_chapter(chapter_or_404(cid))

    @app.post("/api/books/{bid}/delete-chapters")
    def delete_chapters(bid: str, body: DeleteIn):
        """Delete many chapters at once (audio, video and files). The one being generated right now is skipped.
        Videos already on YouTube stay there. Merged chapters keep their audio: it is hard-linked, not shared."""
        book_or_404(bid)
        ids = list(dict.fromkeys(body.ids))
        rows = store.q(f"SELECT id, title, status, book_id FROM chapters WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))
        gone, skipped = [], []
        for r in rows:
            if r["book_id"] != bid or r["status"] == "generating":
                skipped.append(r["title"]); continue
            store.q("DELETE FROM chapters WHERE id=?", (r["id"],))
            shutil.rmtree(store.dir / "chapters" / r["id"], ignore_errors=True)
            gone.append(r["title"])
        if gone:
            store.bump()
            store.event("warn", "library", f"Deleted {len(gone)} chapter(s)" + (f", skipped {len(skipped)} (generating)" if skipped else ""),
                        book_id=bid)
        return {"deleted": len(gone), "skipped": skipped}

    @app.post("/api/chapters/{cid}/youtube/suggest")
    def yt_suggest(cid: str, recap: bool = False):
        """AI-written title, description (with timestamps for merged chapters), tags and hashtags. Not saved."""
        c = chapter_or_404(cid)
        if not workers.writer.available:
            raise HTTPException(400, "add DEEPSEEK_API_KEY to studio/.env to write metadata with AI")
        try:
            m = workers.suggest_meta(c, recap=recap)
            store.update("chapters", cid, yt_extra=json.dumps({k: m[k] for k in ("title_options", "pinned_comment", "thumbnail_text")}))
            return m
        except Exception as e:
            raise HTTPException(502, f"could not write metadata: {e}")

    @app.get("/api/books/{bid}/research")
    def yt_research(bid: str, q: str = ""):
        """What the top videos in this niche call themselves (YOUTUBE_API_KEY, cached a day)."""
        from .ytmeta import research
        b = book_or_404(bid)
        return research(store, q or b["yt_niche"] or f"{b['title']} audiobook")

    @app.get("/api/youtube/performance")
    def yt_performance():
        from .ytmeta import video_stats
        rows = store.q("""SELECT c.id, c.title, c.yt_video_id, c.yt_uploaded_at, c.master_seconds, b.title book_title
                          FROM chapters c JOIN books b ON b.id=c.book_id WHERE c.yt_video_id IS NOT NULL
                          ORDER BY c.yt_uploaded_at DESC LIMIT 50""")
        try:
            bearer = yt.access_token() if yt.connected() else None
        except Exception:
            bearer = None
        try:
            st = video_stats([r["yt_video_id"] for r in rows], bearer=bearer)
        except Exception as e:
            return {"videos": rows, "error": str(e)}
        for r in rows:
            r.update(st.get(r["yt_video_id"], {}))
        return {"videos": rows}

    @app.post("/api/detect")
    def detect(body: DetectIn):
        """Preview what a paste becomes: chapter titles and sizes."""
        parts = split_chapters(body.text)
        return {"chapters": [{"title": t, "chars": len(x), "estimated_seconds": round(estimate_seconds(x), 1),
                              "first_line": x.split("\n", 1)[0][:120]} for t, x in parts]}

    @app.post("/api/books/{bid}/upload", status_code=201)
    async def upload_files(bid: str, files: list[UploadFile] = File(...)):
        """Upload .txt/.md files; each file becomes one chapter (sorted by filename)."""
        b = book_or_404(bid)
        ids = []
        for f in sorted(files, key=lambda f: f.filename or ""):
            if Path(f.filename or "").suffix.lower() not in TXT_EXTS:
                raise HTTPException(400, f"{f.filename}: only .txt / .md files")
            text = (await f.read()).decode("utf-8", errors="replace")
            ids.append(make_chapter(b, ChapterIn(title=Path(f.filename).stem[:200], text=text[:MAX_TEXT])))
        store.event("info", "library", f"Uploaded {len(ids)} chapter file(s) into “{b['title']}”", book_id=bid)
        return {"created": len(ids), "ids": ids}

    @app.post("/api/books/{bid}/order")
    def order_chapters(bid: str, body: OrderIn):
        book_or_404(bid)
        with store.lock:
            for i, cid in enumerate(body.ids):
                store.db.execute("UPDATE chapters SET position=? WHERE id=? AND book_id=?", (i + 1, cid, bid))
        store.bump()
        return {"ok": True}

    @app.post("/api/books/{bid}/queue-all")
    def queue_all(bid: str):
        book_or_404(bid)
        rows = store.q("""SELECT id FROM chapters WHERE book_id=? AND LENGTH(TRIM(text))>0 AND status IN
                          ('draft','failed','cancelled','paused') ORDER BY position""", (bid,))
        o = next_order()
        for i, r in enumerate(rows):
            store.update("chapters", r["id"], status="queued", queue_order=o + i, error=None)
        workers.poke()
        return {"queued": len(rows), "skipped_already_uploaded": skipped}

    @app.post("/api/books/{bid}/render-all")
    def render_all(bid: str):
        rows = store.q("SELECT id FROM chapters WHERE book_id=? AND status='done' AND video_status IN ('none','failed')", (bid,))
        for r in rows:
            store.update("chapters", r["id"], video_status="queued", video_progress=0)
        return {"queued": len(rows), "skipped_already_uploaded": skipped}

    @app.post("/api/books/{bid}/share")
    def share_book(bid: str, enable: bool = True):
        book_or_404(bid)
        store.update("books", bid, share_token=secrets.token_urlsafe(10) if enable else None)
        return pub_book(book_or_404(bid))

    # ----------------------------------------------------- chapters
    @app.get("/api/chapters")
    def list_chapters(status: str = "", q: str = "", limit: int = 200):
        sql, args = "SELECT c.*, b.title AS book_title FROM chapters c JOIN books b ON b.id=c.book_id WHERE 1=1", []
        if status:
            sts = status.split(",")
            sql += f" AND c.status IN ({','.join('?' * len(sts))})"
            args += sts
        if q:
            sql += " AND (c.title LIKE ? OR c.text LIKE ? OR b.title LIKE ?)"
            args += [f"%{q}%"] * 3
        sql += " ORDER BY c.updated_at DESC LIMIT ?"
        args.append(max(1, min(limit, 1000)))
        return [pub_chapter(c) for c in store.q(sql, args)]

    @app.get("/api/chapters/{cid}")
    def get_chapter(cid: str):
        c = pub_chapter(chapter_or_404(cid), with_text=True)
        b = book_or_404(c["book_id"])
        c["book"] = {"id": b["id"], "title": b["title"], "author": b["author"], "has_cover": bool(b["cover"])}
        ids = [s["id"] for s in store.q("SELECT id FROM chapters WHERE book_id=? ORDER BY position, created_at", (b["id"],))]
        i = ids.index(cid)
        c["prev_id"] = ids[i - 1] if i > 0 else None
        c["next_id"] = ids[i + 1] if i + 1 < len(ids) else None
        return c

    @app.patch("/api/chapters/{cid}")
    def patch_chapter(cid: str, body: ChapterPatch):
        c = chapter_or_404(cid)
        f = body.model_dump(exclude_none=True)
        if f.pop("clear_seed", False):
            f["seed"] = None
        check_voice(f.get("speaker"), f.get("language"))
        voice_keys = {"text", "speaker", "language", "instruct", "temperature", "chunk_chars", "seed"}
        if c["status"] == "generating" and voice_keys & set(f):
            raise HTTPException(409, "pause or stop generation before changing text or voice settings")
        for k in ("video_title_overlay", "yt_made_for_kids", "yt_synthetic", "yt_playlist"):
            if k in f:
                f[k] = int(f[k])
        if "speed" in f and c["status"] == "done" and f["speed"] != c["speed"]:
            f["master_status"] = "pending"   # re-master with the new tempo
            f["video_status"] = "none"
        if "text" in f and f["text"] != c["text"] and c["clean_status"] == "pending":
            f["clean_status"] = "none"  # the user's own edit wins over a cleanup that hasn't run yet
        store.update("chapters", cid, **f)
        return pub_chapter(chapter_or_404(cid), with_text=True)

    @app.delete("/api/chapters/{cid}", status_code=204)
    def delete_chapter(cid: str):
        c = chapter_or_404(cid)
        store.q("DELETE FROM chapters WHERE id=?", (cid,))
        shutil.rmtree(store.dir / "chapters" / cid, ignore_errors=True)
        store.event("warn", "library", f"Deleted chapter “{c['title']}”", book_id=c["book_id"])

    @app.post("/api/chapters/{cid}/clean")
    def clean_chapter(cid: str):
        """Run the AI cleanup again, starting from the original pasted text."""
        c = chapter_or_404(cid)
        if not workers.cleaner.available:
            raise HTTPException(400, "add DEEPSEEK_API_KEY to studio/.env and restart to use AI cleanup")
        if c["status"] == "generating":
            raise HTTPException(409, "pause or stop generation first")
        original = c["original_text"] or c["text"]
        store.update("chapters", cid, original_text=original, text=rule_clean(original),
                     clean_status="pending", clean_error=None)
        workers.clean_wake.set()
        return pub_chapter(chapter_or_404(cid), with_text=True)

    @app.post("/api/chapters/{cid}/revert")
    def revert_chapter(cid: str):
        """Throw away the cleanup and use the text exactly as pasted."""
        c = chapter_or_404(cid)
        if not c["original_text"]:
            raise HTTPException(400, "no original text stored")
        if c["status"] == "generating":
            raise HTTPException(409, "pause or stop generation first")
        store.update("chapters", cid, text=c["original_text"], clean_status="none", clean_error=None)
        return pub_chapter(chapter_or_404(cid), with_text=True)

    @app.post("/api/chapters/{cid}/generate")
    def generate(cid: str, restart: bool = False):
        c = chapter_or_404(cid)
        if not c["text"].strip():
            raise HTTPException(400, "chapter has no text")
        if c["status"] == "generating":
            raise HTTPException(409, "already generating")
        f = {"status": "queued", "queue_order": next_order(), "error": None, "cancel_requested": 0, "pause_requested": 0}
        if restart:
            f["built_hash"] = None
        store.update("chapters", cid, **f)
        store.event("info", "queue", f"Queued “{c['title']}”" + (" (from scratch)" if restart else ""), chapter_id=cid)
        workers.poke()
        return pub_chapter(chapter_or_404(cid))

    @app.post("/api/chapters/{cid}/pause")
    def pause(cid: str):
        c = chapter_or_404(cid)
        if c["status"] == "generating":
            store.update("chapters", cid, pause_requested=1)
        elif c["status"] == "queued":
            store.update("chapters", cid, status="paused")
        return pub_chapter(chapter_or_404(cid))

    @app.post("/api/chapters/{cid}/resume")
    def resume(cid: str):
        c = chapter_or_404(cid)
        if c["status"] in ("paused", "cancelled", "failed"):
            store.update("chapters", cid, status="queued", queue_order=next_order(), error=None)
            workers.poke()
        return pub_chapter(chapter_or_404(cid))

    @app.post("/api/chapters/{cid}/stop")
    def stop(cid: str):
        c = chapter_or_404(cid)
        if c["status"] == "generating":
            store.update("chapters", cid, cancel_requested=1)
        elif c["status"] in ("queued", "paused"):
            store.update("chapters", cid, status="cancelled")
        return pub_chapter(chapter_or_404(cid))

    @app.get("/api/chapters/{cid}/segments")
    def segments(cid: str):
        chapter_or_404(cid)
        rows = store.q("SELECT idx, text, pause_after, status, duration, version FROM segments WHERE chapter_id=? ORDER BY idx", (cid,))
        t = 0.0
        for r in rows:
            r["start"] = t
            t += r["duration"] or 0
        return rows

    @app.get("/api/chapters/{cid}/segments/{idx}/audio")
    def segment_audio(cid: str, idx: int):
        p = store.dir / "chapters" / cid / f"seg_{idx:05d}.wav"
        if not p.exists():
            raise HTTPException(404, "segment not ready")
        return FileResponse(p, media_type="audio/wav", headers={"Cache-Control": "no-cache"})

    @app.post("/api/chapters/{cid}/segments/{idx}/regenerate")
    def regen_segment(cid: str, idx: int):
        c = chapter_or_404(cid)
        if c["status"] == "generating":
            raise HTTPException(409, "wait until generation finishes")
        seg = store.q("SELECT status FROM segments WHERE chapter_id=? AND idx=?", (cid, idx), one=True)
        if not seg:
            raise HTTPException(404, "segment not found")
        store.q("UPDATE segments SET status='pending' WHERE chapter_id=? AND idx=?", (cid, idx))
        store.update("chapters", cid, status="queued", queue_order=next_order(), master_status="none",
                     video_status="none", seg_done=c["seg_done"] - (seg["status"] == "done"))
        store.event("info", "queue", f"Re-generating segment {idx + 1} of “{c['title']}”", chapter_id=cid)
        workers.poke()
        return pub_chapter(chapter_or_404(cid))

    @app.get("/api/chapters/{cid}/audio")
    def chapter_audio(cid: str, format: str = "mp3", download: bool = False):
        c = chapter_or_404(cid)
        if format not in ("mp3", "wav", "flac", "m4a"):
            raise HTTPException(400, "format must be mp3, flac or m4a")
        d = store.dir / "chapters" / cid
        # lossless request: FLAC (new masters) or WAV (masters made before FLAC)
        cands = [d / "master.flac", d / "master.wav"] if format in ("wav", "flac") else [d / f"master.{format}"]
        p = next((x for x in cands if x.exists()), None)
        if c["master_status"] != "done" or p is None:
            raise HTTPException(404, "audio not mastered yet")
        name = re.sub(r"[^\w\- .]", "_", c["title"]).strip() or cid
        mt = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".flac": "audio/flac", ".m4a": "audio/mp4"}[p.suffix]
        return FileResponse(p, media_type=mt, filename=f"{name}{p.suffix}" if download else None)

    @app.post("/api/chapters/{cid}/image")
    async def chapter_image(cid: str, file: UploadFile = File(...)):
        chapter_or_404(cid)
        store.update("chapters", cid, image=save_upload(file, await file.read()))
        return pub_chapter(chapter_or_404(cid))

    @app.delete("/api/chapters/{cid}/image")
    def chapter_image_delete(cid: str):
        chapter_or_404(cid)
        store.update("chapters", cid, image=None)
        return pub_chapter(chapter_or_404(cid))

    @app.get("/api/chapters/{cid}/artwork")
    def artwork(cid: str):
        return FileResponse(workers.image_for(chapter_or_404(cid)), headers={"Cache-Control": "no-cache"})

    @app.post("/api/chapters/{cid}/render")
    def render(cid: str):
        c = chapter_or_404(cid)
        if c["status"] != "done":
            raise HTTPException(409, "generate the audio first")
        if c["master_status"] in ("failed", "none"):
            store.update("chapters", cid, master_status="pending")
        store.update("chapters", cid, video_status="queued", video_progress=0, video_error=None)
        return pub_chapter(chapter_or_404(cid))

    @app.get("/api/channel")
    def get_channel():
        return store.get_setting("channel")

    @app.get("/api/channel/{name}")
    def channel_art(name: str):
        if name not in ("avatar.png", "banner.png"):
            raise HTTPException(404)
        f = store.dir / "channel" / name
        if not f.exists():
            raise HTTPException(404)
        return FileResponse(f, headers={"Cache-Control": "no-cache"})

    @app.put("/api/channel")
    def put_channel(body: dict):
        cur = dict(store.get_setting("channel") or {})
        cur.update({k: str(v)[:5000] for k, v in body.items() if k in ("name", "tagline", "about", "keywords", "schedule", "links")})
        store.set_setting("channel", cur)
        return cur

    @app.post("/api/remaster")
    def remaster(book_id: Optional[str] = None, chapter_id: Optional[str] = None):
        """Re-run mastering (tone EQ + loudness) on finished audio. No regeneration; videos are re-rendered after."""
        where, args = "status='done' AND master_status!='running'", []
        if chapter_id: where += " AND id=?"; args.append(chapter_id)
        elif book_id: where += " AND book_id=?"; args.append(book_id)
        rows = store.q(f"SELECT id, video_status FROM chapters WHERE {where}", tuple(args))
        for r in rows:
            f = {"master_status": "pending"}
            if r["video_status"] == "done":
                f.update(video_status="queued", video_progress=0, video_error=None)
            store.update("chapters", r["id"], **f)
        store.event("info", "master", f"Remastering {len(rows)} chapter(s) with the current voice tone")
        workers.poke()
        return {"queued": len(rows)}

    @app.get("/api/chapters/{cid}/thumbnail")
    def thumbnail(cid: str):
        """Preview of the YouTube thumbnail (rebuilt from the current artwork and AI headline)."""
        c = chapter_or_404(cid)
        return FileResponse(workers.thumbnail_for(c), media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/api/chapters/{cid}/video")
    def video(cid: str, download: bool = False):
        c = chapter_or_404(cid)
        p = store.dir / "chapters" / cid / "video.mp4"
        if c["video_status"] != "done" or not p.exists():
            raise HTTPException(404, "no video yet")
        name = re.sub(r"[^\w\- .]", "_", c["title"]).strip() or cid
        return FileResponse(p, media_type="video/mp4", filename=f"{name}.mp4" if download else None)

    def on_youtube(c: dict) -> bool:
        """Uploaded and still there (a video YouTube deleted or rejected can simply be uploaded again)."""
        if not c["yt_video_id"]:
            return False
        try:
            return (json.loads(c["yt_live"]) if isinstance(c["yt_live"], str) else (c["yt_live"] or {})).get("state") != "deleted"
        except (TypeError, ValueError):
            return True

    def too_long(c: dict) -> Optional[float]:
        """Hours, when the video would pass YouTube's 12-hour limit (YouTube deletes such uploads right away)."""
        secs = c["master_seconds"] if c["status"] == "done" and c["master_seconds"] else estimate_seconds(c["text"]) / max(0.5, c["speed"])
        return secs / 3600 if secs > YT_MAX_SECONDS else None

    def queue_upload(c: dict, body: UploadIn, publish_at: Optional[str] = None):
        """Generate (if needed) -> master -> render -> upload, with the chosen visibility and playlist."""
        cid = c["id"]
        if (h := too_long(c)):
            raise HTTPException(400, f"“{c['title']}” is {h:.1f} h long; YouTube's limit is 12 h. Split it in half first (… menu → Split in half)")
        if on_youtube(c) and not body.again:
            raise HTTPException(409, f"“{c['title']}” is already on YouTube (youtu.be/{c['yt_video_id']}); confirm to upload a second copy")
        if not c["text"].strip():
            raise HTTPException(400, f"“{c['title']}” has no text")
        if c["status"] in ("generating",) and c["yt_status"] in ("queued", "uploading"):
            return
        f = {"yt_privacy": body.privacy, "yt_publish_at": publish_at if publish_at is not None else (body.publish_at or None),
             "yt_playlist": int(body.playlist), "yt_status": "queued", "yt_progress": 0, "yt_error": None}
        if body.ai_meta and body.fresh_meta and body.title is None:
            f.update(yt_title=None, yt_description=None, yt_tags=None)  # AI rewrites them right before upload
        if body.title is not None:
            f["yt_title"] = body.title.strip() or None
        if body.description is not None:
            f["yt_description"] = body.description.strip() or None
        if body.tags is not None:
            f["yt_tags"] = body.tags.strip() or None
        if not body.ai_meta and not (f.get("yt_title") or c["yt_title"]):
            f["yt_title"] = c["title"][:100]  # AI off: plain chapter title
        if c["status"] != "done":
            # one click from text to YouTube: queue the audio first, the rest follows automatically
            if c["status"] not in ("queued", "generating"):
                f.update(status="queued", queue_order=next_order(), error=None, cancel_requested=0, pause_requested=0)
            f.update(video_status="queued", video_progress=0)
        else:
            if c["master_status"] in ("failed", "none"):
                f["master_status"] = "pending"
            if c["video_status"] in ("none", "failed"):
                f.update(video_status="queued", video_progress=0)
        store.update("chapters", cid, **f)
        store.event("info", "youtube", f"Queued for YouTube ({body.privacy}{', playlist' if body.playlist else ', single video'}"
                    + (f", publishes {f['yt_publish_at'][:16].replace('T', ' ')}" if f["yt_publish_at"] else "") + f"): “{c['title']}”", chapter_id=cid)
        workers.poke()

    @app.post("/api/chapters/{cid}/youtube")
    def youtube_upload(cid: str, body: Optional[UploadIn] = None):
        c = chapter_or_404(cid)
        if not yt.connected():
            raise HTTPException(400, "connect YouTube first (Settings)")
        if body is None:
            raise HTTPException(400, "choose visibility and playlist")
        queue_upload(c, body)
        return pub_chapter(chapter_or_404(cid))

    @app.post("/api/books/{bid}/youtube")
    def youtube_upload_many(bid: str, body: BulkUploadIn):
        """Upload several chapters as separate videos, in reading order, optionally one every N hours."""
        from datetime import datetime, timedelta, timezone
        book_or_404(bid)
        if not yt.connected():
            raise HTTPException(400, "connect YouTube first (Settings)")
        rows = sorted((chapter_or_404(i) for i in dict.fromkeys(body.ids)), key=lambda r: (r["position"], r["created_at"]))
        start = None
        if body.publish_at:
            start = datetime.fromisoformat(body.publish_at.replace("Z", "+00:00"))
        skipped = [c["title"] for c in rows if on_youtube(c)]
        rows = [c for c in rows if not on_youtube(c)]
        for n, c in enumerate(rows):
            when = (start + timedelta(hours=body.every_hours * n)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if start else ""
            queue_upload(c, UploadIn(privacy=body.privacy, playlist=body.playlist, ai_meta=body.ai_meta), publish_at=when)
        return {"queued": len(rows), "skipped_already_uploaded": skipped}

    @app.post("/api/books/{bid}/playlist")
    def make_playlist(bid: str, body: PlaylistIn):
        b = book_or_404(bid)
        if not yt.connected():
            raise HTTPException(400, "connect YouTube first (Settings)")
        store.update("books", bid, yt_playlist_privacy=body.privacy)
        try:
            pl = workers.ensure_playlist(book_or_404(bid))
        except YouTubeError as e:
            raise HTTPException(502, str(e))
        return {"playlist_id": pl, "url": f"https://www.youtube.com/playlist?list={pl}"}

    @app.post("/api/chapters/{cid}/youtube/refresh")
    def youtube_refresh(cid: str):
        c = chapter_or_404(cid)
        if not c["yt_video_id"]:
            raise HTTPException(400, "not uploaded")
        try:
            r = yt.video_status(c["yt_video_id"]) or {}
            store.update("chapters", cid, yt_live=None)  # re-follow it from now
            workers.poke()
            return r
        except YouTubeError as e:
            raise HTTPException(502, str(e))

    @app.post("/api/chapters/{cid}/share")
    def share_chapter(cid: str, enable: bool = True):
        chapter_or_404(cid)
        store.update("chapters", cid, share_token=secrets.token_urlsafe(10) if enable else None)
        return pub_chapter(chapter_or_404(cid))

    # --------------------------------------------------------- queue
    @app.get("/api/queue")
    def queue():
        rows = store.q("""SELECT c.*, b.title AS book_title FROM chapters c JOIN books b ON b.id=c.book_id
                          WHERE c.status IN ('generating','queued','paused') ORDER BY
                          CASE c.status WHEN 'generating' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END, c.queue_order""")
        return [pub_chapter(r) for r in rows]

    @app.post("/api/queue/pause")
    def queue_pause():
        store.set_setting("queue_paused", True)
        store.event("info", "queue", "Queue paused (current batch finishes first)")
        return {"queue_paused": True}

    @app.post("/api/queue/resume")
    def queue_resume():
        store.set_setting("queue_paused", False)
        store.event("info", "queue", "Queue resumed")
        workers.poke()
        return {"queue_paused": False}

    @app.post("/api/queue/order")
    def queue_order(body: OrderIn):
        with store.lock:
            for i, cid in enumerate(body.ids):
                store.db.execute("UPDATE chapters SET queue_order=? WHERE id=?", (i + 1, cid))
        store.bump()
        return {"ok": True}

    # -------------------------------------------------------- events
    @app.get("/api/events")
    def events(level: str = "", chapter_id: str = "", limit: int = 200):
        sql, args = "SELECT * FROM events WHERE 1=1", []
        if level:
            sql += " AND level=?"
            args.append(level)
        if chapter_id:
            sql += " AND chapter_id=?"
            args.append(chapter_id)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(1, min(limit, 1000)))
        return store.q(sql, args)

    @app.delete("/api/events", status_code=204)
    def clear_events():
        store.q("DELETE FROM events")

    # ------------------------------------------------------ settings
    @app.get("/api/settings")
    def get_settings():
        return {k: store.get_setting(k) for k in ("stream_threshold", "loudness_target", "voice_tone", "narration_speed",
                                                  "video_encoder", "auto_cleanup", "yt_auto_meta")}

    @app.patch("/api/settings")
    def patch_settings(body: SettingsIn):
        f = body.model_dump(exclude_none=True)
        old_speed = float(store.get_setting("narration_speed"))
        for k, v in f.items():
            store.set_setting(k, v)
        if "narration_speed" in f and abs(f["narration_speed"] - old_speed) > 1e-6:
            apply_speed(old_speed, f["narration_speed"])
        return get_settings()

    def apply_speed(old: float, new: float):
        """New default tempo for every chapter still on the old default and not on YouTube yet.
        Only a remaster is needed (tempo is applied when mastering), never a regeneration."""
        rows = store.q("SELECT id, status, master_status, video_status FROM chapters "
                       "WHERE abs(speed-?)<1e-6 AND yt_video_id IS NULL", (old,))
        remaster = 0
        for r in rows:
            f = {"speed": new}
            if r["status"] == "done" and r["master_status"] != "running":
                f["master_status"] = "pending"; remaster += 1
                if r["video_status"] == "done":
                    f.update(video_status="queued", video_progress=0, video_error=None)
            store.update("chapters", r["id"], **f)
        store.event("info", "master", f"Narration speed {new:g}× for {len(rows)} chapter(s); remastering {remaster}")
        workers.poke()

    # ------------------------------------------------------- youtube
    def redirect_uri(request: Request) -> str:
        base = os.environ.get("STUDIO_PUBLIC_URL") or str(request.base_url)
        return base.rstrip("/") + "/api/youtube/callback"

    @app.get("/api/youtube")
    def yt_info(request: Request):
        return {"configured": yt.configured(), "connected": yt.connected(), "channel": store.get_setting("yt_channel"),
                "client_id": yt.client.get("client_id", ""), "redirect_uri": redirect_uri(request)}

    @app.post("/api/youtube/client")
    def yt_client(body: YTClientIn):
        cid, sec = body.client_id.strip(), body.client_secret.strip()
        if body.json_blob.strip():
            try:
                j = json.loads(body.json_blob)
                j = j.get("web") or j.get("installed") or j
                cid, sec = j["client_id"], j["client_secret"]
            except Exception:
                raise HTTPException(400, "could not read client_secret JSON")
        if not cid or not sec:
            raise HTTPException(400, "client id and secret are required")
        store.set_setting("yt_client", {"client_id": cid, "client_secret": sec})
        return {"ok": True}

    @app.get("/api/youtube/connect")
    def yt_connect(request: Request):
        if not yt.configured():
            raise HTTPException(400, "save the OAuth client first")
        state = secrets.token_urlsafe(16)
        store.set_setting("yt_state", state)
        return RedirectResponse(yt.auth_url(redirect_uri(request), state))

    @app.get("/api/youtube/callback")
    def yt_callback(request: Request, code: str = "", state: str = "", error: str = ""):
        if error:
            return RedirectResponse(f"/settings?yt_error={error}")
        if not state or state != store.get_setting("yt_state"):
            return RedirectResponse("/settings?yt_error=state_mismatch")
        try:
            yt.exchange(code, redirect_uri(request))
            ch = store.get_setting("yt_channel")
            store.event("info", "youtube", f"Connected YouTube channel {ch['title'] if ch else '(no channel found)'}")
        except YouTubeError as e:
            store.event("error", "youtube", str(e))
            return RedirectResponse("/settings?yt_error=exchange_failed")
        return RedirectResponse("/settings?yt=connected")

    @app.post("/api/youtube/disconnect")
    def yt_disconnect():
        yt.disconnect()
        store.event("info", "youtube", "Disconnected YouTube")
        return {"ok": True}

    @app.get("/api/youtube/playlists")
    def yt_playlists():
        try:
            return yt.playlists()
        except YouTubeError as e:
            raise HTTPException(502, str(e))

    # -------------------------------------------------------- public
    def public_target(token: str):
        b = store.q("SELECT * FROM books WHERE share_token=?", (token,), one=True)
        if b:
            return b, store.q("SELECT * FROM chapters WHERE book_id=? AND master_status='done' ORDER BY position", (b["id"],))
        c = store.q("SELECT * FROM chapters WHERE share_token=? AND master_status='done'", (token,), one=True)
        if c:
            return store.q("SELECT * FROM books WHERE id=?", (c["book_id"],), one=True), [c]
        raise HTTPException(404, "link not found or disabled")

    @app.get("/api/public/{token}")
    def public_info(token: str):
        b, chs = public_target(token)
        return {"book": {"title": b["title"], "author": b["author"], "description": b["description"],
                         "has_cover": bool(b["cover"])},
                "chapters": [{"id": c["id"], "title": c["title"], "description": c["description"],
                              "duration": c["master_seconds"] or c["audio_seconds"]} for c in chs]}

    @app.get("/api/public/{token}/cover")
    def public_cover(token: str):
        b, _ = public_target(token)
        if not b["cover"]:
            raise HTTPException(404)
        return FileResponse(store.image_path(b["cover"]))

    @app.get("/api/public/{token}/chapters/{cid}/audio")
    def public_audio(token: str, cid: str):
        _, chs = public_target(token)
        if cid not in {c["id"] for c in chs}:
            raise HTTPException(404)
        return FileResponse(store.dir / "chapters" / cid / "master.mp3", media_type="audio/mpeg")

    # ------------------------------------------------------ frontend
    if (DIST / "assets").exists():
        app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404)
        f = (DIST / path).resolve()
        if path and f.is_file() and DIST.resolve() in f.parents:
            return FileResponse(f)
        index = DIST / "index.html"
        if not index.exists():
            return HTMLResponse("<h3>Frontend not built.</h3><p>Run <code>./studio/run.sh</code> "
                                "(it builds the web app) or <code>cd studio/web && npm ci && npm run build</code>.</p>",
                                status_code=503)
        return FileResponse(index)

    workers.start()
    return app


def main():
    ap = argparse.ArgumentParser(description="Narrator Studio server")
    ap.add_argument("--model", default=os.environ.get("STUDIO_MODEL", str(REPO / "Qwen3-TTS-12Hz-1.7B-CustomVoice")))
    ap.add_argument("--host", default=os.environ.get("STUDIO_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("STUDIO_PORT", 8010)))
    ap.add_argument("--device", default=os.environ.get("STUDIO_DEVICE", "cuda:0"))
    ap.add_argument("--batch-size", type=int, default=int(os.environ.get("STUDIO_BATCH_SIZE", 8)))
    ap.add_argument("--no-fast", action="store_true", help="use the original (slow) HF decode loop")
    ap.add_argument("--data", default=os.environ.get("STUDIO_DATA", str(ROOT / "data")))
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    password = os.environ.get("STUDIO_PASSWORD") or None
    # One server per data dir: a second copy would load the model again (VRAM
    # doubles, OOM halves the batch) and its worker would fight over the queue.
    import fcntl, socket
    Path(args.data).mkdir(parents=True, exist_ok=True)
    lock = open(Path(args.data) / "studio.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit(f"Another Narrator Studio is already running on {args.data}. Stop it first.")
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((args.host, args.port))
        except OSError:
            raise SystemExit(f"Port {args.port} is busy. Stop the other process or set STUDIO_PORT.")
    store = Store(Path(args.data))
    engine = Engine(args.model, device=args.device, batch_size=args.batch_size, fast=not args.no_fast)
    app = create_app(store, engine, password)
    log.info("Narrator Studio on http://%s:%d (password %s)", args.host, args.port, "on" if password else "off")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
