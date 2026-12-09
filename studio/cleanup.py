"""
Text preparation before narration.

  split_chapters(text)  -> [(title, body)]   one paste may hold one chapter or many
  rule_clean(text)      -> str                free, deterministic fixes (always applied)
  Cleaner.clean(text)   -> str                DeepSeek pass: fixes machine-translation English for the ear

The LLM call is tuned for cost: non-thinking mode (no reasoning tokens), temperature 0, the
rule pass runs first so the model has less to do, long chapters are cut at paragraph breaks and
cleaned in parallel, and a guard rejects any answer that drops or invents content.
"""

from __future__ import annotations

import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

log = logging.getLogger("studio.cleanup")

# ------------------------------------------------------------------ chapter detection
_NUM = r"(?:\d+|[ivxlcdm]+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|[a-z]+-?[a-z]*)"
HEADING_RE = re.compile(
    r"^[ \t]*(?:"
    r"#{1,3}[ \t]+[^\n]+"                                                   # markdown heading
    r"|(?:chapter|ch\.?|episode|part|book|volume|vol\.?)[ \t]*" + _NUM + r"\b[^\n]{0,100}"  # Chapter 285: Title
    r"|(?:prologue|epilogue|interlude|afterword|side story|extra)\b[^\n]{0,80}"
    r"|第[0-9一二三四五六七八九十百千零两]+[章节回卷][^\n]{0,40}"
    r")[ \t]*$",
    re.I | re.M,
)


def tidy_title(line: str) -> str:
    t = line.strip().lstrip("#").strip()
    t = re.sub(r"[\s.。]+$", "", t)
    # "Chapter 285 Soul Power Technique" / "Chapter 285 - x" / "chapter 285:x" -> "Chapter 285: Soul Power Technique"
    m = re.match(r"(?i)^(chapter|ch\.?|episode|part|book|volume|vol\.?)\s*(\d+|[ivxlcdm]+)\b\s*[:：.\-–—]*\s*(.*)$", t)
    if m:
        word = {"ch": "Chapter", "ch.": "Chapter", "vol": "Volume", "vol.": "Volume"}.get(m[1].lower(), m[1].capitalize())
        rest = m[3].strip()
        if rest.islower():
            small = {"a", "an", "the", "of", "and", "or", "in", "on", "at", "to", "for", "with", "by"}
            rest = " ".join(w if i and w in small else w.capitalize() for i, w in enumerate(rest.split()))
        return f"{word} {m[2].upper() if not m[2].isdigit() else m[2]}" + (f": {rest[:1].upper()}{rest[1:]}" if rest else "")
    return t[:200]


def split_chapters(text: str) -> list[tuple[str, str]]:
    """Find chapter headings. Returns [(title, body-without-heading)]; title '' when none found."""
    text = text.replace("\r\n", "\n").strip()
    marks = [m for m in HEADING_RE.finditer(text) if len(m.group(0).strip()) <= 120]
    if not marks:
        return [("", text)] if text else []
    out = []
    pre = text[: marks[0].start()].strip()
    if len(pre) > 200:  # real prose before the first heading (a prologue without a title)
        out.append(("Introduction", pre))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[m.end(): end].strip()
        if body:
            out.append((tidy_title(m.group(0)), body))
    return out


# ------------------------------------------------------------------ rule pass
# whole lines that are site/translator noise (only short, standalone lines are removed)
_JUNK_LINE = re.compile(
    r"^\W*(?:read (?:the )?(?:latest|next|more|this)\b|visit\s+\S+\.(?:com|net|org)|(?:tl|t/n|translator'?s?|editor'?s?|e/n|a/n|author'?s?)\s*(?:note)?\s*:|"
    r"please support|support (?:us|me|the translator) on|patreon\.com|ko-fi|discord\.gg|this chapter (?:is|was) (?:brought|translated|edited)|"
    r"if you (?:find|see) any errors|(?:chapter )?end of chapter|previous chapter|next chapter|table of contents)",
    re.I,
)
# notes inside a sentence: "(TL note: ...)", "[T/N: ...]"
_INLINE_NOTE = re.compile(r"\s*[\(\[]\s*(?:tl|t/n|translator'?s?|editor'?s?|e/n|a/n|author'?s?)(?:\s*note)?\s*[:\-][^\)\]]*[\)\]]", re.I)


