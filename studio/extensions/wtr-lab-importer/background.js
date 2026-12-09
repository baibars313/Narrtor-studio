/** Studio API + job state. Automation runs in the content script (click + read). */

const STUDIO = "http://127.0.0.1:8010";
const JOB_KEY = "wtrJob";

async function studio(path, opts = {}) {
  const res = await fetch(`${STUDIO}${path}`, {
    ...opts,
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
  });
  const text = await res.text();
  let data;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }
  if (!res.ok) throw new Error(data?.detail || `Studio HTTP ${res.status}`);
  return data;
}

function emptyJob() {
  return {
    status: "idle",
    bookId: null,
    bookTitle: "",
    tabId: null,
    origin: "",
    rawId: null,
    language: "en",
    from: 1,
    to: 1,
    total: 0,
    current: null,
    next: null,
    phase: "",
    waitEndsAt: null,
    waitSeconds: 0,
    queue: false,
    dmin: 10,
    dmax: 20,
    sent: [],
    failed: [],
    remaining: [],
    startedAt: null,
    finishedAt: null,
    lastMessage: "",
    stopRequested: false,
  };
}

async function getJob() {
  const { [JOB_KEY]: job } = await chrome.storage.local.get(JOB_KEY);
  return job || emptyJob();
}

async function setJob(patch) {
  const cur = await getJob();
  const next = { ...cur, ...patch };
  await chrome.storage.local.set({ [JOB_KEY]: next });
  return next;
}

function tabMsg(tabId, msg) {
  return new Promise((resolve, reject) => {
    chrome.tabs.sendMessage(tabId, msg, (res) => {
      if (chrome.runtime.lastError) return reject(new Error(chrome.runtime.lastError.message));
      if (!res?.ok) return reject(new Error(res?.error || "tab error"));
      resolve(res.data);
    });
  });
}

async function ensureBot(tabId) {
  try {
    await tabMsg(tabId, { type: "bot.ping" });
  } catch {
    await chrome.scripting.executeScript({
      target: { tabId },
      files: ["content.js"],
    });
    await tabMsg(tabId, { type: "bot.ping" });
  }
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    if (msg.type === "studio.books") return await studio("/api/books");
    if (msg.type === "studio.status") return await studio("/api/status");

    if (msg.type === "studio.import") {
      const { bookId, title, text, queue = false } = msg;
      return await studio(`/api/books/${bookId}/import`, {
        method: "POST",
        body: JSON.stringify({
          text,
          title: title || "",
          split_headings: false,
          queue: !!queue,
          clean: true,
        }),
      });
    }

    if (msg.type === "job.get") return await getJob();

    if (msg.type === "job.clear") {
      await chrome.storage.local.set({ [JOB_KEY]: emptyJob() });
      return emptyJob();
    }

    if (msg.type === "job.stop") {
      const j = await getJob();
      await setJob({ stopRequested: true, lastMessage: "Stop requested…" });
      if (j.tabId) {
        try {
          await tabMsg(j.tabId, { type: "bot.stop" });
        } catch {
          /* tab gone */
        }
      }
      await setJob({
        status: "stopped",
        phase: "stopped",
        current: null,
        next: null,
        waitEndsAt: null,
        finishedAt: Date.now(),
        lastMessage: "Stopped",
        stopRequested: false,
      });
      return await getJob();
    }

    if (msg.type === "job.kick") {
      const j = await getJob();
      if (!j.tabId) throw new Error("No tab — open chapter and Start again");
      await ensureBot(j.tabId);
      if (j.status === "running" || j.status === "waiting" || j.status === "error") {
        await setJob({ status: "running", stopRequested: false, lastMessage: "Resuming…" });
        await tabMsg(j.tabId, { type: "bot.start" });
      }
      return await getJob();
    }

    if (msg.type === "job.start") {
      const cur = await getJob();
      if (cur.status === "running" || cur.status === "waiting") {
        throw new Error("Already running — Stop first");
      }
      const {
        tabId, bookId, bookTitle, rawId, language, from, count, dmin, dmax, queue, origin,
      } = msg;
      if (!tabId) throw new Error("No WTR tab");

      const to = from + count - 1;
      const remaining = [];
      for (let n = from; n <= to; n++) remaining.push(n);

      await chrome.storage.local.set({
        [JOB_KEY]: {
          ...emptyJob(),
          status: "running",
          phase: "start",
          bookId,
          bookTitle: bookTitle || "",
          tabId,
          origin: origin || "https://wtr-lab.com",
          rawId: rawId || null,
          language: language || "en",
          from,
          to,
          total: count,
          remaining,
          next: from,
          queue: !!queue,
          dmin: dmin || 10,
          dmax: dmax || 20,
          startedAt: Date.now(),
          lastMessage: `Click-bot start ch ${from}→${to}`,
        },
      });

      await ensureBot(tabId);
      await tabMsg(tabId, { type: "bot.start" });
      return await getJob();
    }

    throw new Error(`unknown ${msg.type}`);
  })()
    .then((data) => sendResponse({ ok: true, data }))
    .catch((e) => sendResponse({ ok: false, error: String(e.message || e) }));
  return true;
});
