/** Shared WTR helpers (content script + popup can load this). */
(() => {
  const AES_KEY = new TextEncoder().encode("IJAFUUxjM25hyzL2AZrn0wl7cESED6Ru");

  function parseNovelUrl(href = "") {
    try {
      const u = new URL(href);
      if (!/wtr-lab\.com$/i.test(u.hostname) && !/\.wtr-lab\.com$/i.test(u.hostname)) {
        return null;
      }
      const language = (u.pathname.split("/")[1] || "en").toLowerCase() || "en";

      // /en/novel/16419/slug/chapter-307
      let m = u.pathname.match(/\/novel\/(\d+)\/([^/]+)(?:\/chapter-(\d+))?/i);
      if (m) {
        return {
          rawId: Number(m[1]),
          slug: m[2],
          chapterNo: m[3] ? Number(m[3]) : null,
          language,
          origin: u.origin,
          kind: "novel",
        };
      }

      // /en/serie-16419/slug[/307|/chapter-307]
      m = u.pathname.match(/\/serie-(\d+)\/([^/]+)(?:\/(?:chapter-)?(\d+))?/i);
      if (m) {
        return {
          rawId: Number(m[1]),
          slug: m[2],
          chapterNo: m[3] ? Number(m[3]) : null,
          language,
          origin: u.origin,
          kind: "serie",
        };
      }

      const qid = u.searchParams.get("raw_id") || u.searchParams.get("serie") || u.searchParams.get("novel");
      const qch = u.searchParams.get("chapter") || u.searchParams.get("chapter_no");
      if (qid) {
        return {
          rawId: Number(qid),
          slug: "",
          chapterNo: qch ? Number(qch) : null,
          language,
          origin: u.origin,
          kind: "query",
        };
      }
      return null;
    } catch {
      return null;
    }
  }

  function detectPage(href = location.href) {
    const fromUrl = parseNovelUrl(href);
    if (typeof document === "undefined") return fromUrl;

    const origin = location.origin;
    const language = (location.pathname.split("/")[1] || "en").toLowerCase() || "en";
    let chapterNo = fromUrl?.chapterNo || null;
    let rawId = fromUrl?.rawId || null;
    let chapterId = null;
    let slug = fromUrl?.slug || "";

    const status = document.querySelector(".chapter-status")?.textContent || "";
    const sm = status.match(/Ch\.?\s*(\d+)\s*\/\s*(\d+)/i);
    if (sm) chapterNo = Number(sm[1]);

    const body = document.querySelector(".chapter-body[data-chapter-id]");
    if (body) chapterId = body.getAttribute("data-chapter-id");

    if (!rawId) {
      const a =
        document.querySelector('a[href*="/novel/"]') ||
        document.querySelector('a[href*="/serie-"]');
      const hrefA = a?.getAttribute("href") || "";
      const nm = hrefA.match(/\/novel\/(\d+)\/([^/?#]+)/i);
      const sm2 = hrefA.match(/\/serie-(\d+)\/([^/?#]+)/i);
      if (nm) {
        rawId = Number(nm[1]);
        slug = nm[2];
      } else if (sm2) {
        rawId = Number(sm2[1]);
        slug = sm2[2];
      }
    }

    if (!rawId) {
      try {
        const nd = document.getElementById("__NEXT_DATA__");
        if (nd) {
          const s = nd.textContent || "";
          const rm = s.match(/"raw_id"\s*:\s*(\d+)/) || s.match(/"novel_id"\s*:\s*(\d+)/);
          if (rm) rawId = Number(rm[1]);
        }
      } catch {
        /* ignore */
      }
    }

    if (!rawId) return fromUrl;
    return {
      rawId,
      slug,
      chapterNo,
      chapterId,
      language: fromUrl?.language || language,
      origin: fromUrl?.origin || origin,
      kind: fromUrl?.kind || "dom",
    };
  }

  function textFromDom() {
    if (typeof document === "undefined") return null;
    const root = document.querySelector(".chapter-body");
    if (!root) return null;
    const lines = [...root.querySelectorAll(".wtr-line")]
      .map((n) => (n.textContent || "").replace(/\u00a0/g, " ").trim())
      .filter(Boolean);
    if (!lines.length) return null;
    return { title: lines[0], text: lines.slice(1).join("\n\n").trim() };
  }

  async function listChapters(origin, rawId, start, end) {
    const url = `${origin}/api/chapters/${rawId}?start=${start}&end=${end}`;
    const res = await fetch(url, { credentials: "include" });
    if (!res.ok) throw new Error(`chapters list HTTP ${res.status}`);
    const j = await res.json();
    return j.chapters || j.data?.chapters || [];
  }

  function b64ToBytes(b64) {
    const bin = atob(b64);
    const out = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  async function decryptBody(encrypted) {
    if (Array.isArray(encrypted)) return encrypted;
    if (typeof encrypted !== "string") throw new Error("Unknown chapter body type");
    let isArray = false;
    let payload = encrypted;
    if (payload.startsWith("arr:")) {
      isArray = true;
      payload = payload.slice(4);
    } else if (payload.startsWith("str:")) {
      payload = payload.slice(4);
    } else {
      return [payload];
    }
    const parts = payload.split(":");
    if (parts.length !== 3) throw new Error("Invalid encrypted body");
    const iv = b64ToBytes(parts[0]);
    const tag = b64ToBytes(parts[1]);
    const ciphertext = b64ToBytes(parts[2]);
    const data = new Uint8Array(ciphertext.length + tag.length);
    data.set(ciphertext, 0);
    data.set(tag, ciphertext.length);
    const key = await crypto.subtle.importKey("raw", AES_KEY, "AES-GCM", false, ["decrypt"]);
    const plain = await crypto.subtle.decrypt({ name: "AES-GCM", iv }, key, data);
    const text = new TextDecoder().decode(plain);
    return isArray ? JSON.parse(text) : [text];
  }

  function htmlToText(html) {
    const d = document.createElement("div");
    d.innerHTML = html;
    return (d.textContent || "").replace(/\u00a0/g, " ").trim();
  }

  function applyGlossary(text, glossary) {
    const terms = glossary?.terms;
    if (!Array.isArray(terms)) return text;
    let out = text;
    for (let i = 0; i < terms.length; i++) {
      const term = terms[i]?.[0];
      if (!term) continue;
      out = out.replaceAll(`※${i}⛬`, term).replaceAll(`※${i}〓`, term);
    }
    return out;
  }

  async function fetchChapterAi({ origin, rawId, chapterNo, chapterId, language = "en" }) {
    const body = {
      translate: "ai",
      language,
      raw_id: rawId,
      chapter_no: chapterNo,
      retry: false,
      force_retry: false,
    };
    if (chapterId) body.chapter_id = chapterId;

    const res = await fetch(`${origin}/api/reader/get`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json;charset=UTF-8" },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(`reader/get HTTP ${res.status}`);
    const j = await res.json();
    if (j.success === false) throw new Error(j.message || "reader/get failed");

    const data = j.data?.data || j.data || {};
    if (data.body == null) throw new Error("No body (login / AI quota?)");

    const lines = await decryptBody(data.body);
    const paras = [];
    for (const el of lines) {
      if (el === "[image]") continue;
      const t = applyGlossary(htmlToText(String(el)), data.glossary_data);
      if (t) paras.push(t);
    }
    const title =
      j.chapter?.title || j.data?.chapter?.title || data.title || `Chapter ${chapterNo}`;
    const text = paras.join("\n\n").trim();
    if (!text) throw new Error("Empty chapter text");
    return { title, text, chapterNo };
  }

  function sleep(ms) {
    return new Promise((r) => setTimeout(r, ms));
  }

  function delayMs(minSec, maxSec) {
    const a = Math.min(minSec, maxSec);
    const b = Math.max(minSec, maxSec);
    return (a + Math.random() * (b - a)) * 1000;
  }

  globalThis.WTR = {
    parseNovelUrl,
    detectPage,
    textFromDom,
    listChapters,
    fetchChapterAi,
    sleep,
    delayMs,
  };
})();
