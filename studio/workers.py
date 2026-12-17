"""
Background workers. Each runs in its own thread so the GPU never waits on ffmpeg or the network:

  GPU worker    : queued chapters -> segments -> one continuous stream of sentences across chapters
                  (every GPU slot always busy) -> live-playable segment files
  post worker   : delivery check, trimming and saving of each finished sentence (CPU), next to the GPU
  media worker  : mastering (loudness, tempo, mp3) and video rendering (ffmpeg, CPU)
  upload worker : YouTube uploads (network)
  cleanup pool  : DeepSeek text cleanup, runs ahead of the GPU so it never waits on the network
"""

from __future__ import annotations

import hashlib
import zlib
import json
import re
import logging
import queue
import threading
import time
import traceback
from collections import deque

import numpy as np
import torch

from .cleanup import Cleaner, CleanupError
from .engine import Job
from .ytmeta import Writer, research
from .media import analyze, check_media, make_thumbnail, take_score, make_title_card, master, render_video, write_segment
from .textsplit import split_text
from .youtube import YouTubeError, build_metadata

log = logging.getLogger("studio.workers")


def text_hash(ch: dict) -> str:
    key = "|".join(str(ch[k]) for k in ("text", "speaker", "language", "instruct", "temperature", "chunk_chars"))
    return hashlib.sha1(key.encode()).hexdigest()



def _norm(t: str) -> str:
    return re.sub(r"[^a-z0-9]", "", t.lower())


def part_starts(marks: list, segs: list) -> list[int]:
    """Index of the segment where each part of a merged chapter begins, searched in order.
    A part begins with its heading, as written ("Chapter 440: Title") or as the spoken title segment
    ("Chapter 440. Title."); the chapter number decides. Falls back to the char offset."""
    chars, c = [], 0
    for sg in segs:
        chars.append(c); c += len(sg["text"]) + 2
    out, lo = [], 0
    for m in marks:
        num = re.match(r"\s*chapter\s*(\d+)", m["title"], re.I)
        pat = re.compile(rf"\s*chapter\s*0*{num.group(1)}(?!\d)", re.I) if num else None
        head = _norm(m["title"])[:24]
        i = next((k for k in range(lo, len(segs)) if (pat.match(segs[k]["text"]) if pat else _norm(segs[k]["text"]).startswith(head))), None)
        if i is None:
            i = max(lo, max([k for k, cc in enumerate(chars) if cc <= m.get("char", 0)] or [0]))
        out.append(i); lo = i + 1 if i + 1 < len(segs) else i
    return out

