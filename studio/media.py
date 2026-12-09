"""Audio mastering and video rendering with ffmpeg."""

from __future__ import annotations

import json
import re
import subprocess
import textwrap
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import soundfile as sf

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
]


def font_path() -> Optional[str]:
    for f in FONT_CANDIDATES:
        if Path(f).exists():
            return f
    return None


def _die_with_parent():
    """Child processes (ffmpeg) are killed when the server dies, so none keeps writing after a restart."""
    try:
        import ctypes, signal
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG
    except Exception:
        pass


def _uid() -> str:
    import os, uuid
    return f"{os.getpid()}-{uuid.uuid4().hex[:6]}"


def run(cmd, progress_total: float = 0, on_progress: Optional[Callable[[float], None]] = None):
    """Run ffmpeg, optionally reporting progress (0..1) from -progress output."""
    if on_progress and progress_total > 0:
        cmd = cmd[:1] + ["-progress", "pipe:1", "-nostats"] + cmd[1:]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, preexec_fn=_die_with_parent)
        for line in p.stdout:
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    t = int(line.split("=")[1]) / 1e6
                    on_progress(min(1.0, t / progress_total))
                except ValueError:
                    pass
        err = p.stderr.read()
        p.wait()
        if p.returncode != 0:
            raise RuntimeError(f"ffmpeg failed: {err.strip()[-600:]}")
        return
    r = subprocess.run(cmd, capture_output=True, text=True, preexec_fn=_die_with_parent)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {r.stderr.strip()[-600:]}")
    return r


# ------------------------------------------------------------------ segments
def trim(w: np.ndarray, sr: int, top_db: float = 45.0, keep: float = 0.04) -> np.ndarray:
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
    return w[max(0, idx[0] * hop - m): min(len(w), (idx[-1] + 1) * hop + m)]


