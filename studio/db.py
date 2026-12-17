"""SQLite storage (WAL) + change counter for live updates."""

from __future__ import annotations

import json
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS books (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  author TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  cover TEXT,
  speaker TEXT NOT NULL DEFAULT 'Ryan',
  language TEXT NOT NULL DEFAULT 'Auto',
  instruct TEXT NOT NULL DEFAULT '',
  temperature REAL NOT NULL DEFAULT 0.9,
  yt_playlist_id TEXT,
  share_token TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chapters (
  id TEXT PRIMARY KEY,
  book_id TEXT NOT NULL REFERENCES books(id) ON DELETE CASCADE,
  position INTEGER NOT NULL DEFAULT 0,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '',
  speaker TEXT NOT NULL DEFAULT 'Ryan',
  language TEXT NOT NULL DEFAULT 'Auto',
  instruct TEXT NOT NULL DEFAULT '',
  temperature REAL NOT NULL DEFAULT 0.9,
  seed INTEGER,
  chunk_chars INTEGER NOT NULL DEFAULT 280,
  speed REAL NOT NULL DEFAULT 1.0,
  status TEXT NOT NULL DEFAULT 'draft',
  queue_order REAL,
  error TEXT,
  seg_done INTEGER NOT NULL DEFAULT 0,
  seg_total INTEGER NOT NULL DEFAULT 0,
  audio_seconds REAL NOT NULL DEFAULT 0,
  gen_seconds REAL NOT NULL DEFAULT 0,
  built_hash TEXT,
  master_status TEXT NOT NULL DEFAULT 'none',
  master_error TEXT,
  master_seconds REAL,
  image TEXT,
  video_style TEXT NOT NULL DEFAULT 'still',
  video_title_overlay INTEGER NOT NULL DEFAULT 1,
  video_status TEXT NOT NULL DEFAULT 'none',
  video_progress REAL NOT NULL DEFAULT 0,
  video_error TEXT,
  yt_title TEXT, yt_description TEXT, yt_tags TEXT,
  yt_privacy TEXT NOT NULL DEFAULT 'private',
  yt_publish_at TEXT,
  yt_category TEXT NOT NULL DEFAULT '24',
  yt_made_for_kids INTEGER NOT NULL DEFAULT 0,
  yt_synthetic INTEGER NOT NULL DEFAULT 1,
  yt_playlist INTEGER NOT NULL DEFAULT 1,
  yt_status TEXT NOT NULL DEFAULT 'none',
  yt_progress REAL NOT NULL DEFAULT 0,
  yt_video_id TEXT,
  yt_error TEXT,
  yt_uploaded_at REAL,
  share_token TEXT,
  pause_requested INTEGER NOT NULL DEFAULT 0,
  cancel_requested INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  started_at REAL,
  finished_at REAL
);
CREATE INDEX IF NOT EXISTS idx_ch_book ON chapters(book_id, position);
CREATE INDEX IF NOT EXISTS idx_ch_status ON chapters(status, queue_order);
CREATE TABLE IF NOT EXISTS segments (
  chapter_id TEXT NOT NULL REFERENCES chapters(id) ON DELETE CASCADE,
  idx INTEGER NOT NULL,
  text TEXT NOT NULL,
  pause_after REAL NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  duration REAL,
  version INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (chapter_id, idx)
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  level TEXT NOT NULL,
  kind TEXT NOT NULL,
  book_id TEXT, chapter_id TEXT,
  message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  chapter_id TEXT,
  batch INTEGER, segments INTEGER,
  audio_seconds REAL, gen_seconds REAL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

DEFAULT_SETTINGS = {
    "channel": {
        "name": "",          # your channel name: set it in Settings -> Channel profile
        "tagline": "",
        "about": "",
        "keywords": "",
        "schedule": "New chapters every day",
        "links": "",
    },
    "queue_paused": False,
    "stream_threshold": 60,       # seconds of audio buffered before live playback is offered
    "loudness_target": -16.0,
    "voice_tone": 1.0,            # de-harsh EQ on masters: 0 off, 1 soft, 1.5 extra soft
    "narration_speed": 1.25,      # playback tempo of new masters (pitch kept); the model itself talks ~143 wpm
    "video_encoder": "libx264",
    "session_secret": None,
    "auto_cleanup": True,         # clean pasted text with DeepSeek before narration
    "yt_auto_meta": True,         # write title/description/tags with AI when uploading with empty fields
    "cleanup_usage": {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0},
}

# columns added after the first release (ALTER TABLE on old databases)
MIGRATIONS = [
    ("chapters", "original_text", "TEXT"),                       # text as pasted, before cleanup
    ("chapters", "clean_status", "TEXT NOT NULL DEFAULT 'none'"),  # none|pending|running|done|failed
    ("chapters", "clean_error", "TEXT"),
    ("chapters", "markers", "TEXT"),                  # JSON [{title, start}] for merged chapters (YouTube timestamps)
    ("books", "yt_niche", "TEXT NOT NULL DEFAULT ''"),
    ("chapters", "yt_extra", "TEXT"),
    ("chapters", "yt_live", "TEXT"),
    ("chapters", "master_progress", "REAL NOT NULL DEFAULT 0"),                  # JSON: YouTube-side state (processing, privacy, checks)                 # JSON: AI title options, pinned comment, thumbnail text
    ("books", "yt_playlist_privacy", "TEXT NOT NULL DEFAULT 'public'"),  # search phrase for niche research, e.g. "xianxia audiobook"
]


def new_id() -> str:
    return uuid.uuid4().hex[:12]


class Store:
    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir)
        for sub in ("chapters", "images", "tmp"):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.dir / "studio.db", check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.version = 0
        self.changed = threading.Condition()
        with self.lock:
            self.db.executescript(SCHEMA)
            have = {(t, r[1]) for t in {m[0] for m in MIGRATIONS}
                    for r in self.db.execute(f"PRAGMA table_info({t})")}
            for table, col, decl in MIGRATIONS:
                if (table, col) not in have:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
            self.db.execute("UPDATE chapters SET clean_status='pending' WHERE clean_status='running'")
            # interrupted work from a previous run goes back to the queue / pending
            self.db.execute("UPDATE chapters SET status='queued' WHERE status='generating'")
            self.db.execute("UPDATE chapters SET master_status='pending' WHERE master_status='running'")
            self.db.execute("UPDATE chapters SET video_status='queued' WHERE video_status='rendering'")
            self.db.execute("UPDATE chapters SET yt_status='queued' WHERE yt_status='uploading'")
        if self.get_setting("session_secret") is None:
            self.set_setting("session_secret", secrets.token_hex(32))

    # ------------------------------------------------------------- basics
    def q(self, sql, args=(), one=False):
        with self.lock:
            cur = self.db.execute(sql, args)
            rows = [dict(r) for r in cur.fetchall()]
            if not sql.lstrip().upper().startswith("SELECT"):
                self.bump()
        return (rows[0] if rows else None) if one else rows

    def bump(self):
        with self.changed:
            self.version += 1
            self.changed.notify_all()

    def wait_change(self, since: int, timeout: float) -> int:
        with self.changed:
            if self.version == since:
                self.changed.wait(timeout)
            return self.version

    def update(self, table, id_, **fields):
        if not fields:
            return
        fields.setdefault("updated_at", time.time()) if table in ("books", "chapters") else None
        cols = ", ".join(f"{k}=?" for k in fields)
        self.q(f"UPDATE {table} SET {cols} WHERE id=?", (*fields.values(), id_))

    def event(self, level, kind, message, book_id=None, chapter_id=None):
        if chapter_id and not book_id:
            r = self.q("SELECT book_id FROM chapters WHERE id=?", (chapter_id,), one=True)
            book_id = r and r["book_id"]
        self.q("INSERT INTO events (ts, level, kind, book_id, chapter_id, message) VALUES (?,?,?,?,?,?)",
               (time.time(), level, kind, book_id, chapter_id, message))

    # ----------------------------------------------------------- settings
    def get_setting(self, key, default=None):
        r = self.q("SELECT value FROM settings WHERE key=?", (key,), one=True)
        if r is None:
            return DEFAULT_SETTINGS.get(key, default)
        return json.loads(r["value"])

    def set_setting(self, key, value):
        self.q("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, json.dumps(value)))

    # -------------------------------------------------------------- paths
    def chapter_dir(self, cid: str) -> Path:
        d = self.dir / "chapters" / cid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def segment_path(self, cid: str, idx: int) -> Path:
        return self.chapter_dir(cid) / f"seg_{idx:05d}.wav"

    def master_path(self, cid: str, ext: str) -> Path:
        return self.chapter_dir(cid) / f"master.{ext}"

    def video_path(self, cid: str) -> Path:
        return self.chapter_dir(cid) / "video.mp4"

    def image_path(self, name: str) -> Path:
        return self.dir / "images" / name