def rule_clean(text: str) -> str:
    t = text.replace("\r\n", "\n").replace(" ", " ").replace("　", " ")
    t = _INLINE_NOTE.sub("", t)
    t = "\n".join(l for l in t.split("\n") if not (len(l) < 160 and _JUNK_LINE.match(l.strip())))
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    # ellipses / dashes / repeated punctuation the TTS reads badly
    t = re.sub(r"(?:\.\s*){3,}|…+", "...", t)
    t = re.sub(r"\.\.\.(?=[A-Za-z\"“])", "... ", t)
    t = re.sub(r"[—–]{2,}|--+", "—", t)
    t = re.sub(r"([!?])[!?]+", r"\1", t)
    t = re.sub(r"~+", "", t)
    t = re.sub(r"(?m)\*{3,}|^\s*[-=_*#~]{3,}\s*$", "* * *", t)  # scene break
    # stutters: "W-what" -> "What", "I-I" -> "I"
    t = re.sub(r"\b([A-Za-z])-(?:\1-)*\1(\w*)", lambda m: m[1] + m[2], t, flags=re.I)
    t = re.sub(r"\b(\w+)(?:-\1\b)+", r"\1", t, flags=re.I)
    # 'said:"' -> 'said, "'
    t = re.sub(r"(\w)\s*:\s*([\"“])", r"\1, \2", t)
    # lines broken mid-sentence (copy/paste from PDFs): join when the next line starts lowercase
    t = re.sub(r"(?<=[a-z,])\n(?=[a-z])", " ", t)
    # web novels put one paragraph per line: make every line its own paragraph
    t = re.sub(r"\n+", "\n\n", t)
    return dedupe_paragraphs(t.strip())


