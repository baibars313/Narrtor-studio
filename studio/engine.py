"""
Long-form synthesis engine: chapter text -> chunks -> batched fast generation -> one WAV.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Callable, Optional

import numpy as np
import torch

from .textsplit import split_text, estimate_seconds

log = logging.getLogger("studio.engine")

FRAME_RATE = 12.5  # codec frames per second of audio


def sampling(temperature: float) -> dict:
    """
    Narration-steady sampling. The talker (rhythm, pitch, emotion) gets a trimmed distribution so it
    stays close to the stock distribution; the sub-talker (fine acoustic codebooks: breath,
    hiss, "closed mouth" muffling) runs much colder, which gives a clearer, more stable timbre.
    """
    # Measured on this novel (Whisper WER, voiced share, pitch jumps): the talker keeps the stock top-k/top-p
    # (a trimmed top-p can drop the end-of-speech token -> runaway takes); the sub-talker runs cold.
    t = float(temperature)
    return {"temperature": t, "top_k": 50, "top_p": 1.0, "repetition_penalty": 1.05,
            "subtalker_temperature": 0.3, "subtalker_top_k": 10, "subtalker_top_p": 0.7}


class Cancelled(Exception):
    pass


@dataclass
class Job:
    """One sentence for the stream engine. `key` is the caller's id for it (e.g. (chapter id, segment index))."""
    key: object
    text: str
    speaker: str
    language: str = "English"
    instruct: str = ""
    temperature: float = 0.6
    tries: int = 0      # takes of this sentence already made (unfinished retry, delivery retake)
    retake: bool = False


class _RamEmbedding(torch.nn.Module):
    """
    The talker's text-embedding table (~470 MB), kept in system RAM instead of VRAM. It is a pure lookup of
    ~100 token rows per sentence, so the result is bit-identical; the VRAM it frees holds ~7 more stream slots.
    The table is a plain tensor attribute (not a Parameter), so `.to()` / `.device` of the model ignore it.
    """

    def __init__(self, emb: torch.nn.Embedding, device):
        super().__init__()
        self._table = emb.weight.detach().to("cpu")
        self._dev = device
        self.num_embeddings, self.embedding_dim = emb.num_embeddings, emb.embedding_dim

    @property
    def weight(self):
        return self._table

    def forward(self, ids):
        return self._table[ids.to("cpu")].to(self._dev)


def _trim(w: np.ndarray, sr: int, top_db: float = 45.0, keep: float = 0.04) -> np.ndarray:
    """Trim leading/trailing silence, keeping a short margin."""
    if w.size == 0:
        return w
    peak = float(np.max(np.abs(w)))
    if peak <= 1e-6:
        return w[:0]
    thr = peak * (10 ** (-top_db / 20))
    hop = max(1, int(sr * 0.01))
    n = len(w) // hop
    if n == 0:
        return w
    env = np.abs(w[: n * hop]).reshape(n, hop).max(axis=1)
    idx = np.nonzero(env > thr)[0]
    if idx.size == 0:
        return w[:0]
    m = int(keep * sr)
    a = max(0, idx[0] * hop - m)
    b = min(len(w), (idx[-1] + 1) * hop + m)
    return w[a:b]


