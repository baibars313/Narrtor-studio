"""
YouTube metadata that sells an audiobook / recap episode.

  research(query)        -> what the top videos in the niche use (titles, tags, views)   [YOUTUBE_API_KEY]
  Writer.suggest(...)    -> title, description (hook, summary, timestamps, credits), tags, hashtags  [DeepSeek]

The API key is read-only (search costs 100 quota units of 10,000/day; results are cached for a day).
Uploading still goes through the OAuth connection in Settings.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import Counter

import httpx

log = logging.getLogger("studio.ytmeta")
API = "https://www.googleapis.com/youtube/v3"


def fmt_ts(sec: float) -> str:
    sec = int(max(0, sec))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def research(store, query: str, api_key: str | None = None) -> dict:
    """Top videos for a niche query: their titles, most common tags and views. Cached 24 h."""
    api_key = api_key or os.environ.get("YOUTUBE_API_KEY", "")
    if not api_key or not query.strip():
        return {"query": query, "videos": [], "tags": [], "available": bool(api_key)}
    key = "yt_research:" + query.strip().lower()
    hit = store.get_setting(key)
    if hit and time.time() - hit.get("ts", 0) < 86400:
        return hit
    try:
        r = httpx.get(f"{API}/search", timeout=20, params={
            "part": "snippet", "q": query, "type": "video", "maxResults": 15, "order": "relevance",
            "videoDuration": "long", "relevanceLanguage": "en", "key": api_key})
        r.raise_for_status()
        ids = [it["id"]["videoId"] for it in r.json().get("items", [])]
        vids = []
        if ids:
            v = httpx.get(f"{API}/videos", timeout=20, params={
                "part": "snippet,statistics,contentDetails", "id": ",".join(ids), "key": api_key})
            v.raise_for_status()
            for it in v.json().get("items", []):
                sn, stt = it["snippet"], it.get("statistics", {})
                vids.append({"id": it["id"], "title": sn["title"], "channel": sn["channelTitle"],
                             "views": int(stt.get("viewCount", 0)), "tags": sn.get("tags", [])[:30],
                             "description": sn.get("description", "")[:400]})
        vids.sort(key=lambda x: -x["views"])
        counts = Counter(t.lower().strip() for x in vids for t in x["tags"] if 2 < len(t) < 40)
        out = {"query": query, "ts": time.time(), "available": True, "videos": vids[:12],
               "tags": [t for t, _ in counts.most_common(40)]}
        store.set_setting(key, out)
        return out
    except httpx.HTTPError as e:
        log.warning("youtube research failed: %s", e)
        msg = ""
        if isinstance(e, httpx.HTTPStatusError):
            try:
                msg = e.response.json()["error"]["message"]
            except Exception:
                msg = e.response.text[:200]
        return {"query": query, "videos": [], "tags": [], "available": True, "error": msg or str(e)}


def video_stats(ids: list[str], api_key: str | None = None, bearer: str | None = None) -> dict:
    """views / likes / comments for our uploads (OAuth token sees private videos too)."""
    ids = [i for i in ids if i]
    if not ids:
        return {}
    params, headers = {"part": "statistics,status", "id": ",".join(ids[:50])}, {}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    else:
        api_key = api_key or os.environ.get("YOUTUBE_API_KEY", "")
        if not api_key:
            return {}
        params["key"] = api_key
    r = httpx.get(f"{API}/videos", params=params, headers=headers, timeout=20)
    r.raise_for_status()
    return {it["id"]: {**{k: int(v) for k, v in it.get("statistics", {}).items() if v.isdigit()},
                       "privacy": it.get("status", {}).get("privacyStatus")} for it in r.json().get("items", [])}


SYSTEM = """You are the YouTube SEO and packaging lead for a channel that publishes AI-narrated audiobooks of Chinese web novels (xianxia, xuanhuan, cultivation, system, reincarnation) and manhua/manhwa story recaps. You write metadata that the YouTube algorithm can rank (clear topic, searchable phrases, session watch time) and that the right viewer wants to click, without clickbait the episode does not deliver.