def fade(w: np.ndarray, sr: int, ms: float = 6.0) -> np.ndarray:
    n = min(len(w) // 2, int(sr * ms / 1000))
    if n > 0:
        w = w.copy()
        ramp = np.linspace(0.0, 1.0, n, dtype=w.dtype)
        w[:n] *= ramp
        w[-n:] *= ramp[::-1]
    return w


def level(w: np.ndarray, sr: int, target_db: float = -20.0, max_gain_db: float = 9.0) -> np.ndarray:
    """Even out loudness between segments: scale so the *speech* parts (not pauses)
    sit at the same RMS level. Quiet/whispery segments are lifted, loud ones tamed."""
    if w.size < sr // 10:
        return w
    hop = int(sr * 0.05)
    n = len(w) // hop
    frames = w[: n * hop].reshape(n, hop)
    rms = np.sqrt((frames ** 2).mean(axis=1) + 1e-12)
    active = rms[rms > rms.max() * 0.1]           # ignore silence between words
    if active.size == 0:
        return w
    cur_db = 20 * np.log10(np.sqrt((active ** 2).mean()))
    gain_db = np.clip(target_db - cur_db, -max_gain_db, max_gain_db)
    return w * (10 ** (gain_db / 20))


def analyze(w: np.ndarray, sr: int) -> dict:
    """
    Delivery check for one take: loudness of speech, how much of it is voiced (whispering is unvoiced),
    and speaking time. Used to catch whispered, shouted, rushed or dragging takes.
    """
    w = np.asarray(w, np.float32)
    n = int(0.04 * sr)
    if w.size < n * 3:
        return {"rms_db": -90.0, "voiced": 0.0, "speech_s": 0.0}
    frames = w[: len(w) // n * n].reshape(-1, n)
    rms = np.sqrt((frames ** 2).mean(1) + 1e-12)
    active = rms > max(rms.max() * 0.1, 1e-4)
    if not active.any():
        return {"rms_db": -90.0, "voiced": 0.0, "speech_s": 0.0}
    act = frames[active]
    # voicing: normalised autocorrelation peak at 80-400 Hz pitch lags
    x = act - act.mean(1, keepdims=True)
    spec = np.fft.rfft(x, 2 * n, axis=1)
    ac = np.fft.irfft(np.abs(spec) ** 2, axis=1)[:, :n]
    lo, hi = int(sr / 400), int(sr / 80)
    peak = ac[:, lo:hi].max(1) / (ac[:, 0] + 1e-12)
    return {"rms_db": float(20 * np.log10(np.sqrt((act ** 2).mean()) + 1e-12)),
            "voiced": float((peak > 0.45).mean()), "speech_s": float(active.sum() * n / sr)}


def take_score(st: dict, ref: dict, chars: int) -> tuple[float, list[str]]:
    """0 = sounds like the rest of the chapter. Returns (score, reasons)."""
    why, score = [], 0.0
    d = st["rms_db"] - ref["rms_db"]
    if d < -6:
        why.append(f"quiet {d:.0f} dB"); score += -d - 6
    if d > 6:
        why.append(f"loud +{d:.0f} dB"); score += d - 6
    if st["voiced"] < min(0.45, ref["voiced"] * 0.65):
        why.append(f"whispery ({st['voiced']:.0%} voiced)"); score += 10 * (ref["voiced"] - st["voiced"])
    if chars >= 40 and st["speech_s"] > 0:
        rate = chars / st["speech_s"]
        r = rate / ref["rate"]
        if r < 0.65 or r > 1.5:
            why.append(f"pace {r:.1f}x"); score += abs(np.log(r)) * 8
    return score, why


def write_segment(path: Path, wav: np.ndarray, sr: int, pause_after: float) -> float:
    """Trim + fade the chunk, bake in its trailing pause, write 16-bit WAV. Returns duration."""
    w = fade(trim(trim_tail(np.asarray(wav, np.float32), sr), sr), sr)  # trim_tail: drop the hiss after the last word
    w = level(w, sr)
    w = np.concatenate([w, np.zeros(int(pause_after * sr), np.float32)])
    peak = float(np.max(np.abs(w))) if w.size else 0
    if peak > 0.99:
        w *= 0.99 / peak
    tmp = path.with_suffix(".tmp.wav")
    sf.write(tmp, w, sr, subtype="PCM_16")
    tmp.replace(path)
    return len(w) / sr


# -------------------------------------------------------------------- master
def _k_filters(sr: int):
    """ITU-R BS.1770 K-weighting (high shelf + high pass) for any sample rate."""
    def shelf(G=3.99984385397, Q=0.7071752369554193, fc=1681.9744509555319):
        A, w0 = 10 ** (G / 40), 2 * np.pi * fc / sr
        al, c, sA = np.sin(w0) / (2 * Q), np.cos(w0), np.sqrt(10 ** (G / 40))
        b = [A * ((A + 1) + (A - 1) * c + 2 * sA * al), -2 * A * ((A - 1) + (A + 1) * c), A * ((A + 1) + (A - 1) * c - 2 * sA * al)]
        a = [(A + 1) - (A - 1) * c + 2 * sA * al, 2 * ((A - 1) - (A + 1) * c), (A + 1) - (A - 1) * c - 2 * sA * al]
        return np.array(b) / a[0], np.array(a) / a[0]
    def highpass(Q=0.5003270373253953, fc=38.13547087613982):
        w0 = 2 * np.pi * fc / sr
        al, c = np.sin(w0) / (2 * Q), np.cos(w0)
        b = [(1 + c) / 2, -(1 + c), (1 + c) / 2]
        a = [1 + al, -2 * c, 1 - al]
        return np.array(b) / a[0], np.array(a) / a[0]
    return [shelf(), highpass()]


def integrated_loudness(chunks, sr: int) -> float:
    """EBU R128 / BS.1770 integrated loudness (LUFS), streamed over chunks: no 192 kHz resampling."""
    from scipy.signal import lfilter, lfilter_zi
    flt = _k_filters(sr)
    zi = [lfilter_zi(b, a) * 0.0 for b, a in flt]
    hop = int(0.1 * sr)
    sq, carry = [], np.zeros(0, np.float64)
    for x in chunks:
        y = np.asarray(x, np.float64)
        for i, (b, a) in enumerate(flt):
            y, zi[i] = lfilter(b, a, y, zi=zi[i])
        y = np.concatenate([carry, y])
        n = len(y) // hop
        if n:
            sq.append((y[: n * hop] ** 2).reshape(n, hop).mean(1))
        carry = y[n * hop:]
    if not sq:
        return -70.0
    hops = np.concatenate(sq)
    if len(hops) < 4:
        return -70.0
    z = np.convolve(hops, np.ones(4) / 4, mode="valid")  # 400 ms blocks, 75 % overlap
    with np.errstate(divide="ignore"):
        l = -0.691 + 10 * np.log10(z)
    z = z[l > -70]
    if not len(z):
        return -70.0
    rel = -0.691 + 10 * np.log10(z.mean()) - 10
    with np.errstate(divide="ignore"):
        z = z[-0.691 + 10 * np.log10(z) > rel]
    return float(-0.691 + 10 * np.log10(z.mean())) if len(z) else -70.0


def _biquad(kind: str, f0: float, sr: int, q: float = 0.707, gain_db: float = 0.0):
    """RBJ cookbook biquad as one scipy SOS row."""
    A = 10 ** (gain_db / 40); w = 2 * np.pi * f0 / sr; c, s_ = np.cos(w), np.sin(w); al = s_ / (2 * q)
    if kind == "peak":
        b = [1 + al * A, -2 * c, 1 - al * A]; a = [1 + al / A, -2 * c, 1 - al / A]
    elif kind == "highshelf":
        r = 2 * np.sqrt(A) * al
        b = [A * ((A + 1) + (A - 1) * c + r), -2 * A * ((A - 1) + (A + 1) * c), A * ((A + 1) + (A - 1) * c - r)]
        a = [(A + 1) - (A - 1) * c + r, 2 * ((A - 1) - (A + 1) * c), (A + 1) - (A - 1) * c - r]
    else:  # lowpass
        b = [(1 - c) / 2, 1 - c, (1 - c) / 2]; a = [1 + al, -2 * c, 1 - al]
    return np.array(b + a) / a[0]


def trim_tail(y: np.ndarray, sr: int) -> np.ndarray:
    """
    The codec sometimes adds a short hiss ("sss") after the last word: quiet (< -30 dBFS) but noisy
    (very high zero-crossing rate). Cut trailing frames like that, then a 25 ms fade so nothing clicks.
    Real final consonants are louder than the tail and stay.
    """
    nz = np.flatnonzero(np.abs(y) > 1e-4)
    if not len(nz):
        return y
    end = nz[-1] + 1
    n = int(0.02 * sr)
    cut = end
    while cut - n > 0:
        f = y[cut - n:cut]
        rms = 20 * np.log10(np.sqrt(np.mean(f * f)) + 1e-9)
        zcr = np.mean(np.diff(np.signbit(f)) != 0)
        if (rms < -30 and zcr > 0.18) or rms < -55:
            cut -= n
        else:
            break
    if cut < end and end - cut < int(0.6 * sr):   # only ever trims a short tail
        y = y.copy()
        fade = min(int(0.025 * sr), cut)
        y[cut - fade:cut] *= np.linspace(1, 0, fade, dtype=y.dtype)
        y[cut:] = 0
    return y


def soften(y: np.ndarray, sr: int, amount: float = 1.0) -> np.ndarray:
    """
    Removes the codec's sharp "sss" without dulling the voice: a dynamic de-esser that only turns
    the 4.5 kHz+ band down while it is out of proportion to the voice (sibilant bursts, hiss), then
    a gentle static trim of the glassy top. amount 0 = off, 1 = normal, 1.5 = stronger.
    """
    if amount <= 0:
        return y
    from scipy.signal import butter, sosfiltfilt, sosfilt
    from scipy.ndimage import uniform_filter1d   # O(n) moving average (np.convolve was 4x slower overall)
    y = trim_tail(y, sr)
    hp = butter(4, 4500, "highpass", fs=sr, output="sos")
    hf = sosfiltfilt(hp, y)                       # zero phase: y - hf is the exact complement
    lf = y - hf
    n = int(0.005 * sr)                           # 5 ms envelope
    e_hf = np.sqrt(np.maximum(uniform_filter1d(hf * hf, n), 0)) + 1e-6
    e_lf = np.sqrt(np.maximum(uniform_filter1d(lf * lf, n), 0)) + 1e-6
    ratio_db = 20 * np.log10(e_hf / e_lf)
    thresh = -8.0 + 3.0 * (1 - amount)           # sibilance louder than this vs the voice gets reduced
    over = np.clip(ratio_db - thresh, 0, None)
    g_db = -np.minimum(over * 0.7, 12 * amount)  # up to -12 dB, ratio ~3:1 above threshold
    g = 10 ** (uniform_filter1d(g_db, 4 * n) / 20)  # smooth: no zipper noise
    out = lf + hf * g
    shelf = _biquad("highshelf", 10000, sr, q=0.7, gain_db=-2.5 * amount)
    return sosfilt(shelf[None, :], out).astype(np.float32)


def _soft_limit(y: np.ndarray, ceiling: float = 0.84, knee: float = 0.68) -> np.ndarray:
    """Transparent below the knee; peaks above it are rounded off smoothly to the -1.5 dBFS ceiling."""
    a = np.abs(y)
    m = a > knee
    if m.any():
        y = y.copy()
        y[m] = np.sign(y[m]) * (knee + (ceiling - knee) * np.tanh((a[m] - knee) / (ceiling - knee)))
    return y


def master(seg_paths: list[Path], out_dir: Path, loudness: float = -16.0, speed: float = 1.0, tone: float = 1.0,
           progress=None) -> float:
    """
    Segments -> loudness-normalised master (EBU R128, same target as before), fast:
      master.flac  lossless archive (about half the size of WAV), one streaming encode
      master.mp3   player, downloads and the video's audio track; encoded in parallel chunks
                   that are cut at segment boundaries (always silence), then joined without re-encoding
    Tempo (speed) is applied by ffmpeg with pitch preserved.
    """
    import os
    import shutil
    import threading
    from concurrent.futures import ThreadPoolExecutor
    sr = sf.info(seg_paths[0]).samplerate if seg_paths else 24000
    total_steps = max(1, len(seg_paths) * 3)   # pass 1 (tone + loudness), the FLAC encode and the MP3 encodes
    done_steps = [0]
    lock = threading.Lock()
    last = [0.0]

    def tick(k=1):
        if progress is None:
            return
        with lock:
            done_steps[0] += k
            f = min(1.0, done_steps[0] / total_steps)
            if f - last[0] >= 0.01 or f >= 1.0:
                last[0] = f
                try:
                    progress(f)
                except Exception:
                    pass

    # pass 1: tone-shape every segment ONCE (parallel), cache it as 16-bit PCM, measure loudness on the way
    u0 = _uid()
    for old in out_dir.glob(".soft.*"):   # left over from an interrupted run
        shutil.rmtree(old, ignore_errors=True)
    cache = out_dir / f".soft.{u0}"
    cache.mkdir(exist_ok=True)
    SCALE = 20000.0   # headroom: the shaped signal may peak a little above the input

    def shape(i_p):
        i, p = i_p
        w = soften(sf.read(p, dtype="float32")[0], sr, tone)
        (cache / f"{i:06d}.pcm").write_bytes((np.clip(w, -1.6, 1.6) * SCALE).astype("<i2").tobytes())
        return w

    def shaped():
        with ThreadPoolExecutor(max(2, min(8, (os.cpu_count() or 4) - 1))) as ex:
            for w in ex.map(shape, enumerate(seg_paths)):   # in order
                tick()
                yield w

    try:
        lufs = integrated_loudness(shaped(), sr)
    except BaseException:
        shutil.rmtree(cache, ignore_errors=True)
        raise
    gain = 10 ** ((loudness - lufs) / 20) if lufs > -70 else 1.0
    index = {p: i for i, p in enumerate(seg_paths)}
    tempo = ["-af", f"atempo={speed:.4f}"] if abs(speed - 1.0) > 1e-3 else []
    pcm_in = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-f", "s16le", "-ar", str(sr), "-ac", "1", "-i", "pipe:0", *tempo]
    mp3 = ["-c:a", "libmp3lame", "-b:a", "96k" if sr <= 24000 else "128k"]

    def pcm(p):
        w = np.frombuffer((cache / f"{index[p]:06d}.pcm").read_bytes(), "<i2").astype(np.float32) / SCALE
        return len(w), (np.clip(_soft_limit(w * gain), -1, 1) * 32767).astype("<i2").tobytes()

    def encode(paths, args, out, count=True):
        proc = subprocess.Popen(pcm_in + args + [str(out)], stdin=subprocess.PIPE, stderr=subprocess.PIPE, preexec_fn=_die_with_parent)
        err = []
        t = threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True); t.start()
        n = 0
        try:
            for p in paths:
                k, b = pcm(p); n += k
                proc.stdin.write(b)
                if count:
                    tick()
        finally:
            proc.stdin.close(); proc.wait(); t.join()
        if proc.returncode:
            raise RuntimeError(f"ffmpeg failed: {err[0].decode(errors='replace')[-400:]}")
        return n

    # chunks of ~20 min each (at least one), encoded side by side
    total_s = sum(sf.info(p).frames for p in seg_paths) / sr
    k = max(1, min(os.cpu_count() or 4, 12, int(total_s // 1200) + 1))
    size = -(-len(seg_paths) // k)
    groups = [seg_paths[i:i + size] for i in range(0, len(seg_paths), size)]
    u = _uid()
    parts = [out_dir / f"master.part{i:02d}.{u}.mp3" for i in range(len(groups))]
    try:
        with ThreadPoolExecutor(len(groups) + 1) as ex:
            flac_job = ex.submit(encode, seg_paths, ["-c:a", "flac", "-compression_level", "5"], out_dir / f"master.tmp.{u}.flac")
            jobs = [ex.submit(encode, g, mp3, o) for g, o in zip(groups, parts)]
            total = flac_job.result()
            [j.result() for j in jobs]
    finally:
        shutil.rmtree(cache, ignore_errors=True)
    if len(parts) == 1:
        parts[0].replace(out_dir / f"master.tmp.{u}.mp3")
    else:
        lst = out_dir / f"master.parts.{u}.txt"
        lst.write_text("".join(f"file '{p.name}'\n" for p in parts))
        run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
             "-c", "copy", str(out_dir / f"master.tmp.{u}.mp3")])
        lst.unlink(missing_ok=True)
        for p in parts:
            p.unlink(missing_ok=True)
    for ext in ("flac", "mp3"):
        (out_dir / f"master.tmp.{u}.{ext}").replace(out_dir / f"master.{ext}")
    for old in ("master.wav", "master.raw.wav", "master.tmp.wav", "master.m4a"):  # older formats, replaced
        (out_dir / old).unlink(missing_ok=True)
    return total / sr / (speed if tempo else 1.0)


def check_media(path: Path, expected: float, max_silence: float = 20.0):
    """Length must match the audio, and the sound must never drop out (pauses in narration are < 2 s)."""
    pr = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    try:
        dur = float(pr.stdout.strip())
    except ValueError:
        raise RuntimeError(f"{path.name} is unreadable (no duration)")
    if expected and abs(dur - expected) > max(3.0, expected * 0.002):
        raise RuntimeError(f"{path.name} is {dur:.0f}s long but the audio is {expected:.0f}s")
    r = run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(path), "-vn", "-af",
             f"silencedetect=noise=-55dB:d={max_silence}", "-f", "null", "-"])
    m = re.search(r"silence_start: ([\d.]+)", r.stderr)
    if m:
        raise RuntimeError(f"{path.name} goes silent at {float(m.group(1)) / 60:.1f} min")
    return dur


# ---------------------------------------------------------------- thumbnail
THUMB_FONTS = ["/usr/share/fonts/truetype/noto/NotoSansDisplay-CondensedBlack.ttf", "/usr/share/fonts/truetype/noto/NotoSans-CondensedBlack.ttf",
               "/usr/share/fonts/truetype/noto/NotoSans-Black.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]


def make_thumbnail(image: Path, out: Path, headline: str, badge: str = "", footer: str = ""):
    """
    1280x720 YouTube thumbnail: the artwork, a dark gradient on the left, a 2-4 word headline in heavy
    yellow/white type with a black outline (readable at phone size), a chapter badge and the series name.
    """
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    W, H = 1280, 720
    font = next((f for f in THUMB_FONTS if Path(f).exists()), None)
    F = (lambda size: ImageFont.truetype(font, size)) if font else (lambda size: ImageFont.load_default())
    src = Image.open(image).convert("RGB")
    sc = max(W / src.width, H / src.height)
    bg = src.resize((int(src.width * sc) + 1, int(src.height * sc) + 1), Image.LANCZOS)
    bg = bg.crop(((bg.width - W) // 2, (bg.height - H) // 2, (bg.width - W) // 2 + W, (bg.height - H) // 2 + H))
    # contrast + saturation pop
    from PIL import ImageEnhance
    bg = ImageEnhance.Contrast(ImageEnhance.Color(bg).enhance(1.25)).enhance(1.1)
    shade = Image.new("L", (W, H))
    sd = ImageDraw.Draw(shade)
    for x in range(W):
        sd.line([(x, 0), (x, H)], fill=int(215 * max(0, 1 - x / (W * 0.72)) ** 1.4))
    bg.paste(Image.new("RGB", (W, H), (0, 0, 0)), (0, 0), shade)
    d = ImageDraw.Draw(bg)

    words = (headline or "").upper().split()
    lines, cur = [], ""
    for w in words:  # 1-3 lines, max ~11 characters per line
        if cur and len(cur) + 1 + len(w) > 11:
            lines.append(cur); cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    lines = lines[:3]
    size = 150 if len(lines) <= 2 else 120
    while size > 60 and any(d.textlength(l, font=F(size)) > W * 0.62 for l in lines):
        size -= 6
    y = (H - len(lines) * size * 1.02) / 2 + (20 if badge else 0)
    for i, l in enumerate(lines):
        color = (255, 214, 0) if i == len(lines) - 1 and len(lines) > 1 else (255, 255, 255)
        d.text((60, y), l, font=F(size), fill=color, stroke_width=max(6, size // 14), stroke_fill=(0, 0, 0))
        y += size * 1.02
    if badge:
        f = F(54)
        tw = d.textlength(badge, font=f)
        d.rounded_rectangle([50, 46, 50 + tw + 44, 46 + 78], radius=14, fill=(220, 20, 40))
        d.text((72, 50), badge, font=f, fill=(255, 255, 255))
    if footer:
        f = F(40)
        d.text((60, H - 80), footer.upper(), font=f, fill=(255, 255, 255), stroke_width=4, stroke_fill=(0, 0, 0))
    out.parent.mkdir(parents=True, exist_ok=True)
    bg.save(out, "JPEG", quality=92, optimize=True)  # YouTube limit is 2 MB
    return out


# ---------------------------------------------------------------- title card
def make_title_card(out: Path, title: str, subtitle: str = ""):
    """Default artwork when no image was uploaded."""
    from PIL import Image, ImageDraw, ImageFont

    W, H = 1920, 1080
    img = Image.new("RGB", (W, H))
    top, bot = np.array([24, 24, 37]), np.array([58, 38, 84])
    grad = (top[None, :] + (bot - top)[None, :] * np.linspace(0, 1, H)[:, None]).astype(np.uint8)
    img = Image.fromarray(np.repeat(grad[:, None, :], W, axis=1))
    d = ImageDraw.Draw(img)
    fp = font_path()
    big = ImageFont.truetype(fp, 96) if fp else ImageFont.load_default()
    small = ImageFont.truetype(fp, 48) if fp else ImageFont.load_default()
    lines = textwrap.wrap(title, 28)[:3]
    y = H // 2 - len(lines) * 60 - (40 if subtitle else 0)
    for ln in lines:
        w = d.textlength(ln, font=big)
        d.text(((W - w) / 2, y), ln, font=big, fill=(245, 243, 255))
        y += 120
    if subtitle:
        w = d.textlength(subtitle, font=small)
        d.text(((W - w) / 2, y + 30), subtitle, font=small, fill=(190, 180, 220))
    img.save(out, "PNG")


# --------------------------------------------------------------------- video
def render_video(image: Path, audio: Path, out: Path, style: str, title: str, subtitle: str,
                 duration: float, encoder: str = "libx264", overlay: bool = True,
                 on_progress: Optional[Callable[[float], None]] = None):
    """Still image (+ optional waveform and title) + audio -> 1080p MP4 for YouTube."""
    W, H = 1920, 1080
    fps = 25 if style == "waveform" else 1
    graph = [
        f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:2,eq=brightness=-0.12[bg]",
        f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease[fg]",
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[base]",
    ]
    last = "base"
    if style == "waveform":
        graph.append(f"[1:a]aformat=channel_layouts=mono,showwaves=s={W}x220:mode=cline:rate={fps}:colors=white@0.85[wave]")
        graph.append(f"[{last}][wave]overlay=0:H-260:format=auto[wv]")
        last = "wv"
    fp = font_path()
    tmpfiles = []
    if overlay and fp and title:
        tf = out.with_name("title.txt")
        tf.write_text(title, encoding="utf-8")
        tmpfiles.append(tf)
        dt = (f"drawbox=x=0:y=0:w=iw:h=150:color=black@0.45:t=fill,"
              f"drawtext=fontfile='{fp}':textfile='{tf}':fontsize=60:fontcolor=white:x=60:y=45")
        if subtitle:
            sf_ = out.with_name("subtitle.txt")
            sf_.write_text(subtitle, encoding="utf-8")
            tmpfiles.append(sf_)
            dt = dt.replace("h=150", "h=190") + f",drawtext=fontfile='{fp}':textfile='{sf_}':fontsize=34:fontcolor=white@0.8:x=62:y=122"
        graph.append(f"[{last}]{dt}[t]")
        last = "t"
    tmp = out.with_name(f"video.tmp.{_uid()}.mp4")
    # the mastered MP3/AAC goes into the MP4 untouched (YouTube re-encodes audio anyway)
    acodec = ["-c:a", "copy"] if audio.suffix in (".mp3", ".m4a") else ["-c:a", "aac", "-b:a", "160k"]
    try:
        if style != "waveform":
            # the picture never changes: render it once, encode a 5 min loop (1 keyframe), stream-copy it for the full length
            frame, clip = out.with_name(f"frame.{_uid()}.png"), out.with_name(f"loop.{_uid()}.mp4")
            tmpfiles += [frame, clip]
            run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loop", "1", "-i", str(image), "-filter_complex",
                 ";".join(graph), "-map", f"[{last}]", "-frames:v", "1", str(frame)])
            vc = ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-tune", "stillimage"] if encoder == "libx264" \
                else ["-c:v", encoder, "-preset", "p5", "-cq", "20"]
            run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loop", "1", "-framerate", "1", "-i", str(frame), "-t", "300",
                 *vc, "-pix_fmt", "yuv420p", "-r", "1", "-g", "300", "-an", str(clip)])
            run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-stream_loop", "-1", "-i", str(clip), "-i", str(audio),
                 "-map", "0:v", "-map", "1:a", "-c:v", "copy", *acodec, "-t", f"{duration:.3f}",
                 "-movflags", "+faststart", str(tmp)], progress_total=duration, on_progress=on_progress)
        else:
            vcodec = ["-c:v", encoder]
            vcodec += ["-preset", "veryfast", "-crf", "20"] if encoder == "libx264" else ["-preset", "p4", "-cq", "23"]
            # showwaves needs decoded audio, so read it twice: once for the picture, once copied into the file
            cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loop", "1", "-framerate", str(fps), "-i", str(image),
                   "-i", str(audio), "-filter_complex", ";".join(graph), "-map", f"[{last}]", "-map", "1:a",
                   *vcodec, "-r", str(fps), "-g", str(fps * 10), *acodec, "-shortest", "-movflags", "+faststart", str(tmp)]
            run(cmd, progress_total=duration, on_progress=on_progress)
        check_media(tmp, duration)   # never hand over a broken or silent file
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)
        for f in tmpfiles:
            f.unlink(missing_ok=True)
