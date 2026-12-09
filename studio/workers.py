"""
Background workers. Each runs in its own thread so the GPU never waits on ffmpeg or the network:

  GPU worker    : queued chapters -> segments (reading order, batched) -> live-playable segment files
  media worker  : mastering (loudness, tempo, mp3) and video rendering (ffmpeg, CPU)
  upload worker : YouTube uploads (network)
  cleanup pool  : DeepSeek text cleanup, runs ahead of the GPU so it never waits on the network
"""

from __future__ import annotations

import hashlib
import zlib
import json
import logging
import threading
import time
import traceback

import numpy as np
import torch

from .cleanup import Cleaner, CleanupError
from .ytmeta import Writer, research
from .media import analyze, check_media, make_thumbnail, take_score, make_title_card, master, render_video, write_segment
from .textsplit import split_text
from .youtube import YouTubeError, build_metadata

log = logging.getLogger("studio.workers")


def text_hash(ch: dict) -> str:
    key = "|".join(str(ch[k]) for k in ("text", "speaker", "language", "instruct", "temperature", "chunk_chars"))
    return hashlib.sha1(key.encode()).hexdigest()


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

    def start(self):
        loops = [(self._gpu_loop, "gpu"), (self._media_loop, "media"), (self._upload_loop, "upload")]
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
        starts, chars, t, c = [], [], 0.0, 0
        for sg in segs:
            starts.append(t); chars.append(c)
            t += sg["duration"] or 0; c += len(sg["text"]) + 1
        for m in marks:
            i = next((k for k, sg in enumerate(segs) if sg["text"].lstrip().startswith(m["title"][:40])), None)
            if i is None:
                i = max([k for k, cc in enumerate(chars) if cc <= m.get("char", 0)] or [0])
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
                ch = self.store.q("SELECT * FROM chapters WHERE status='queued' AND clean_status NOT IN ('pending','running') ORDER BY queue_order, created_at LIMIT 1", one=True)
                if not ch:
                    self.wake.wait(2); self.wake.clear(); continue
                self._generate(ch)
            except Exception:
                log.exception("gpu loop error")
                time.sleep(2)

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
        while True:
            try:
                ch = self.store.q("SELECT * FROM chapters WHERE master_status='pending' AND status='done' "
                                  "ORDER BY finished_at LIMIT 1", one=True)
                if ch:
                    self._master(ch); continue
                ch = self.store.q("SELECT * FROM chapters WHERE video_status='queued' AND master_status='done' "
                                  "ORDER BY updated_at LIMIT 1", one=True)
                if ch:
                    self._render(ch); continue
                time.sleep(1.5)
            except Exception:
                log.exception("media loop error")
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
            s.update("chapters", cid, yt_status="done", yt_video_id=vid, yt_progress=1, yt_uploaded_at=time.time())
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