def _norm(p: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", p.lower())


def dedupe_paragraphs(t: str) -> str:
    """Drop a paragraph that repeats the one right before it (sites print the chapter title twice)."""
    out = []
    for p in t.split("\n\n"):
        if out and _norm(p) and _norm(p) == _norm(out[-1]):
            continue
        out.append(p)
    return "\n\n".join(out)


# ------------------------------------------------------------------ LLM pass
SYSTEM_PROMPT = """You are the text editor for an audiobook narrator. You receive a chapter of a web novel (often a Chinese cultivation novel translated by machine) and return the same chapter, edited so it reads aloud smoothly in a calm, neutral narration.

EDIT, line by line:
1. Fix machine-translation English: wrong tense, missing articles, broken word order, wrong pronouns (he/she/it), awkward literal phrasing. Keep the author's meaning and the order of events.
2. Fix spelling, typos, missing spaces, doubled words, run-on sentences. Split sentences longer than about 40 words at a natural point.
3. Write for the ear: spell out symbols and short forms a narrator would say ("Lv. 5" -> "Level 5", "HP" stays, "&" -> "and", "%" -> "percent", "vs." -> "versus", "Mr." stays). Write numbers as a reader would say them when that is clearer.
4. Remove stutters and filler noise ("W-what", "Ahhhh", "Hmph hmph", "...!?"), repeated punctuation, emoticons, and text-message styling. Keep a short "Hmph." or "Ah." where it is a real line.
5. Normalise names: the same character, place, sect or technique must be spelled and capitalised the same way every time (Proper Case for techniques and realms, e.g. "Soul Power Technique", "Foundation Establishment").
6. Dialogue: keep every line of dialogue and who says it. Use straight double quotes. Put a comma before a quote after a speech verb (said, "...") instead of a colon.
7. Delete anything that is not story: translator or editor notes, author notes, website or app names, links, "please read at", "support us on Patreon", chapter navigation, ads, word counts.
8. Soften content that YouTube may flag, without changing what happens: graphic gore becomes brief and non-graphic, explicit sexual detail becomes implied, slurs become neutral words. Fights, deaths and threats stay.

DO NOT:
- summarise, shorten scenes, skip paragraphs, or merge paragraphs;
- add new events, descriptions, commentary, or a title;
- change names, ranks, numbers that matter to the plot, or the point of view;
- use markdown, bullet points, asterisks, or bold.

Keep every paragraph as its own paragraph, separated by one blank line. Keep "* * *" scene breaks.
Reply with the edited chapter text only: no preface, no notes, no quotation marks around the whole text.

Example input:
Jiang Chen said:"Senior brother,W-w-what are you doing??"
Lin Feng's face turned extremely ugly....He didn't expect that this brat actually dares to block his way!!!(TL note: brat = junior)
Example output:
Jiang Chen said, "Senior Brother, what are you doing?"

Lin Feng's face turned extremely ugly. He had not expected that this brat would actually dare to block his way!"""


class CleanupError(RuntimeError):
    pass


class Cleaner:
    """DeepSeek-backed cleanup. Configured from the environment (studio/.env)."""

    def __init__(self):
        self.api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
        self.base_url = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
        self.model = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
        # off = non-thinking (cheapest, deterministic); low/high = thinking mode (better on very broken text)
        self.reasoning = os.environ.get("DEEPSEEK_REASONING", "off").lower()
        self.piece_chars = int(os.environ.get("DEEPSEEK_PIECE_CHARS", 9000))
        self.parallel = int(os.environ.get("DEEPSEEK_PARALLEL", 4))
        self.timeout = float(os.environ.get("DEEPSEEK_TIMEOUT", 180))
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "cache_hit_tokens": 0, "calls": 0}
        self.on_usage = None  # callback(usage dict) -> lifetime totals are kept in the database

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def describe(self) -> dict:
        return {"available": self.available, "model": self.model, "reasoning": self.reasoning, **self.usage}

    # -- one request
    def _call(self, text: str) -> str:
        return self.complete(SYSTEM_PROMPT, text, max_tokens=min(32000, int(len(text) / 2.5) + 1000))

    def complete(self, system: str, user: str, max_tokens: int = 2000, json_mode: bool = False,
                 temperature: float = 0.0) -> str:
        """One stateless chat call (no thinking tokens unless DEEPSEEK_REASONING says so)."""
        if not self.available:
            raise CleanupError("DEEPSEEK_API_KEY is not set")
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "max_tokens": max_tokens,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if self.reasoning in ("off", "none", "disabled", ""):
            body["thinking"] = {"type": "disabled"}
            body["temperature"] = temperature  # only honoured without thinking
        else:
            body["thinking"] = {"type": "enabled"}
            body["reasoning_effort"] = self.reasoning
        last = None
        for attempt in range(4):
            try:
                r = httpx.post(f"{self.base_url}/chat/completions", json=body, timeout=self.timeout,
                               headers={"Authorization": f"Bearer {self.api_key}"})
                if r.status_code in (429, 500, 502, 503, 504):
                    raise CleanupError(f"DeepSeek HTTP {r.status_code}")
                if r.status_code >= 400:
                    msg = r.json().get("error", {}).get("message", r.text[:200]) if r.headers.get("content-type", "").startswith("application/json") else r.text[:200]
                    raise CleanupError(f"DeepSeek HTTP {r.status_code}: {msg}")  # not retried below
                data = r.json()
                u = data.get("usage") or {}
                self.usage["calls"] += 1
                self.usage["prompt_tokens"] += u.get("prompt_tokens", 0)
                self.usage["completion_tokens"] += u.get("completion_tokens", 0)
                self.usage["cache_hit_tokens"] += u.get("prompt_cache_hit_tokens", 0)
                if self.on_usage:
                    self.on_usage(u)
                choice = data["choices"][0]
                out = (choice["message"].get("content") or "").strip()
                if choice.get("finish_reason") == "length":
                    raise CleanupError("DeepSeek answer was cut off (max_tokens)")
                return out
            except (httpx.HTTPError, CleanupError) as e:
                last = e
                if isinstance(e, CleanupError) and "HTTP 4" in str(e) and "429" not in str(e):
                    raise
                time.sleep(2 * (attempt + 1))
        raise CleanupError(str(last))

    @staticmethod
    def _pieces(text: str, size: int) -> list[str]:
        paras = text.split("\n\n")
        out, cur = [], ""
        for p in paras:
            if cur and len(cur) + len(p) + 2 > size:
                out.append(cur); cur = p
            else:
                cur = f"{cur}\n\n{p}" if cur else p
        if cur:
            out.append(cur)
        return out

    @staticmethod
    def _check(src: str, out: str) -> str | None:
        """Reject answers that summarise, truncate or ramble."""
        if not out:
            return "empty answer"
        ratio = len(out) / max(1, len(src))
        if abs(len(out) - len(src)) < 80:   # tiny pieces: stutters/notes alone can move the ratio a lot
            return None
        if ratio < 0.75:
            return f"answer is {ratio:.0%} of the input (content dropped)"
        if ratio > 1.4:
            return f"answer is {ratio:.0%} of the input (content added)"
        return None

    def clean(self, text: str) -> tuple[str, list[str]]:
        """Returns (cleaned_text, warnings). Pieces that fail the guard keep the rule-cleaned text."""
        if not self.available:
            raise CleanupError("DEEPSEEK_API_KEY is not set")
        base = rule_clean(text)
        head = ""
        first, _, rest = base.partition("\n\n")
        if rest and HEADING_RE.fullmatch(first.strip()):
            head, base = first.strip(), rest  # the title is not story text: keep it out of the edit
        pieces = self._pieces(base, self.piece_chars)
        warnings: list[str] = []

        def one(i_p):
            i, p = i_p
            out = self._call(p)
            out = re.sub(r"^```\w*\n|\n```$", "", out).strip()
            bad = self._check(p, out)
            if bad:
                warnings.append(f"part {i + 1}: {bad}; kept the rule-cleaned text")
                return p
            return rule_clean(out)

        with ThreadPoolExecutor(max(1, min(self.parallel, len(pieces)))) as ex:
            outs = list(ex.map(one, enumerate(pieces)))
        body = "\n\n".join(outs)
        return (f"{head}\n\n{body}" if head else body), warnings