def _fade(w: np.ndarray, sr: int, ms: float = 6.0) -> np.ndarray:
    n = min(len(w) // 2, int(sr * ms / 1000))
    if n > 0:
        w = w.copy()
        ramp = np.linspace(0.0, 1.0, n, dtype=w.dtype)
        w[:n] *= ramp
        w[-n:] *= ramp[::-1]
    return w


class Engine:
    def __init__(self, model_path: str, device: str = "cuda:0", batch_size: int = 8, fast: bool = True):
        self.model_path = model_path
        self.device = device
        self.batch_size = batch_size
        self.max_batch = batch_size  # OOM halves batch_size for the current job only
        self.fast = fast
        self.status = "idle"  # idle | loading | ready | error
        self.error: Optional[str] = None
        self.tts = None
        self.sr = 24000
        self._lock = threading.Lock()
        # stream mode (continuous batching): on unless STUDIO_STREAM=0. STUDIO_SLOTS caps the slots (default: what fits)
        self.stream_mode = fast and os.environ.get("STUDIO_STREAM", "1") != "0"
        self.slot_limit = self._slot_cap = int(os.environ.get("STUDIO_SLOTS", "0") or 0) or 48
        self.slots = 0          # slots of the current / last stream pass (for the status page)
        self.short = False      # that pass was sized for a small job (fewer slots than would fit)
        self.talker = None
        self._key = None
        self._ins_cache: dict = {}

    # ------------------------------------------------------------------ setup
    def load(self):
        from qwen_tts import Qwen3TTSModel
        from . import fast_talker

        self.status = "loading"
        try:
            t = time.time()
            self.tts = Qwen3TTSModel.from_pretrained(self.model_path, device_map=self.device, dtype=torch.bfloat16)
            if self.tts.model.tts_model_type != "custom_voice":
                raise RuntimeError("Studio currently supports the CustomVoice model only")
            if self.fast:
                from . import stream_talker
                self.talker = stream_talker.install(self.tts)  # stream loop + the classic batch loop
                if self.stream_mode:
                    tm = self.tts.model.talker.model
                    if isinstance(tm.text_embedding, torch.nn.Embedding):
                        tm.text_embedding = _RamEmbedding(tm.text_embedding, self.tts.model.talker.device)
                        torch.cuda.empty_cache()
                    self._key = self._sampling_key()
            self.sr = int(self.tts.model.speech_tokenizer.get_output_sample_rate())
            self.status = "ready"
            log.info("model loaded in %.1fs (fast=%s)", time.time() - t, self.fast)
        except Exception as e:  # surfaced in /api/status
            self.status = "error"
            self.error = f"{type(e).__name__}: {e}"
            log.exception("model load failed")

    def speakers(self):
        sp = self.tts.get_supported_speakers() if self.tts else None
        return [s.replace("_", " ").title() for s in (sp or [])]

    @staticmethod
    def speaker_id(name: str) -> str:
        return name.strip().lower().replace(" ", "_")

    def languages(self):
        langs = self.tts.get_supported_languages() if self.tts else None
        return ["Auto"] + [l.title() for l in (langs or []) if l.lower() != "auto"]

    # ----------------------------------------------------------------- stream
    RESERVE = 1500 * 2**20   # kept free next to the slots: one decode (<= 820 MB), staged prompts, a solo row, slack

    @staticmethod
    def frame_cap(text: str) -> int:
        """Runaway guard for one sentence: 1.6x its expected length + 40 frames."""
        return int(estimate_seconds(text) * FRAME_RATE * 1.6 + 40)

    def _capture(self, jobs):
        """What the library would pass to talker.generate for these sentences (prompt embeddings, mask, settings)."""
        tts = self.tts
        speakers = [self.speaker_id(j.speaker) for j in jobs]
        languages = [j.language for j in jobs]
        tts._validate_languages(languages)
        tts._validate_speakers(speakers)
        input_ids = tts._tokenize_texts([tts._build_assistant_text(j.text) for j in jobs])
        ins = []
        for j in jobs:
            if j.instruct and j.instruct not in self._ins_cache:
                if len(self._ins_cache) > 64:
                    self._ins_cache.clear()
                self._ins_cache[j.instruct] = tts._tokenize_texts([tts._build_instruct_text(j.instruct)])[0]
            ins.append(self._ins_cache[j.instruct] if j.instruct else None)
        kwargs = tts._merge_generate_kwargs(max_new_tokens=2000, **sampling(jobs[0].temperature))
        from .stream_talker import Captured
        box: dict = {}
        self.talker._capture = box
        try:
            tts.model.generate(input_ids=input_ids, instruct_ids=ins, languages=languages, speakers=speakers,
                               non_streaming_mode=True, **kwargs)
        except Captured:
            pass
        finally:
            self.talker._capture = None
        if "inputs_embeds" not in box:
            raise RuntimeError("could not capture the talker inputs")
        return box

    def _sampling_key(self):
        """Sampling settings shared by every sentence (the temperature is per sentence)."""
        k = self._capture([Job(None, "Hello.", self.tts.get_supported_speakers()[0])])
        return (bool(k["do_sample"]), int(k["top_k"] or 0), float(k["top_p"] if k["top_p"] is not None else 1.0),
                float(k["repetition_penalty"] or 1.0), bool(k["subtalker_dosample"]), float(k["subtalker_temperature"]),
                int(k["subtalker_top_k"] or 0), float(k["subtalker_top_p"] if k["subtalker_top_p"] is not None else 1.0),
                tuple(sorted(k.get("suppress_tokens") or ())), int(k.get("min_new_tokens") or 0))

    def plan(self, max_chars: int = 300, grow: int = 0, expect: int = 0):
        """(slots, cache columns) for a stream pass: the cache is sized for sentences of `max_chars` at 1.35x their
        expected length (a sentence that really needs its full 1.6x cap is finished on its own, see StreamTalker.run);
        the slots are what fits in the free VRAM next to RESERVE, or fewer when only `expect` sentences are waiting
        (a frame costs the same whether a slot is busy or not, so a small job runs faster on few slots)."""
        tk = self.talker
        c = max(120, min(int(max_chars), 330))
        need = 12 + 30 + c / 3.4 + (c / 14.0 * FRAME_RATE * 1.35 + 40) + 2   # prompt (roles, style, text) + frames
        L = int(-(-max(need, grow, 384) // 32) * 32)
        st = tk._st
        free, _ = torch.cuda.mem_get_info(self.device)
        pool = torch.cuda.memory_reserved(self.device) - torch.cuda.memory_allocated(self.device)
        per_col = tk.col_bytes + 8 * tk.n_groups
        want = min(self.slot_limit, max(8, -(-int(expect) // 8) * 8)) if expect else self.slot_limit
        fit = lambda cols, mine: max(4, min(self.slot_limit, int((free + pool + mine - self.RESERVE) // (cols * per_col + 2**16))))
        if st is not None and L <= st.L <= L + 96:   # keep the captured graph when it still suits
            full = fit(st.L, st.B * st.L * per_col)
            b = min(full, want)
            if 0.8 * b <= st.B <= b:
                self.short = st.B < full
                return st.B, st.L
        full = fit(L, st.B * st.L * per_col if st is not None else 0)
        self.short = min(full, want) < full
        return min(full, want), L

    def _decode(self, codes) -> np.ndarray:
        """Codes [T,16] -> waveform, one sentence per call (fastest, and a quarter of the memory of 4 at once)."""
        tok = self.tts.model.speech_tokenizer
        try:
            w, _ = tok.decode([{"audio_codes": codes}])
        except torch.cuda.OutOfMemoryError:
            torch.cuda.empty_cache()   # once more with the allocator's cached blocks released
            w, _ = tok.decode([{"audio_codes": codes}])
        return np.asarray(w[0], dtype=np.float32)

    def stream(self, take, sink, exhausted, control=None, giveback=None, max_chars: int = 300, expect: int = 0):
        """
        Continuous generation: keeps every slot busy with the next sentence from `take` until the source is dry.

          take(n) -> list[Job]            next sentences in the order they should be spoken ([] = none right now)
          sink(job, wav, info)            one finished take: float32 waveform (None on error) and
                                          info = {"unfinished", "frames", "seconds" (GPU time for it), "error"}
          exhausted() -> bool             no more jobs will come (asked only while nothing is running)
          control() -> "run"|"drain"|"abort", giveback(jobs): see StreamTalker.run
          expect                          about how many sentences are waiting (0 = many): sizes the slots
        Returns totals of the pass.
        """
        if self.status != "ready":
            raise RuntimeError(f"engine not ready ({self.status})")
        if not self.stream_mode:
            raise RuntimeError("stream mode is off")
        with self._lock:
            self.slot_limit = self._slot_cap   # an out-of-memory cut lasts for one call only
            mark = [time.perf_counter()]

            def spent():
                now = time.perf_counter()
                dt, mark[0] = now - mark[0], now
                return dt

            def emit(job, codes, unfinished):
                wav = self._decode(codes)
                sink(job, wav, {"unfinished": bool(unfinished), "frames": int(codes.shape[0]), "seconds": spent(), "error": None})

            def prep(jobs):
                try:
                    args = self._capture(jobs)
                except torch.cuda.OutOfMemoryError:
                    raise
                except Exception as e:  # one bad sentence (unknown voice, ...) must not take the others down
                    if len(jobs) > 1:
                        good = []
                        for j in jobs:
                            g, *_ = prep([j])
                            good += g
                        if not good:
                            return [], None, [], []
                        args = self._capture(good)
                        jobs = good
                    else:
                        sink(jobs[0], None, {"unfinished": False, "frames": 0, "seconds": 0.0, "error": f"{type(e).__name__}: {e}"})
                        return [], None, [], []
                return jobs, args, [self.frame_cap(j.text) for j in jobs], [j.temperature for j in jobs]

            def solo(job):
                # a sentence too long for the stream cache: the classic loop runs it alone (rare)
                wavs, unfinished = self._gen_batch([job.text], job.speaker, job.language, job.instruct,
                                                   sampling(job.temperature), self.frame_budget([job.text]), quiet=True)
                self.talker._graphs.clear()
                sink(job, wavs[0], {"unfinished": bool(unfinished), "frames": int(len(wavs[0]) / self.sr * FRAME_RATE),
                                    "seconds": spent(), "error": None})

            tot = SimpleNamespace(rows=0, frames=0, row_frames=0, slot_frames=0, seconds=0.0, t_step=0.0, t_prefill=0.0,
                                  t_emit=0.0, unfinished=0, solo=0, B=0, L=0, mode="run")
            grow = 0
            while True:
                B, L = self.plan(max_chars, grow, expect)
                self.slots = B
                try:
                    s = self.talker.run(B, L, self._key, take, prep, emit, exhausted, control, giveback, solo)
                except torch.cuda.OutOfMemoryError:
                    self.talker.clear()
                    torch.cuda.empty_cache()
                    if B <= 4:
                        raise
                    self.slot_limit = max(4, int(B * 0.75))
                    log.warning("CUDA out of memory: stream slots %d -> %d", B, self.slot_limit)
                    continue
                for k in ("rows", "frames", "row_frames", "slot_frames", "seconds", "t_step", "t_prefill", "t_emit", "unfinished", "solo"):
                    setattr(tot, k, getattr(tot, k) + getattr(s, k))
                tot.B, tot.L, tot.mode = B, L, s.mode
                if s.rows:
                    audio = s.row_frames / FRAME_RATE
                    log.info("stream pass: %d sentences, %.1f min audio in %.1fs = %.1fx realtime | %d slots x %d cols, "
                             "%.1f ms/frame, slots busy %.0f%% | frames %.0f%%, decode %.0f%%, prompts %.0f%% of the time%s",
                             s.rows, audio / 60, s.seconds, audio / max(1e-6, s.seconds), B, L, 1000 * s.t_step / max(1, s.frames),
                             100 * s.slot_frames / max(1, s.frames * B), 100 * s.t_step / s.seconds, 100 * s.t_emit / s.seconds,
                             100 * s.t_prefill / s.seconds, f" | {s.solo} long sentence(s) run alone" if s.solo else "")
                if s.grow and s.mode != "abort" and (control is None or control() == "run"):
                    grow = s.grow
                    continue
                return tot

    # ------------------------------------------------------------- generation
    @staticmethod
    def frame_budget(texts) -> int:
        """Max frames to allow: ~2.2x the expected length (+ margin) of the longest text."""
        est = max(estimate_seconds(t) for t in texts) * FRAME_RATE
        return int(min(2000, max(150, est * 2.2 + 60)))

    def _gen_batch(self, texts, speaker, language, instruct, gen, max_new, quiet=False):
        tts = self.tts
        m = tts.model
        n = len(texts)
        speakers = [self.speaker_id(speaker)] * n
        languages = [language] * n
        tts._validate_languages(languages)
        tts._validate_speakers(speakers)
        input_ids = tts._tokenize_texts([tts._build_assistant_text(t) for t in texts])
        ins_id = tts._tokenize_texts([tts._build_instruct_text(instruct)])[0] if instruct else None
        t0 = time.time()
        kwargs = tts._merge_generate_kwargs(max_new_tokens=max_new, **gen)
        fast = getattr(tts, "_fast_talker", None)
        if fast is not None:
            # each row gets its own cap (1.6x its expected length): one sentence that never stops is cut
            # there and re-sampled, instead of holding the whole batch until the shared limit
            fast.row_limits = [int(min(max_new, estimate_seconds(t) * FRAME_RATE * 1.6 + 40)) for t in texts]
        codes, _ = m.generate(
            input_ids=input_ids,
            instruct_ids=[ins_id] * n,
            languages=languages,
            speakers=speakers,
            non_streaming_mode=True,
            **kwargs,
        )
        stats = dict(getattr(getattr(tts, "_fast_talker", None), "last_stats", {}) or {})
        t1 = time.time()
        wavs = []
        step = 4
        i = 0
        while i < len(codes):
            part = codes[i : i + step]
            try:
                w, sr = m.speech_tokenizer.decode([{"audio_codes": c} for c in part])
            except torch.cuda.OutOfMemoryError:
                torch.cuda.empty_cache()
                if step == 1:
                    raise
                step = max(1, step // 2)
                continue
            wavs.extend(np.asarray(x, dtype=np.float32) for x in w)
            i += len(part)
        if not quiet:
            log.info("batch of %d: %d frames, generate %.1fs (graph capture %.1fs), decode %.1fs",
                     n, stats.get("frames", -1), t1 - t0, stats.get("capture_s", 0.0), time.time() - t1)
        return wavs, stats.get("unfinished_rows", [])

    def synthesize(
        self,
        text: str,
        speaker: str,
        language: str = "Auto",
        instruct: str = "",
        temperature: float = 0.9,
        seed: Optional[int] = None,
        chunk_chars: int = 280,
        progress: Optional[Callable[[int, int, float], None]] = None,
        cancelled: Optional[Callable[[], bool]] = None,
    ):
        if self.status != "ready":
            raise RuntimeError(f"engine not ready ({self.status})")
        chunks = split_text(text, target_chars=chunk_chars, max_chars=int(chunk_chars * 1.5))
        if not chunks:
            raise ValueError("No speakable text found")
        if seed is not None:
            torch.manual_seed(int(seed))
        gen = sampling(temperature)

        with self._lock:
            t0 = time.time()
            n = len(chunks)
            order = sorted(range(n), key=lambda i: len(chunks[i].text))  # similar lengths per batch
            pending = [order[i : i + self.batch_size] for i in range(0, n, self.batch_size)]
            results: list = [None] * n
            # one frame budget for the whole job -> one KV-cache size -> one CUDA graph capture
            max_new = self.frame_budget([c.text for c in chunks])
            retried: set = set()
            done = 0
            audio_s = 0.0
            self._restore_batch()
            pending = [order[i : i + self.batch_size] for i in range(0, n, self.batch_size)]
            while pending:
                if cancelled and cancelled():
                    raise Cancelled()
                idx = pending.pop(0)
                B = self.batch_size
                texts = [chunks[i].text for i in idx]
                texts += [texts[-1]] * (B - len(texts))  # keep a fixed batch shape -> graph reuse
                try:
                    wavs, unfinished = self._gen_batch(texts, speaker, language, instruct, gen, max_new)
                except torch.cuda.OutOfMemoryError:
                    fast = getattr(self.tts, "_fast_talker", None)
                    if fast:
                        fast.clear()
                    torch.cuda.empty_cache()
                    if self.batch_size == 1:
                        raise
                    self.batch_size = max(1, self.batch_size // 2)
                    log.warning("CUDA OOM: batch size -> %d", self.batch_size)
                    pending[:0] = [idx[i : i + self.batch_size] for i in range(0, len(idx), self.batch_size)]
                    continue
                redo = []
                for row, ci in enumerate(idx):
                    if row in unfinished and ci not in retried:
                        retried.add(ci)  # model never stopped (rare runaway): resample once
                        redo.append(ci)
                        continue
                    results[ci] = wavs[row]
                    done += 1
                    audio_s += len(wavs[row]) / self.sr
                if redo:
                    log.warning("re-generating %d chunk(s) that did not finish", len(redo))
                    pending.append(redo)
                if progress:
                    progress(done, n, audio_s)

            # ---- merge in reading order
            parts = []
            for ch, w in zip(chunks, results):
                w = _fade(_trim(w, self.sr), self.sr)
                parts.append(w)
                parts.append(np.zeros(int(ch.pause_after * self.sr), dtype=np.float32))
            if parts:
                parts.pop()  # no pause after the last chunk
            audio = np.concatenate(parts) if parts else np.zeros(0, np.float32)
            peak = float(np.max(np.abs(audio))) if audio.size else 0.0
            if peak > 0.99:
                audio = audio * (0.99 / peak)
            return audio, self.sr, {
                "chunks": n,
                "gen_seconds": time.time() - t0,
                "audio_seconds": len(audio) / self.sr,
                "batch_size": self.batch_size,
            }


    # ------------------------------------------------------- segment API (used by the studio worker)
    def generate_texts(self, texts, speaker, language="Auto", instruct="", temperature=0.9, seed=None):
        """Generate a list of texts (any length <= batch) -> (wavs, unfinished_indices). Handles OOM by splitting."""
        if self.status != "ready":
            raise RuntimeError(f"engine not ready ({self.status})")
        if seed is not None:
            torch.manual_seed(int(seed))
        gen = sampling(temperature)
        max_new = self.frame_budget(texts)
        with self._lock:
            return self._run(list(texts), speaker, language, instruct, gen, max_new)

    def _restore_batch(self):
        # An OOM may have been transient (another process, a long outlier): each new job
        # starts again at the configured size and only drops if it really doesn't fit.
        if self.batch_size != self.max_batch:
            free, _ = torch.cuda.mem_get_info(self.device)
            if free > 2.5 * 2**30:
                log.info("batch size back to %d", self.max_batch)
                self.batch_size = self.max_batch

    def _run(self, texts, speaker, language, instruct, gen, max_new):
        self._restore_batch()
        out_w, out_u = [], []
        i = 0
        while i < len(texts):
            B = self.batch_size
            part = texts[i : i + B]
            padded = part + [part[-1]] * (B - len(part))
            try:
                wavs, unfinished = self._gen_batch(padded, speaker, language, instruct, gen, max_new)
            except torch.cuda.OutOfMemoryError:
                fast = getattr(self.tts, "_fast_talker", None)
                if fast:
                    fast.clear()
                torch.cuda.empty_cache()
                if self.batch_size == 1:
                    raise
                self.batch_size = max(1, self.batch_size // 2)
                log.warning("CUDA OOM: batch size -> %d", self.batch_size)
                continue
            out_w += wavs[: len(part)]
            out_u += [i + r for r in unfinished if r < len(part)]
            i += len(part)
        return out_w, out_u