How YouTube ranks this kind of video, apply it:
- Search and suggested traffic match the TITLE and the FIRST 150 CHARACTERS of the description most. Put the novel name and the chapter numbers there, in the words people search ("<novel> audiobook", "<novel> chapter 285").
- Click-through rate comes from one concrete, curiosity-raising promise from THIS episode (a breakthrough, a duel, a humiliation turned around, a secret revealed), not vague hype.
- Session time: link the previous episode and the full playlist, end with a reason to watch the next one.
- Comments signal engagement: a pinned comment asking a specific question about the story.

Return JSON with exactly these keys:
- "title_options": 3 different titles, each 60–90 characters (count them). Pattern: "<Novel name> Ch. <numbers> | <hook from this episode> | Audiobook" (use "Manhua Recap" instead of "Audiobook" if the format is recap). Option 1: curiosity hook. Option 2: power-fantasy hook (realm, technique, victory). Option 3: emotional or character hook. No emojis, at most one ALL-CAPS word, no question to the viewer.
- "best_title": the index (0, 1 or 2) of the option you expect to get the highest click-through rate.
- "search_line": the first line of the description, max 150 characters: novel name + "Chapter(s) <numbers>" + "audiobook" + the hook in plain words.
- "hook": 1–2 sentences that make the viewer stay: stakes and tension of the episode.
- "summary": 3–5 sentences in order of events, using character, sect, realm and technique names (these are search terms). Tease the ending; never state the final twist.
- "next_tease": one sentence teasing what is coming next, without inventing events not hinted in the text.
- "pinned_comment": one friendly question for viewers about a choice or character in this episode, max 200 characters.
- "thumbnail_text": 2–4 punchy words for the thumbnail (e.g. "SOUL POWER AWAKENS").
- "keywords_line": 8–12 comma-separated search phrases a viewer would type.
- "tags": 18–25 YouTube tags, most specific first: novel name and its short form, main character names, sect/family/realm/technique names, then genre tags (xianxia, cultivation, wuxia, xuanhuan, chinese novel audiobook, web novel audiobook, manhua recap if relevant, audiobook full chapter, ai narration). Lowercase, no '#', each under 30 characters, total under 450 characters. Never shorten a name to fit: leave long names out.
- "hashtags": exactly 3, CamelCase with '#', the first one being the novel name without spaces if under 25 characters.

If "channel" is given, that is OUR channel: keep its name consistent, never invent another. Mention it at most once (in pinned_comment).
Use competitor titles and tags only to learn the niche vocabulary; never copy another channel's title or name. Write in English."""

PLAYLIST_SYSTEM = """Write a YouTube playlist description (max 900 characters) for a complete AI-narrated audiobook series of a Chinese web novel. First line: "<novel> full audiobook, all chapters in order" plus genre words people search (cultivation, xianxia, ...). Then 2–3 sentences pitching the story without spoilers, then one line inviting viewers to start from chapter 1 and subscribe for daily chapters. Plain text, no markdown, no emojis. Return only the description."""


