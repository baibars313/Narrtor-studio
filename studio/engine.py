"""
Long-form synthesis engine: chapter text -> chunks -> batched fast generation -> one WAV.
"""

from __future__ import annotations

import logging
import threading
import time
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
                fast_talker.install(self.tts)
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

    # ------------------------------------------------------------- generation
    @staticmethod
    def frame_budget(texts) -> int:
        """Max frames to allow: ~2.2x the expected length (+ margin) of the longest text."""
        est = max(estimate_seconds(t) for t in texts) * FRAME_RATE
        return int(min(2000, max(150, est * 2.2 + 60)))

    def _gen_batch(self, texts, speaker, language, instruct, gen, max_new):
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