class Workers:
    def __init__(self, store, engine, youtube):
        self.store, self.engine, self.yt = store, engine, youtube
        self.current = None  # live info about the chapter on the GPU
        self.wake = threading.Event()
        self.cleaner = Cleaner()
        self.cleaner.on_usage = self._add_usage
        self.writer = Writer(self.cleaner)
        self._usage_lock = threading.Lock()
        self.clean_wake = threading.Event()
        self._claim = threading.Lock()
        self._qc_ref: dict = {}
        # ---- stream session (continuous batching across chapters)
        self._sl = threading.RLock()
        self._feed: list = []          # chapters being fed to the GPU, oldest first
        self._flight: dict = {}        # (chapter id, idx) -> Job the engine has taken and we have not saved yet
        self._redo: deque = deque()    # sentences to generate again first (did not finish / sounded off)
        self._hold: dict = {}          # (chapter id, idx) -> (wav, score, why): first take, waiting for its retake
        self._acct: dict = {}          # chapter id -> running totals between flushes to the database
        self._post_q: queue.Queue = queue.Queue()
        self._ctl = (0.0, "run")
        self._replan = [0.0, False]    # next backlog check, restart the pass at full size

    def start(self):
        loops = [(self._gpu_loop, "gpu"), (self._media_loop, "media"), (self._render_loop, "render"), (self._upload_loop, "upload")]
        if getattr(self.engine, "stream_mode", False):
            loops.append((self._post_loop, "post"))
        loops += [(self._clean_loop, f"clean{i}") for i in range(2)]
        for fn, name in loops:
            threading.Thread(target=fn, name=f"studio-{name}", daemon=True).start()

    def _add_usage(self, u: dict):
        with self._usage_lock:
            tot = dict(self.store.get_setting("cleanup_usage") or {})
            tot["calls"] = tot.get("calls", 0) + 1
            for k in ("prompt_tokens", "completion_tokens"):
                tot[k] = tot.get(k, 0) + int(u.get(k, 0))
            self.store.set_setting("cleanup_usage", tot)

    def resolve_markers(self, ch: dict):
        """Start time of each merged chapter: the segment that begins with its heading (char offset as fallback)."""
        import json as _json
        if not ch.get("markers"):
            return None
        marks = _json.loads(ch["markers"])
        segs = self.store.q("SELECT text, duration FROM segments WHERE chapter_id=? ORDER BY idx", (ch["id"],))
        if not segs:
            return marks
        starts, t = [], 0.0
        for sg in segs:
            starts.append(t); t += sg["duration"] or 0
        for m, i in zip(marks, part_starts(marks, segs)):
            m["start"] = starts[i]
        return marks

    def ensure_playlist(self, book: dict) -> str:
        """The book's playlist on YouTube, created on first use (title + AI/plain description)."""
        if book.get("yt_playlist_id"):
            return book["yt_playlist_id"]
        desc = book.get("description") or ""
        if self.writer.available:
            try:
                desc = self.writer.playlist_description(book)
            except Exception as e:
                log.warning("playlist description: %s", e)
        title = f"{book['title']} | Full Audiobook (All Chapters in Order)"[:150]
        pl = self.yt.create_playlist(title, desc, book.get("yt_playlist_privacy") or "public")
        self.store.update("books", book["id"], yt_playlist_id=pl)
        self.store.event("info", "youtube", f"Created playlist for “{book['title']}”", book_id=book["id"])
        return pl

    def suggest_meta(self, ch: dict, recap: bool = False) -> dict:
        import json as _json
        book = self.store.q("SELECT * FROM books WHERE id=?", (ch["book_id"],), one=True) or {}
        query = book.get("yt_niche") or f"{book.get('title', '')} audiobook"
        data = research(self.store, query)
        pl = f"https://www.youtube.com/playlist?list={book['yt_playlist_id']}" if book.get("yt_playlist_id") else None
        markers = self.resolve_markers(ch)
        prev = self.store.q("""SELECT title, yt_video_id FROM chapters WHERE book_id=? AND position<? AND yt_video_id IS NOT NULL
                               ORDER BY position DESC LIMIT 1""", (ch["book_id"], ch["position"]), one=True)
        return self.writer.suggest(prev=prev, book=book, chapter=ch, markers=markers, research_data=data, playlist_url=pl, recap=recap, channel=self.store.get_setting("channel"))

    # ============================================================= cleanup
    def _clean_loop(self):
        while True:
            try:
                with self._claim:  # two threads: never pick the same chapter
                    ch = self.store.q("""SELECT * FROM chapters WHERE clean_status='pending'
                                         ORDER BY status='queued' DESC, queue_order, created_at LIMIT 1""", one=True)
                    if ch:
                        self.store.update("chapters", ch["id"], clean_status="running", clean_error=None)
                if not ch:
                    self.clean_wake.wait(3); self.clean_wake.clear(); continue
                self._clean(ch)
            except Exception:
                log.exception("cleanup loop error")
                time.sleep(2)

    def _clean(self, ch):
        s, cid = self.store, ch["id"]
        src = ch["original_text"] or ch["text"]
        t0 = time.time()
        try:
            out, warnings = self.cleaner.clean(src)
        except CleanupError as e:
            # never block narration on the network: the rule-cleaned text is still used
            s.update("chapters", cid, clean_status="failed", clean_error=str(e)[:300])
            s.event("warn", "cleanup", f"AI cleanup failed for “{ch['title']}”: {e}. Using the basic cleanup.", chapter_id=cid)
            self.poke()
            return
        row = s.q("SELECT text, original_text, status FROM chapters WHERE id=?", (cid,), one=True)
        if not row or row["status"] == "generating" or row["text"] != ch["text"]:
            # edited by hand (or already narrating) while we were cleaning: the user's text wins
            s.update("chapters", cid, clean_status="none")
            return
        s.update("chapters", cid, text=out, clean_status="done",
                 clean_error="; ".join(warnings)[:300] if warnings else None)
        s.event("warn" if warnings else "info", "cleanup",
                f"Cleaned “{ch['title']}” with AI in {time.time() - t0:.0f}s"
                + (f" ({len(warnings)} part(s) kept as-is)" if warnings else ""), chapter_id=cid)
        self.poke()

    def poke(self):
        self.wake.set()

    # ================================================================= GPU
    def build_segments(self, ch: dict):
        """(Re)create segment rows from the chapter text; drop stale audio."""
        s = self.store
        d = s.chapter_dir(ch["id"])
        for f in d.glob("seg_*.wav"):
            f.unlink()
        for ext in ("wav", "flac", "mp3", "m4a"):
            s.master_path(ch["id"], ext).unlink(missing_ok=True)
        s.q("DELETE FROM segments WHERE chapter_id=?", (ch["id"],))
        chunks = split_text(ch["text"], ch["chunk_chars"], int(ch["chunk_chars"] * 1.5))
        with s.lock:
            s.db.executemany("INSERT INTO segments (chapter_id, idx, text, pause_after) VALUES (?,?,?,?)",
                             [(ch["id"], c.index, c.text, c.pause_after) for c in chunks])
        s.update("chapters", ch["id"], seg_total=len(chunks), seg_done=0, audio_seconds=0, gen_seconds=0,
                 built_hash=text_hash(ch), master_status="none",
                 video_status="queued" if ch["video_status"] == "queued" else "none", video_progress=0)  # keep a pending "render & upload"
        return len(chunks)

    def _gpu_loop(self):
        self.engine.load()
        if self.engine.status != "ready":
            self.store.event("error", "engine", f"Model failed to load: {self.engine.error}")
            return
        self.store.event("info", "engine", f"Model ready (fast mode {'on' if self.engine.fast else 'off'})")
        while True:
            try:
                if self.store.get_setting("queue_paused"):
                    self.wake.wait(2); self.wake.clear(); continue
                if self.engine.stream_mode:
                    if not self._session():
                        self.wake.wait(2); self.wake.clear()
                    continue
                ch = self.store.q("SELECT * FROM chapters WHERE status='queued' AND clean_status NOT IN ('pending','running') ORDER BY queue_order, created_at LIMIT 1", one=True)
                if not ch:
                    self.wake.wait(2); self.wake.clear(); continue
                self._generate(ch)
            except Exception:
                log.exception("gpu loop error")
                try:
                    self._session_end(error=True)
                except Exception:
                    log.exception("session cleanup failed")
                time.sleep(2)

    # ------------------------------------------------------------ stream session
    NEXT_CHAPTER = ("SELECT * FROM chapters WHERE status='queued' AND clean_status NOT IN ('pending','running') "
                    "ORDER BY queue_order, created_at LIMIT 1")

    def _session(self) -> bool:
        """
        One continuous pass over everything that is queued: sentences are fed to the GPU in reading order,
        chapter after chapter, so every slot stays busy; a finished chapter goes straight to mastering while
        the next ones are already being spoken. Returns False when there was nothing to do.
        """
        s = self.store
        if not s.q(self.NEXT_CHAPTER, one=True):
            return False
        chunk = s.q("SELECT MAX(chunk_chars) n FROM chapters WHERE status='queued'", one=True)["n"] or 280
        self._ctl = (0.0, "run")
        self._replan = [time.time() + 5, False]
        t0 = time.time()
        try:
            tot = self.engine.stream(self._take, lambda job, wav, info: self._post_q.put((job, wav, info)),
                                     self._exhausted, self._control, self._giveback, max_chars=int(chunk * 1.05),
                                     expect=self._backlog())
        finally:
            self._session_end()
        if tot.rows:
            audio = tot.row_frames / 12.5
            log.info("session: %d sentences, %.1f min of audio in %.0fs (%.1fx realtime, %d slots)",
                     tot.rows, audio / 60, time.time() - t0, audio / max(1e-6, time.time() - t0), tot.B)
        return True

    def _backlog(self) -> int:
        """About how many sentences are waiting to be spoken."""
        r = self.store.q("SELECT COALESCE(SUM(CASE WHEN seg_total > 0 THEN MAX(seg_total - seg_done, 0) ELSE LENGTH(text) / 150 + 1 END), 0) n "
                         "FROM chapters WHERE status IN ('queued', 'generating')", one=True)
        return int(r["n"])

    def _session_end(self, error: bool = False):
        """Leave nothing half-claimed: save what is finished, put unfinished chapters back in line."""
        s = self.store
        self._post_q.join()   # every finished take is saved before we look at what is left
        with self._sl:
            feeds, self._feed = self._feed, []
            self._flight.clear(); self._redo.clear(); self._hold.clear()
        for f in feeds:
            row = s.q("SELECT status FROM chapters WHERE id=?", (f["id"],), one=True)
            self._flush(f["id"], final=True)
            if row and row["status"] == "generating":
                pending = s.q("SELECT COUNT(*) n FROM segments WHERE chapter_id=? AND status='pending'", (f["id"],), one=True)["n"]
                if pending == 0:
                    self._finish_chapter(f["id"])
                else:
                    s.update("chapters", f["id"], status="queued")  # paused queue / stop: stays first in line
        with self._sl:
            rest = list(self._acct)
        for cid in rest:   # chapters paused / stopped during the pass: count the takes saved after that
            self._flush(cid, final=True)
        with self._sl:
            self._acct.clear()
        if self.engine.talker is not None:
            self.engine.talker.clear()   # give the slot memory back while idle (re-made in ~0.3 s)
        self._idle()

    def _open_next(self):
        """Start feeding the next queued chapter. Called with self._sl held."""
        s = self.store
        while True:
            ch = s.q(self.NEXT_CHAPTER, one=True)
            if not ch:
                return None
            cid = ch["id"]
            if ch["built_hash"] != text_hash(ch) or ch["seg_total"] == 0:
                if not self.build_segments(ch):
                    s.update("chapters", cid, status="failed", error="Nothing speakable in the text")
                    continue
            s.update("chapters", cid, status="generating", error=None, pause_requested=0, cancel_requested=0,
                     started_at=time.time(), finished_at=None)
            s.event("info", "generate", f"Started generating “{ch['title']}”", chapter_id=cid)
            f = {"id": cid, "title": ch["title"], "cursor": -1, "dry": False, "t0": time.time(), "speaker": ch["speaker"],
                 "language": ch["language"], "instruct": ch["instruct"] or "", "temperature": ch["temperature"]}
            self._feed.append(f)
            self._acct[cid] = {"audio": 0.0, "gen": 0.0, "n": 0, "t": 0.0, "t_run": time.time(), "run": [0, 0.0, 0.0],
                               "notes": [], "unfinished": 0}
            if not s.q("SELECT 1 FROM segments WHERE chapter_id=? AND status='pending' LIMIT 1", (cid,), one=True):
                self._finish_chapter(cid)   # everything was already spoken
                continue
            return f

    def _take(self, n: int):
        """Next sentences for the GPU: retakes first, then reading order, opening the next chapter as needed."""
        s, out = self.store, []
        with self._sl:
            while self._redo and len(out) < n:
                out.append(self._redo.popleft())
            for _ in range(64):
                if len(out) >= n:
                    break
                f = next((x for x in self._feed if not x["dry"]), None) or self._open_next()
                if f is None:
                    break
                mine = sum(1 for k in self._flight if k[0] == f["id"])
                rows = s.q("SELECT idx, text FROM segments WHERE chapter_id=? AND status='pending' AND idx>? ORDER BY idx LIMIT ?",
                           (f["id"], f["cursor"], n - len(out) + mine))
                rows = [r for r in rows if (f["id"], r["idx"]) not in self._flight][: n - len(out)]
                if not rows:
                    f["dry"] = True
                    continue
                for r in rows:
                    job = Job((f["id"], r["idx"]), r["text"], f["speaker"], f["language"], f["instruct"], f["temperature"])
                    self._flight[job.key] = job
                    out.append(job)
                f["cursor"] = rows[-1]["idx"]
            self._set_current()
        return out

    def _giveback(self, jobs):
        """The engine did not run these after all (pause, stop, error): they can be taken again."""
        with self._sl:
            for job in jobs:
                if job.tries or job.retake:
                    self._redo.appendleft(job)
                    continue
                self._flight.pop(job.key, None)
                f = next((x for x in self._feed if x["id"] == job.key[0]), None)
                if f:
                    f["cursor"] = min(f["cursor"], job.key[1] - 1)
                    f["dry"] = False

    def _exhausted(self) -> bool:
        with self._sl:
            if self._redo or self._flight:   # takes still being checked / saved may come back for a retake
                return False
        return not self.store.q(self.NEXT_CHAPTER, one=True)

    def _control(self) -> str:
        """Pause, stop and delete requests, polled by the engine a few times per second."""
        now = time.time()
        if now - self._ctl[0] < 0.4:
            return self._ctl[1]
        s, mode = self.store, "run"
        if not self._replan[1] and self.engine.short and now >= self._replan[0]:
            self._replan[0] = now + 5   # a pass sized for a small job: restart at full size when much more is queued
            self._replan[1] = self._backlog() > 3 * max(8, self.engine.slots)
        if s.get_setting("queue_paused") or self._replan[1]:
            mode = "drain"
        with self._sl:
            feeds = list(self._feed)
        for f in feeds:
            row = s.q("SELECT status, title, seg_done, seg_total, pause_requested, cancel_requested FROM chapters WHERE id=?",
                      (f["id"],), one=True)
            if row is None or row["status"] != "generating":
                self._drop_feed(f["id"])
            elif row["cancel_requested"]:
                self._flush(f["id"], final=True)
                s.update("chapters", f["id"], status="cancelled", cancel_requested=0, finished_at=time.time())
                s.event("warn", "generate", f"Stopped “{row['title']}”", chapter_id=f["id"])
                self._drop_feed(f["id"])
            elif row["pause_requested"]:
                self._flush(f["id"], final=True)
                s.update("chapters", f["id"], status="paused", pause_requested=0)
                s.event("info", "generate", f"Paused “{row['title']}” at {row['seg_done']}/{row['seg_total']}", chapter_id=f["id"])
                self._drop_feed(f["id"])
        self._ctl = (now, mode)
        return mode

    def _drop_feed(self, cid):
        """Stop feeding a chapter (paused, stopped, deleted, failed). Takes already on the GPU are still saved."""
        with self._sl:
            self._feed = [f for f in self._feed if f["id"] != cid]
            for job in [j for j in self._redo if j.key[0] == cid]:
                self._redo.remove(job)
                self._flight.pop(job.key, None)
            for k in [k for k in self._hold if k[0] == cid]:
                self._hold.pop(k, None)
            self._set_current()

    def _set_current(self):
        f = self._feed[0] if self._feed else None
        self.current = f and {"chapter_id": f["id"], "title": f["title"], "started": f["t0"],
                              "batch": sorted(k[1] for k in self._flight if k[0] == f["id"])[:64]}

    def _post_loop(self):
        while True:
            job, wav, info = self._post_q.get()
            try:
                self._post(job, wav, info)
            except Exception:
                log.exception("saving a take failed")
                with self._sl:
                    self._flight.pop(job.key, None)
            finally:
                self._post_q.task_done()

    def _post(self, job, wav, info):
        """One finished take: delivery check (retake once if it sounds off), trim, save, chapter bookkeeping."""
        s, sr = self.store, self.engine.sr
        cid, idx = job.key
        with self._sl:
            acct = self._acct.get(cid)
            feeding = any(f["id"] == cid for f in self._feed)
        if acct:
            acct["gen"] += info["seconds"]
            acct["run"][2] += info["seconds"]
        seg = s.q("SELECT pause_after, text FROM segments WHERE chapter_id=? AND idx=? AND status='pending'", (cid, idx), one=True)
        if seg is None or seg["text"] != job.text or (info["error"] is None and wav is None):   # chapter deleted or its text rebuilt meanwhile
            with self._sl:
                self._flight.pop(job.key, None); self._hold.pop(job.key, None)
            return
        if info["error"]:
            title = (s.q("SELECT title FROM chapters WHERE id=?", (cid,), one=True) or {}).get("title", "")
            s.update("chapters", cid, status="failed", error=info["error"][:300], finished_at=time.time())
            s.event("error", "generate", f"“{title}” failed: {info['error']}", chapter_id=cid)
            with self._sl:
                self._flight.pop(job.key, None)
            self._drop_feed(cid)
            return

        def again():
            job.tries += 1
            with self._sl:
                self._redo.append(job)   # stays in _flight: it is still ours

        if info["unfinished"] and job.tries == 0:   # the model never stopped (rare): sample it once more
            if not feeding:   # the chapter was paused / stopped meanwhile: leave it to do, do not keep a cut-off take
                with self._sl:
                    self._flight.pop(job.key, None)
                return
            if acct:
                acct["unfinished"] += 1
            return again()
        stat = {**analyze(wav, sr), "chars": len(job.text)}
        with self._sl:
            held = self._hold.pop(job.key, None)
        if held is None:
            ref = self._reference(cid, [stat])
            if ref and not job.retake and feeding:
                sc, why = take_score(stat, ref, stat["chars"])
                if sc > 0:   # whispered / shouted / rushed: take it again, keep the better one
                    with self._sl:
                        self._hold[job.key] = (wav, sc, why)
                    job.retake = True
                    return again()
        else:
            wav1, sc1, why = held
            ref = self._reference(cid, [])
            sc2 = take_score(stat, ref, stat["chars"])[0] if ref else 0.0
            if sc2 < sc1:
                if acct:
                    acct["notes"].append(f"#{idx + 1} {', '.join(why)}")
            else:
                wav = wav1
        dur = write_segment(s.segment_path(cid, idx), wav, sr, seg["pause_after"])
        with s.lock:   # no change notice per sentence: the chapter row is refreshed (and announced) by _flush
            s.db.execute("UPDATE segments SET status='done', duration=?, version=version+1 WHERE chapter_id=? AND idx=?",
                         (dur, cid, idx))
        with self._sl:
            self._flight.pop(job.key, None)
        if acct:
            acct["audio"] += dur; acct["n"] += 1
            acct["run"][0] += 1; acct["run"][1] += dur
        self._flush(cid)
        if not s.q("SELECT 1 FROM segments WHERE chapter_id=? AND status='pending' LIMIT 1", (cid,), one=True):
            self._finish_chapter(cid)

    def _flush(self, cid, final: bool = False):
        """Chapter progress to the database, at most every 1.5 s (speed samples every 10 s)."""
        s, now = self.store, time.time()
        with self._sl:
            a = self._acct.get(cid)
        if a is None or (not final and now - a["t"] < 1.5):
            return
        row = s.q("SELECT gen_seconds FROM chapters WHERE id=?", (cid,), one=True)
        if row is None:
            return
        agg = s.q("SELECT COUNT(*) n, COALESCE(SUM(duration),0) a FROM segments WHERE chapter_id=? AND status='done'", (cid,), one=True)
        s.update("chapters", cid, seg_done=agg["n"], audio_seconds=agg["a"], gen_seconds=row["gen_seconds"] + a["gen"])
        a.update(t=now, gen=0.0, audio=0.0, n=0)
        n, audio, gen = a["run"]
        if n and (final or now - a["t_run"] >= 10):
            s.q("INSERT INTO runs (ts, chapter_id, batch, segments, audio_seconds, gen_seconds) VALUES (?,?,?,?,?,?)",
                (now, cid, self.engine.slots or self.engine.batch_size, n, audio, gen))
            a["run"], a["t_run"] = [0, 0.0, 0.0], now

    def _finish_chapter(self, cid):
        s = self.store
        with self._sl:
            a = self._acct.get(cid) or {}
        self._flush(cid, final=True)
        row = s.q("SELECT * FROM chapters WHERE id=?", (cid,), one=True)
        if row and row["status"] == "generating":
            s.update("chapters", cid, status="done", finished_at=time.time(), master_status="pending")
            if a.get("unfinished"):
                s.event("warn", "generate", f"Re-sampled {a['unfinished']} segment(s) that did not finish", chapter_id=cid)
            if a.get("notes"):
                s.event("info", "generate", f"Re-took {len(a['notes'])} segment(s) that sounded off: " + "; ".join(a["notes"][:4]), chapter_id=cid)
            s.event("info", "generate", f"Finished “{row['title']}”: {row['audio_seconds']/60:.1f} min audio in "
                    f"{row['gen_seconds']:.0f}s", chapter_id=cid)
        with self._sl:
            self._feed = [f for f in self._feed if f["id"] != cid]
            self._acct.pop(cid, None)
            self._set_current()
        self._qc_ref.pop(cid, None)
        self.store.bump()

    def _generate(self, ch: dict):
        s, cid = self.store, ch["id"]
        if ch["built_hash"] != text_hash(ch) or ch["seg_total"] == 0:
            if not self.build_segments(ch):
                s.update("chapters", cid, status="failed", error="Nothing speakable in the text")
                return
        s.update("chapters", cid, status="generating", error=None, pause_requested=0, cancel_requested=0,
                 started_at=time.time(), finished_at=None)
        s.event("info", "generate", f"Started generating “{ch['title']}”", chapter_id=cid)
        t_start = time.time()
        while True:
            row = s.q("SELECT * FROM chapters WHERE id=?", (cid,), one=True)
            if row is None:
                return  # deleted
            if row["cancel_requested"]:
                s.update("chapters", cid, status="cancelled", cancel_requested=0, finished_at=time.time())
                s.event("warn", "generate", f"Stopped “{row['title']}”", chapter_id=cid)
                return self._idle()
            if s.get_setting("queue_paused") and not row["pause_requested"]:
                s.update("chapters", cid, status="queued")  # global pause: stays first in line
                return self._idle()
            if row["pause_requested"]:
                s.update("chapters", cid, status="paused", pause_requested=0)
                s.event("info", "generate", f"Paused “{row['title']}” at {row['seg_done']}/{row['seg_total']}", chapter_id=cid)
                return self._idle()
            pending = s.q("SELECT * FROM segments WHERE chapter_id=? AND status='pending' ORDER BY idx LIMIT ?",
                          (cid, self.engine.batch_size))
            if not pending:
                break
            self.current = {"chapter_id": cid, "title": row["title"], "started": t_start,
                            "batch": [p["idx"] for p in pending]}
            self.store.bump()
            t0 = time.time()
            base_seed = row["seed"] if row["seed"] is not None else zlib.crc32(row["book_id"].encode()) % 1_000_000
            seed = int(base_seed) + pending[0]["idx"]
            try:
                wavs, unfinished = self.engine.generate_texts(
                    [p["text"] for p in pending], row["speaker"], row["language"], row["instruct"],
                    row["temperature"], seed)
                if unfinished:  # model never stopped on these (rare): resample once
                    s.event("warn", "generate", f"Re-sampling {len(unfinished)} segment(s) that did not finish", chapter_id=cid)
                    redo, still = self.engine.generate_texts([pending[i]["text"] for i in unfinished], row["speaker"],
                                                             row["language"], row["instruct"], row["temperature"])
                    for j, i in enumerate(unfinished):
                        wavs[i] = redo[j]
            except Exception as e:
                s.update("chapters", cid, status="failed", error=f"{type(e).__name__}: {e}", finished_at=time.time())
                s.event("error", "generate", f"“{row['title']}” failed: {e}", chapter_id=cid)
                log.error(traceback.format_exc())
                return self._idle()
            # delivery check: whispered / shouted / rushed takes are generated again, the better take is kept
            try:
                wavs, retaken = self._retake(row, pending, wavs, seed)
                if retaken:
                    s.event("info", "generate", f"Re-took {len(retaken)} segment(s) that sounded off: " + "; ".join(retaken[:4]), chapter_id=cid)
            except Exception as e:  # never lose a batch over the check
                log.warning("retake check failed: %s", e)
            dt = time.time() - t0
            audio = 0.0
            for p, w in zip(pending, wavs):
                dur = write_segment(s.segment_path(cid, p["idx"]), w, self.engine.sr, p["pause_after"])
                audio += dur
                s.q("UPDATE segments SET status='done', duration=?, version=version+1 WHERE chapter_id=? AND idx=?",
                    (dur, cid, p["idx"]))
            agg = s.q("SELECT COUNT(*) n, COALESCE(SUM(duration),0) a FROM segments WHERE chapter_id=? AND status='done'", (cid,), one=True)
            s.update("chapters", cid, seg_done=agg["n"], audio_seconds=agg["a"], gen_seconds=row["gen_seconds"] + dt)
            s.q("INSERT INTO runs (ts, chapter_id, batch, segments, audio_seconds, gen_seconds) VALUES (?,?,?,?,?,?)",
                (time.time(), cid, self.engine.batch_size, len(pending), audio, dt))
        s.update("chapters", cid, status="done", finished_at=time.time(), master_status="pending")
        row = s.q("SELECT * FROM chapters WHERE id=?", (cid,), one=True)
        s.event("info", "generate", f"Finished “{row['title']}”: {row['audio_seconds']/60:.1f} min audio in "
                f"{row['gen_seconds']:.0f}s", chapter_id=cid)
        self._idle()

    def _reference(self, cid, stats):
        """What this chapter normally sounds like: medians over the takes so far (this batch included)."""
        ref = self._qc_ref.setdefault(cid, [])
        ref.extend(stats)
        del ref[:-200]
        good = [x for x in ref if x["speech_s"] > 0.5]
        if len(good) < 3:
            return None
        return {"rms_db": float(np.median([x["rms_db"] for x in good])),
                "voiced": float(np.median([x["voiced"] for x in good])),
                "rate": float(np.median([x["chars"] / x["speech_s"] for x in good]))}

    def _retake(self, row, pending, wavs, seed):
        sr = self.engine.sr
        stats = [{**analyze(w, sr), "chars": len(p["text"])} for p, w in zip(pending, wavs)]
        ref = self._reference(row["id"], stats)
        if not ref:
            return wavs, []
        bad = []
        for i, (p, st) in enumerate(zip(pending, stats)):
            sc, why = take_score(st, ref, len(p["text"]))
            if sc > 0:
                bad.append((i, sc, why))
        if not bad:
            return wavs, []
        redo, _ = self.engine.generate_texts([pending[i]["text"] for i, _, _ in bad], row["speaker"], row["language"],
                                            row["instruct"], row["temperature"], (seed or 7) + 7919)
        notes = []
        for (i, sc, why), w2 in zip(bad, redo):
            st2 = {**analyze(w2, sr), "chars": len(pending[i]["text"])}
            sc2, _ = take_score(st2, ref, st2["chars"])
            if sc2 < sc:
                wavs[i] = w2
                notes.append(f"#{pending[i]['idx'] + 1} {', '.join(why)}")
        return wavs, notes

    def _idle(self):
        self.current = None
        torch.cuda.empty_cache()
        self.store.bump()

    # =============================================================== media
    def _media_loop(self):
        """Mastering. Rendering has its own thread (_render_loop): with fast generation a chapter is finished every
        few seconds, and videos queued behind an endless line of masters never started."""
        while True:
            try:
                ch = self.store.q("SELECT * FROM chapters WHERE master_status='pending' AND status='done' "
                                  "ORDER BY finished_at LIMIT 1", one=True)
                if ch:
                    self._master(ch); continue
                time.sleep(1.5)
            except Exception:
                log.exception("media loop error")
                time.sleep(2)

    def _render_loop(self):
        while True:
            try:
                ch = self.store.q("SELECT * FROM chapters WHERE video_status='queued' AND master_status='done' "
                                  "ORDER BY updated_at LIMIT 1", one=True)
                if ch:
                    self._render(ch); continue
                time.sleep(1.5)
            except Exception:
                log.exception("render loop error")
                time.sleep(2)

    def _master(self, ch):
        s, cid = self.store, ch["id"]
        s.update("chapters", cid, master_status="running", master_progress=0)
        try:
            segs = s.q("SELECT idx FROM segments WHERE chapter_id=? ORDER BY idx", (cid,))
            t = time.time()
            dur = master([s.segment_path(cid, r["idx"]) for r in segs], s.chapter_dir(cid),
                         float(s.get_setting("loudness_target")), float(ch["speed"]),
                         float(s.get_setting("voice_tone") if s.get_setting("voice_tone") is not None else 1.0),
                         progress=lambda f: s.update("chapters", cid, master_progress=round(f, 3)))
            s.update("chapters", cid, master_status="done", master_seconds=dur, master_error=None, master_progress=1)
            s.event("info", "master", f"Mastered “{ch['title']}” ({dur/60:.0f} min) in {time.time()-t:.0f}s", chapter_id=cid)
        except Exception as e:
            s.update("chapters", cid, master_status="failed", master_error=str(e))
            s.event("error", "master", f"Mastering “{ch['title']}” failed: {e}", chapter_id=cid)

    def image_for(self, ch) -> "Path":
        s = self.store
        if ch["image"] and s.image_path(ch["image"]).exists():
            return s.image_path(ch["image"])
        book = s.q("SELECT * FROM books WHERE id=?", (ch["book_id"],), one=True)
        if book and book["cover"] and s.image_path(book["cover"]).exists():
            return s.image_path(book["cover"])
        card = s.chapter_dir(ch["id"]) / "titlecard.png"
        make_title_card(card, ch["title"], book["title"] if book else "")
        return card

    def thumbnail_for(self, ch) -> "Path":
        """YouTube thumbnail: artwork + AI headline + chapter badge + series name."""
        import re as _re
        book = self.store.q("SELECT * FROM books WHERE id=?", (ch["book_id"],), one=True) or {}
        extra = json.loads(ch["yt_extra"]) if ch.get("yt_extra") else {}
        nums = _re.findall(r"\d+", ch["title"])
        badge = (f"CH. {nums[0]}–{nums[-1]}" if len(nums) > 1 and nums[0] != nums[-1] else f"CH. {nums[0]}") if nums else ""
        head = extra.get("thumbnail_text") or _re.sub(r"(?i)^chapters?\s*[\d\s–\-to]+[:.\-]*\s*", "", ch["title"]) or ch["title"]
        out = self.store.chapter_dir(ch["id"]) / "thumbnail.jpg"
        return make_thumbnail(self.image_for(ch), out, " ".join(head.split()[:5]), badge,
                              f"{book.get('title', '')} · Audiobook" if book.get("title") else "")

    def _render(self, ch):
        s, cid = self.store, ch["id"]
        s.update("chapters", cid, video_status="rendering", video_progress=0, video_error=None)
        book = s.q("SELECT * FROM books WHERE id=?", (ch["book_id"],), one=True)
        last = [0.0]

        def prog(p):
            if p - last[0] >= 0.02:
                last[0] = p
                s.update("chapters", cid, video_progress=round(p, 3))
        try:
            t = time.time()
            audio = next((p for p in (s.master_path(cid, e) for e in ("mp3", "m4a", "flac", "wav")) if p.exists()), None)
            if audio is None:
                raise RuntimeError("mastered audio is missing; re-master the chapter")
            render_video(self.image_for(ch), audio, s.video_path(cid), ch["video_style"],
                         ch["title"], book["title"] if book else "", ch["master_seconds"] or ch["audio_seconds"],
                         s.get_setting("video_encoder"), bool(ch["video_title_overlay"]), prog)
            s.update("chapters", cid, video_status="done", video_progress=1)
            s.event("info", "video", f"Rendered video for “{ch['title']}” in {time.time()-t:.0f}s", chapter_id=cid)
        except Exception as e:
            s.update("chapters", cid, video_status="failed", video_error=str(e))
            s.event("error", "video", f"Video render for “{ch['title']}” failed: {e}", chapter_id=cid)

    # ============================================================== upload
    def _poll_youtube(self):
        """After upload YouTube still processes and checks the video: follow it until it is final."""
        if not self.yt.connected():
            return
        rows = self.store.q("""SELECT id, title, yt_video_id, yt_live FROM chapters WHERE yt_video_id IS NOT NULL
                               AND (yt_live IS NULL OR json_extract(yt_live, '$.final') = 0)
                               AND yt_uploaded_at > ? LIMIT 20""", (time.time() - 7 * 86400,))
        for r in rows:
            try:
                v = self.yt.video_status(r["yt_video_id"])
            except Exception as e:
                log.warning("youtube poll: %s", e)
                return
            if v is None:
                live = {"state": "deleted", "final": 1, "note": "Video no longer exists on YouTube"}
            else:
                st, pd = v.get("status", {}), v.get("processingDetails", {})
                prog = pd.get("processingProgress") or {}
                pct = (int(prog["partsProcessed"]) / max(1, int(prog["partsTotal"]))) if prog.get("partsTotal") else None
                proc = pd.get("processingStatus")
                up = st.get("uploadStatus")
                if up in ("rejected", "failed") or proc == "failed":
                    state, note = "problem", st.get("rejectionReason") or st.get("failureReason") or pd.get("processingFailureReason") or "failed"
                elif proc == "processing" or up == "uploaded":
                    state, note = "processing", "YouTube is processing (HD versions and checks can take a while for long videos)"
                else:
                    state, note = "live", ""
                live = {"state": state, "pct": pct, "privacy": st.get("privacyStatus"), "publish_at": st.get("publishAt"),
                        "upload": up, "processing": proc, "note": note,
                        "claims": (v.get("contentDetails", {}).get("licensedContent")),
                        "final": int(state in ("live", "problem")), "checked": time.time()}
            old = json.loads(r["yt_live"]) if r["yt_live"] else {}
            if old.get("state") != live["state"]:
                lvl = "error" if live["state"] == "problem" else "info"
                self.store.event(lvl, "youtube", f"“{r['title']}” on YouTube: {live['state']}" + (f" ({live['note']})" if live.get("note") and live["state"] != "processing" else ""), chapter_id=r["id"])
            self.store.update("chapters", r["id"], yt_live=json.dumps(live))

    def _upload_loop(self):
        last_poll = 0.0
        while True:
            if time.time() - last_poll > 60:
                last_poll = time.time()
                try:
                    self._poll_youtube()
                except Exception:
                    log.exception("youtube poll error")
            try:
                ch = self.store.q("SELECT * FROM chapters WHERE yt_status='queued' AND video_status='done' "
                                  "ORDER BY updated_at LIMIT 1", one=True)
                if ch:
                    self._upload(ch)
                else:
                    time.sleep(2)
            except Exception:
                log.exception("upload loop error")
                time.sleep(5)

    def _upload(self, ch):
        s, cid = self.store, ch["id"]
        s.update("chapters", cid, yt_status="uploading", yt_progress=0, yt_error=None)
        book = s.q("SELECT * FROM books WHERE id=?", (ch["book_id"],), one=True)
        last = [0.0]

        def prog(p):
            if p - last[0] >= 0.01:
                last[0] = p
                s.update("chapters", cid, yt_progress=round(p, 3))
        if ch["yt_playlist"] and book and not book["yt_playlist_id"]:
            try:  # create the playlist first so its link goes into the description
                self.ensure_playlist(book)
                book = s.q("SELECT * FROM books WHERE id=?", (ch["book_id"],), one=True)
            except Exception as e:
                s.event("warn", "youtube", f"Could not create the playlist: {e}", chapter_id=cid)
        if not ch["yt_title"] and s.get_setting("yt_auto_meta") and self.writer.available:
            try:  # nothing written by hand: let the AI write title, description and tags first
                m = self.suggest_meta(ch)
                s.update("chapters", cid, yt_title=m["title"], yt_description=m["description"], yt_tags=m["tags"],
                         yt_extra=json.dumps({k: m[k] for k in ("title_options", "pinned_comment", "thumbnail_text")}))
                ch = s.q("SELECT * FROM chapters WHERE id=?", (cid,), one=True)
                s.event("info", "youtube", f"AI wrote the YouTube title, description and tags for “{ch['title']}”", chapter_id=cid)
            except Exception as e:
                s.event("warn", "youtube", f"AI metadata skipped: {e}", chapter_id=cid)
        try:  # last check: the exact file going to YouTube has the right length and no dropouts
            check_media(s.video_path(cid), ch["master_seconds"] or ch["audio_seconds"])
        except Exception as e:
            s.update("chapters", cid, yt_status="failed", yt_error=f"video check failed, not uploaded: {e}",
                     video_status="failed", video_error=str(e))
            s.event("error", "youtube", f"Not uploaded: the video of “{ch['title']}” is broken ({e}). Render it again.", chapter_id=cid)
            return
        try:
            meta = build_metadata(ch["yt_title"] or ch["title"], ch["yt_description"] or ch["description"],
                                  ch["yt_tags"], ch["yt_category"], ch["yt_privacy"], ch["yt_publish_at"],
                                  ch["yt_made_for_kids"], ch["yt_synthetic"], ch["language"])
            vid = self.yt.upload(s.video_path(cid), meta, prog)
            s.update("chapters", cid, yt_status="done", yt_video_id=vid, yt_progress=1, yt_uploaded_at=time.time(), yt_live=None)  # follow the new video from scratch
            s.event("info", "youtube", f"Uploaded “{ch['title']}” → https://youtu.be/{vid}", chapter_id=cid)
            try:
                self.yt.set_thumbnail(vid, self.thumbnail_for(ch))
            except YouTubeError as e:
                s.event("warn", "youtube", f"Thumbnail not set (needs a verified channel): {e}", chapter_id=cid)
            if ch["yt_playlist"] and book:
                try:
                    pl = book["yt_playlist_id"]
                    if not pl:
                        pl = self.ensure_playlist(book)
                    self.yt.add_to_playlist(pl, vid)
                except YouTubeError as e:
                    s.event("warn", "youtube", f"Could not add to playlist: {e}", chapter_id=cid)
        except Exception as e:
            s.update("chapters", cid, yt_status="failed", yt_error=str(e))
            s.event("error", "youtube", f"Upload of “{ch['title']}” failed: {e}", chapter_id=cid)