class Writer:
    def __init__(self, cleaner):
        self.cleaner = cleaner  # reuses the DeepSeek client from cleanup

    @property
    def available(self) -> bool:
        return self.cleaner.available

    def playlist_description(self, book: dict) -> str:
        user = json.dumps({"novel": book.get("title"), "author": book.get("author"),
                           "description": (book.get("description") or "")[:1500], "niche": book.get("yt_niche")}, ensure_ascii=False)
        return self.cleaner.complete(PLAYLIST_SYSTEM, user, max_tokens=500, temperature=0.6).strip()[:4900]

    def suggest(self, *, book: dict, chapter: dict, markers: list | None, research_data: dict,
                playlist_url: str | None, recap: bool = False, prev: dict | None = None, channel: dict | None = None) -> dict:
        text = chapter.get("text") or ""
        excerpt = text[:7000] + ("\n[...]\n" + text[-1500:] if len(text) > 8500 else "")
        comp = research_data.get("videos", [])[:8]
        user = json.dumps({
            "novel": book.get("title"), "author": book.get("author") or None,
            "book_description": (book.get("description") or "")[:600],
            "episode_title": chapter.get("title"),
            "chapters_in_this_video": [m["title"] for m in markers] if markers else [chapter.get("title")],
            "format": "manhua recap" if recap else "audiobook",
            "competitor_titles": [f'{v["title"]} ({v["views"]:,} views)' for v in comp],
            "common_niche_tags": research_data.get("tags", [])[:30],
            "channel": {k: (channel or {}).get(k) for k in ("name", "tagline", "keywords")} if channel else None,
            "episode_text": excerpt,
        }, ensure_ascii=False)
        raw = self.cleaner.complete(SYSTEM, user, max_tokens=2000, json_mode=True, temperature=0.7)
        try:
            j = json.loads(raw)
        except json.JSONDecodeError:
            j = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
        return self.assemble(j, book=book, chapter=chapter, markers=markers, playlist_url=playlist_url, prev=prev, channel=channel)

    @staticmethod
    def _fit_title(t: str) -> str:
        t = re.sub(r"\s+", " ", str(t)).strip()
        while len(t) > 100 and t.count(" | ") > 1:   # too long: drop the trailing "| Audiobook" first
            t = t.rsplit(" | ", 1)[0]
        if len(t) > 100:                               # still long: cut the hook at a word, keep novel + chapter
            t = t[:100].rsplit(" ", 1)[0].rstrip(" |,-")
        return t

    @classmethod
    def assemble(cls, j: dict, *, book, chapter, markers, playlist_url, prev=None, channel=None) -> dict:
        speed = float(chapter.get("speed") or 1.0)
        tags, total = [], 0
        for t in j.get("tags", []):
            t = str(t).strip().lstrip("#").lower()
            if len(t) > 60:
                continue  # never cut a tag in half
            if t and t not in tags and total + len(t) + 1 <= 480:
                tags.append(t); total += len(t) + 1
        hashtags = [h if str(h).startswith("#") else "#" + str(h) for h in (j.get("hashtags") or [])][:3]
        options = [cls._fit_title(t) for t in (j.get("title_options") or []) if str(t).strip()]
        if not options:
            options = [cls._fit_title(j.get("title") or chapter.get("title", ""))]
        best = j.get("best_title", 0)
        best = best if isinstance(best, int) and 0 <= best < len(options) else 0

        parts = []
        first = " ".join(x for x in (str(j.get("search_line", "")).strip(), str(j.get("hook", "")).strip()) if x)
        parts.append(first)
        if j.get("summary"):
            parts.append(str(j["summary"]).strip())
        if markers and len(markers) > 1:
            parts.append("⏱ Chapters\n" + "\n".join(f"{fmt_ts(m['start'] / speed)} {m['title'].rstrip('. ')}" for m in markers))
        if j.get("next_tease"):
            parts.append("Next: " + str(j["next_tease"]).strip())
        links = []
        if prev and prev.get("yt_video_id"):
            links.append(f"◀ Previous episode: https://youtu.be/{prev['yt_video_id']}")
        if playlist_url:
            links.append(f"▶ All chapters in order: {playlist_url}")
        if links:
            parts.append("\n".join(links))
        author = (book.get("author") or "").strip()
        if author.lower().replace("'", "") in ("unknown", "not know", "not known", "n/a", "na", "-", "anonymous"):
            author = ""
        parts.append(f"Original novel: {book.get('title')}" + (f" by {author}" if author else "")
                     + ". Narrated with an AI voice; fan audiobook adaptation.")
        ch = channel or {}
        name, when = (ch.get("name") or "").strip(), (ch.get("schedule") or "New chapters every day").strip()
        parts.append(f"🔔 Subscribe to {name}" + (f" ({ch['tagline'].strip()})" if ch.get("tagline") else "")
                     + f". {when}. Tell us in the comments what you think happens next!" if name else
                     "🔔 Subscribe for new chapters every day, and tell us in the comments what you think happens next!")
        if ch.get("links"):
            parts.append(str(ch["links"]).strip())
        if j.get("keywords_line"):
            parts.append(str(j["keywords_line"]).strip())
        if hashtags:
            parts.append(" ".join(hashtags))
        return {"title": options[best], "title_options": options, "description": "\n\n".join(p for p in parts if p)[:4900],
                "tags": ", ".join(tags), "hashtags": hashtags,
                "pinned_comment": str(j.get("pinned_comment", "")).strip()[:300],
                "thumbnail_text": str(j.get("thumbnail_text", "")).strip()[:40]}
