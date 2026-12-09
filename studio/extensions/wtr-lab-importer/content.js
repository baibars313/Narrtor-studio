/**
 * Simple automation: read chapter text from the page → Studio → click Next → wait → repeat.
 * No WTR API / cookies.
 */
(() => {
  if (window.__wtrClickBot) return;
  window.__wtrClickBot = true;

  const JOB_KEY = "wtrJob";
  let running = false;
  let stopFlag = false;

  function sleep(ms) {
    return new Promise((r) => setTimeout(r, ms));
  }

  function delayMs(minSec, maxSec) {
    const a = Math.min(minSec, maxSec);
    const b = Math.max(minSec, maxSec);
    return (a + Math.random() * (b - a)) * 1000;
  }

  function chapterNoFromPage() {
    const status = document.querySelector(".chapter-status")?.textContent || "";
    const m = status.match(/Ch\.?\s*(\d+)/i);
    if (m) return Number(m[1]);
    const u = location.pathname.match(/\/chapter-(\d+)/i);
    return u ? Number(u[1]) : null;
  }

  function readChapter() {
    const root = document.querySelector(".chapter-body");
    if (!root) throw new Error("No .chapter-body on page — open an AI chapter");
    const lines = [...root.querySelectorAll(".wtr-line")]
      .map((n) => (n.textContent || "").replace(/\u00a0/g, " ").trim())
      .filter(Boolean);
    if (lines.length < 2) throw new Error("Chapter text empty / still loading");
    const title = lines[0];
    const text = lines.slice(1).join("\n\n").trim();
    if (!text) throw new Error("No body text");
    return { title, text, chapterNo: chapterNoFromPage() };
  }

  function findNextButton() {
    const buttons = [...document.querySelectorAll("button")];
    return (
      buttons.find((b) => /^\s*Next\s*$/i.test(b.textContent || "")) ||
      buttons.find((b) => /Next/i.test(b.textContent || "") && !/Prev/i.test(b.textContent || ""))
    );
  }

  async function waitForChapterChange(prevNo, prevTitle, timeoutMs = 25000) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs) {
      await sleep(400);
      const no = chapterNoFromPage();
      let title = "";
      try {
        title = readChapter().title;
      } catch {
        continue;
      }
      if (prevNo != null && no != null && no !== prevNo) return no;
      if (title && title !== prevTitle) return no;
    }
    throw new Error("Next chapter did not load in time");
  }

  async function getJob() {
    const { [JOB_KEY]: job } = await chrome.storage.local.get(JOB_KEY);
    return job;
  }

  async function setJob(patch) {
    const cur = (await getJob()) || {};
    const next = { ...cur, ...patch };
    await chrome.storage.local.set({ [JOB_KEY]: next });
    return next;
  }

  function studioImport(payload) {
    return new Promise((resolve, reject) => {
      chrome.runtime.sendMessage({ type: "studio.import", ...payload }, (res) => {
        if (chrome.runtime.lastError) return reject(new Error(chrome.runtime.lastError.message));
        if (!res?.ok) return reject(new Error(res?.error || "studio error"));
        resolve(res.data);
      });
    });
  }

  async function finish(status, message) {
    running = false;
    stopFlag = false;
    const job = await getJob();
    await setJob({
      status,
      phase: status,
      current: null,
      next: null,
      waitEndsAt: null,
      remaining: status === "done" ? [] : job?.remaining || [],
      finishedAt: Date.now(),
      lastMessage: message,
      stopRequested: false,
    });
  }

  async function runLoop() {
    if (running) return;
    running = true;
    stopFlag = false;

    let job = await getJob();
    if (!job || (job.status !== "running" && job.status !== "waiting")) {
      running = false;
      return;
    }

    const { bookId, queue, dmin, dmax, to } = job;
    let remaining = [...(job.remaining || [])];

    try {
      // If we're mid-page on the first remaining chapter, scrape current first
      while (remaining.length) {
        job = await getJob();
        if (job?.stopRequested || stopFlag) {
          await finish("stopped", "Stopped by user");
          return;
        }

        const target = remaining[0];
        const nextTarget = remaining[1] ?? null;
        let pageNo = chapterNoFromPage();

        await setJob({
          status: "running",
          phase: "read",
          current: target,
          next: nextTarget,
          remaining,
          waitEndsAt: null,
          lastMessage: `Reading ch ${target} from page…`,
        });

        // Navigate by clicking Next until we hit target (or we're already there)
        let guard = 0;
        while (pageNo != null && pageNo < target && guard < 150) {
          guard++;
          const btn = findNextButton();
          if (!btn) throw new Error("Next button not found");
          const prevTitle = (() => {
            try {
              return readChapter().title;
            } catch {
              return "";
            }
          })();
          const prevNo = pageNo;
          await setJob({
            phase: "click",
            lastMessage: `Click Next (${prevNo} → toward ${target})…`,
          });
          btn.click();
          pageNo = await waitForChapterChange(prevNo, prevTitle);
          await sleep(800);
        }

        pageNo = chapterNoFromPage();
        if (pageNo != null && pageNo !== target) {
          // Might have overshot or page shows different numbering — still scrape what we see if close
          await setJob({
            lastMessage: `Page shows ch ${pageNo}, expected ${target} — scraping current page`,
          });
        }

        // Wait for text to be ready
        let ch = null;
        for (let i = 0; i < 20; i++) {
          try {
            ch = readChapter();
            if (ch.text.length > 80) break;
          } catch {
            /* loading */
          }
          await sleep(500);
        }
        if (!ch?.text) throw new Error(`Could not read text for ch ${target}`);

        const n = ch.chapterNo || target;
        const title = /^chapter\b/i.test(ch.title) ? ch.title : `Chapter ${n}: ${ch.title}`;

        await setJob({
          phase: "import",
          current: n,
          lastMessage: `Saving ${title} → Studio (clean ON)…`,
        });

        try {
          const imported = await studioImport({
            bookId,
            title,
            text: `${title}\n\n${ch.text}`,
            queue: !!queue,
          });
          job = await getJob();
          const sent = [
            ...(job.sent || []),
            { n, title, chars: ch.text.length, at: Date.now(), studioIds: imported?.ids || [] },
          ];
          // drop this target (and any we've passed)
          remaining = remaining.filter((x) => x > n);
          await setJob({
            sent,
            remaining,
            lastMessage: `✓ Sent ch ${n} (${ch.text.length} chars)`,
          });
        } catch (e) {
          job = await getJob();
          const failed = [...(job.failed || []), { n: target, error: String(e.message || e), at: Date.now() }];
          remaining = remaining.slice(1);
          await setJob({
            failed,
            remaining,
            lastMessage: `✗ ch ${target}: ${e.message}`,
          });
        }

        job = await getJob();
        if (job?.stopRequested || stopFlag) {
          await finish("stopped", "Stopped by user");
          return;
        }

        remaining = job.remaining || [];
        if (!remaining.length || (to && chapterNoFromPage() >= to)) {
          await finish("done", `Done · sent ${(job.sent || []).length} · failed ${(job.failed || []).length}`);
          return;
        }

        // Click Next toward the following chapter, then delay
        const btn = findNextButton();
        if (!btn) throw new Error("Next button not found for continue");
        const prevNo = chapterNoFromPage();
        const prevTitle = readChapter().title;
        await setJob({
          status: "waiting",
          phase: "click",
          next: remaining[0],
          lastMessage: `Click Next → ch ${remaining[0]}…`,
        });
        btn.click();
        try {
          await waitForChapterChange(prevNo, prevTitle);
        } catch (e) {
          await setJob({ lastMessage: `Next wait: ${e.message}` });
        }

        const wait = delayMs(dmin || 10, dmax || 20);
        const waitEndsAt = Date.now() + wait;
        await setJob({
          status: "waiting",
          phase: "wait",
          current: n,
          next: remaining[0],
          waitEndsAt,
          waitSeconds: Math.round(wait / 1000),
          lastMessage: `Waiting ${(wait / 1000).toFixed(1)}s → next ch ${remaining[0]}`,
        });

        const step = 300;
        let left = wait;
        while (left > 0) {
          if (stopFlag || (await getJob())?.stopRequested) {
            await finish("stopped", "Stopped by user");
            return;
          }
          await sleep(Math.min(step, left));
          left -= step;
          // refresh countdown message occasionally
          if (left > 0 && left % 3000 < step) {
            await setJob({
              waitEndsAt: Date.now() + left,
              lastMessage: `Waiting ${(left / 1000).toFixed(0)}s → ch ${remaining[0]}`,
            });
          }
        }
      }

      job = await getJob();
      await finish("done", `Done · sent ${(job.sent || []).length} · failed ${(job.failed || []).length}`);
    } catch (e) {
      await finish("error", `Fatal: ${e.message}`);
    }
  }

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    (async () => {
      if (msg.type === "bot.ping") {
        return { ok: true, chapterNo: chapterNoFromPage() };
      }
      if (msg.type === "bot.stop") {
        stopFlag = true;
        return { ok: true };
      }
      if (msg.type === "bot.start") {
        // kick loop without blocking
        setTimeout(() => runLoop(), 50);
        return { ok: true, chapterNo: chapterNoFromPage() };
      }
      if (msg.type === "wtr.detect") {
        const no = chapterNoFromPage();
        const m = location.pathname.match(/\/novel\/(\d+)/i);
        return {
          rawId: m ? Number(m[1]) : null,
          chapterNo: no,
          language: (location.pathname.split("/")[1] || "en").toLowerCase(),
          origin: location.origin,
          chapterId: document.querySelector(".chapter-body")?.getAttribute("data-chapter-id") || null,
        };
      }
      throw new Error(`unknown ${msg.type}`);
    })()
      .then((data) => sendResponse({ ok: true, data }))
      .catch((e) => sendResponse({ ok: false, error: String(e.message || e) }));
    return true;
  });
})();
