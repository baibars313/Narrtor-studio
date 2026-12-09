"""
Split long text (a chapter) into TTS-sized chunks at natural boundaries.

Rules:
  * never cut inside a sentence unless the sentence alone is too long
    (then cut at , ; : — and finally at spaces);
  * paragraphs always end a chunk (so the merge can insert a longer pause);
  * hard-wrapped lines (e.g. copied from PDFs) are re-joined into paragraphs;
  * lines with no letters/digits (e.g. "* * *") become scene breaks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, asdict

SENT_END = ".!?。！？…؟۔"
CLOSERS = "\"'”’»)]}」』"
_SENT_RE = re.compile(
    r"[" + re.escape(SENT_END) + r"]+[" + re.escape(CLOSERS) + r"]*"
)
_SOFT_RE = re.compile(r"(?<=[,;:，；、—–])\s*")
_CJK_RE = re.compile(r"[぀-ヿ㐀-鿿가-힯]")
_WORD_RE = re.compile(r"\w", re.UNICODE)

PAUSE_SENTENCE = 0.30   # between chunks inside a paragraph
PAUSE_PARAGRAPH = 0.70  # after a paragraph
PAUSE_SCENE = 1.40      # for "***" style breaks


@dataclass
class Chunk:
    index: int
    text: str
    pause_after: float

    def to_dict(self):
        return asdict(self)


def _paragraphs(text: str):
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    blocks = re.split(r"\n\s*\n", text)
    out = []  # (paragraph_text | None for scene break)
    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n")]
        lines = [ln for ln in lines if ln]
        if not lines:
            continue
        para = ""
        for ln in lines:
            if not _WORD_RE.search(ln):  # "***", "---"
                if para:
                    out.append(para)
                    para = ""
                out.append(None)
                continue
            if not para:
                para = ln
            elif para[-1] in SENT_END + CLOSERS:
                # previous line ended a sentence -> treat newline as paragraph break
                out.append(para)
                para = ln
            else:
                # hard-wrapped line: join (no space between CJK characters)
                sep = "" if (_CJK_RE.match(para[-1]) and _CJK_RE.match(ln[0])) else " "
                para = para + sep + ln
        if para:
            out.append(para)
    return out


def _sentences(par: str):
    """Split after sentence punctuation (+ closing quotes), keeping them attached.
    Don't split when the next word starts lowercase ('"Wait?" she said')."""
    out, start = [], 0
    for m in _SENT_RE.finditer(par):
        end = m.end()
        nxt = par[end:end + 1]
        cjk_punct = m.group(0)[0] in "。！？…"
        if nxt and not nxt.isspace() and not cjk_punct:
            continue  # e.g. "3.14", "e.g.x"
        rest = par[end:].lstrip()
        if rest[:1].islower():
            continue
        out.append(par[start:end].strip())
        start = end
    out.append(par[start:].strip())
    return [p for p in out if p]


def _cjkish(ch: str) -> bool:
    return bool(ch) and (bool(_CJK_RE.match(ch)) or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef")


def _join(a: str, b: str) -> str:
    """Join two text pieces; no space between CJK pieces (incl. CJK quotes/punctuation)."""
    if not a:
        return b
    if not b:
        return a
    if (_cjkish(a[-1]) or _cjkish(b[0])
            or (b[0] in "“‘" and _cjkish(b[1:2]))
            or (a[-1] in "”’" and _cjkish(a[-2:-1]))):
        return a + b
    return a + " " + b


def _hard_split(sentence: str, max_chars: int):
    """Split an over-long sentence at soft punctuation, then at spaces."""
    pieces, cur = [], ""
    for frag in [f for f in _SOFT_RE.split(sentence) if f]:
        if len(cur) + len(frag) + 1 <= max_chars:
            cur = _join(cur, frag) if cur else frag
            continue
        if cur:
            pieces.append(cur)
        cur = ""
        while len(frag) > max_chars:
            cut = frag.rfind(" ", 0, max_chars)
            if cut < max_chars // 3:
                cut = max_chars
            pieces.append(frag[:cut].strip())
            frag = frag[cut:].strip()
        cur = frag
    if cur:
        pieces.append(cur)
    return pieces


def split_text(text: str, target_chars: int = 280, max_chars: int = 420):
    target_chars = max(60, int(target_chars))
    max_chars = max(target_chars, int(max_chars))
    chunks: list[Chunk] = []

    def add(t, pause):
        chunks.append(Chunk(len(chunks), t, pause))

    for para in _paragraphs(text):
        if para is None:
            if chunks:
                chunks[-1].pause_after = max(chunks[-1].pause_after, PAUSE_SCENE)
            continue
        units = []
        for s in _sentences(para):
            units.extend(_hard_split(s, max_chars) if len(s) > max_chars else [s])
        cur = ""
        for u in units:
            joined = _join(cur, u) if cur else u
            if cur and len(joined) > target_chars:
                add(cur, PAUSE_SENTENCE)
                cur = u
            else:
                cur = joined
        if cur:
            add(cur, PAUSE_PARAGRAPH)
    return chunks


def estimate_seconds(text: str) -> float:
    """Rough spoken length: ~14 Latin chars/s, ~4.5 CJK chars/s."""
    cjk = len(_CJK_RE.findall(text))
    other = len(text) - cjk
    return other / 14.0 + cjk / 4.5
