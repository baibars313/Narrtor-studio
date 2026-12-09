(() => {
  const DEFAULT_BOOK = "cddae422ad2d";
  let tabId = null;
  let pageInfo = null;
  let books = [];
  let tickTimer = null;

  const $ = (id) => document.getElementById(id);

  function log(msg, kind = "info") {
    const line = document.createElement("div");
    line.className = kind;
    line.textContent = `[${new Date().toLocaleTimeString()}] ${msg}`;
    $("log").prepend(line);
  }

  function bg(type, payload = {}) {
    return new Promise((resolve, reject) => {
      chrome.runtime.sendMessage({ type, ...payload }, (res) => {
        if (chrome.runtime.lastError) return reject(new Error(chrome.runtime.lastError.message));
        if (!res?.ok) return reject(new Error(res?.error || "error"));
        resolve(res.data);
      });
    });
  }

  function tabMsg(type, payload = {}) {
    return new Promise((resolve, reject) => {
      if (!tabId) return reject(new Error("No WTR tab"));
      chrome.tabs.sendMessage(tabId, { type, ...payload }, (res) => {
        if (chrome.runtime.lastError) return reject(new Error(chrome.runtime.lastError.message));
        if (!res?.ok) return reject(new Error(res?.error || "tab error"));
        resolve(res.data);
      });
    });
  }

  function fmtTime(ts) {
    if (!ts) return "";
    return new Date(ts).toLocaleTimeString();
  }

  function renderJob(job) {
    if (!job || job.status === "idle") {
      $("stats").classList.add("hidden");
      $("stop").disabled = true;
      const ready = !!(pageInfo?.chapterNo || pageInfo?.rawId);
      $("start").disabled = !ready;
      $("badge").textContent = ready ? "Ready" : "No chapter";
      $("badge").className = ready ? "badge ok" : "badge bad";
      return;
    }

    $("stats").classList.remove("hidden");
    const active = job.status === "running" || job.status === "waiting";
    $("stop").disabled = !active;
    $("start").disabled = active || !(pageInfo?.chapterNo || pageInfo?.rawId);

    $("badge").textContent = job.status;
    $("badge").className = "badge " + (active ? "run" : job.status === "done" ? "ok" : job.status === "error" ? "bad" : "run");

    const total = job.total || (job.to - job.from + 1) || 1;
    const done = (job.sent?.length || 0) + (job.failed?.length || 0);
    const pct = Math.min(100, Math.round((done / total) * 100));
    $("bar").style.width = pct + "%";

    $("st-status").textContent = job.status;
    $("st-prog").textContent = `${done}/${total} (${pct}%)`;
    $("st-sent").textContent = String(job.sent?.length || 0);
    $("st-fail").textContent = String(job.failed?.length || 0);
    $("st-left").textContent = String(job.remaining?.length || 0);
    $("st-phase").textContent = job.phase || "–";
    $("st-cur").textContent = job.current != null ? `ch ${job.current}` : "–";
    $("st-next").textContent = job.next != null ? `ch ${job.next}` : "–";
    $("st-msg").textContent = job.lastMessage || "";

    // countdown
    const waitEl = $("st-wait");
    if (job.status === "waiting" && job.waitEndsAt) {
      const left = Math.max(0, Math.ceil((job.waitEndsAt - Date.now()) / 1000));
      waitEl.textContent = left > 0 ? `⏱ ${left}s until ch ${job.next}` : "Starting next…";
    } else {
      waitEl.textContent = "";
    }

    // sent list
    const sentBox = $("list-sent");
    sentBox.innerHTML = "";
    const sent = [...(job.sent || [])].reverse();
    if (!sent.length) sentBox.innerHTML = `<div class="pending">(none yet)</div>`;
    for (const s of sent) {
      const d = document.createElement("div");
      d.className = "ok";
      d.textContent = `✓ ${s.n} · ${s.chars}c · ${fmtTime(s.at)} · ${s.title || ""}`.slice(0, 80);
      sentBox.append(d);
    }

    // failed list
    const failBox = $("list-fail");
    failBox.innerHTML = "";
    const failed = [...(job.failed || [])].reverse();
    if (!failed.length) failBox.innerHTML = `<div class="pending">(none)</div>`;
    for (const f of failed) {
      const d = document.createElement("div");
      d.className = "err";
      d.textContent = `✗ ${f.n} · ${f.error}`.slice(0, 90);
      failBox.append(d);
    }

    // up next (remaining, highlight current/next)
    const nextBox = $("list-next");
    nextBox.innerHTML = "";
    const rem = job.remaining || [];
    if (!rem.length) nextBox.innerHTML = `<div class="pending">(queue empty)</div>`;
    for (const n of rem.slice(0, 20)) {
      const d = document.createElement("div");
      if (n === job.current) {
        d.className = "cur";
        d.textContent = `▶ ch ${n} (current)`;
      } else if (n === job.next || (rem[0] === n && job.current == null)) {
        d.className = "cur";
        d.textContent = `→ ch ${n} (next)`;
      } else {
        d.className = "pending";
        d.textContent = `ch ${n}`;
      }
      nextBox.append(d);
    }
    if (rem.length > 20) {
      const more = document.createElement("div");
      more.className = "pending";
      more.textContent = `… +${rem.length - 20} more`;
      nextBox.append(more);
    }
  }

  function pageReady(info) {
    return !!(info && (info.rawId || info.chapterNo || /\/novel\/\d+/.test(info.origin || "")));
  }

  function showPage(info, tabUrl) {
    pageInfo = info;
    const ready = !!(info?.rawId || info?.chapterNo || (tabUrl && /\/novel\/\d+/.test(tabUrl)));
    if (ready) {
      $("meta").textContent = `click+read · novel/${info?.rawId ?? "?"} · ch ${info?.chapterNo ?? "?"} · keep tab open`;
      if (info?.chapterNo) $("from").value = info.chapterNo;
      $("badge").textContent = "Ready";
      $("badge").className = "badge ok";
      $("start").disabled = false;
    } else {
      $("meta").textContent = tabUrl
        ? `Open a chapter tab first. Got: ${tabUrl}`
        : "Open wtr-lab.com/en/novel/…/chapter-N, then open this popup";
      $("badge").textContent = "No chapter";
      $("badge").className = "badge bad";
      $("start").disabled = true;
    }
  }

  async function ensureContent(tab) {
    try {
      await tabMsg("bot.ping");
    } catch {
      await chrome.scripting.executeScript({
        target: { tabId: tab.id },
        files: ["content.js"],
      });
    }
  }

  async function refreshJob() {
    try {
      const job = await bg("job.get");
      renderJob(job);
    } catch (e) {
      /* ignore */
    }
  }

  async function init() {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    tabId = tab?.id ?? null;
    const url = tab?.url || "";
    let info = WTR.parseNovelUrl(url);
    showPage(info, url);

    try {
      books = await bg("studio.books");
      const sel = $("book");
      sel.innerHTML = "";
      for (const b of books) {
        const o = document.createElement("option");
        o.value = b.id;
        o.textContent = `${b.title} (${b.chapters} ch)`;
        if (b.id === DEFAULT_BOOK) o.selected = true;
        sel.append(o);
      }
      log(`Studio connected · ${books.length} book(s)`, "ok");
    } catch (e) {
      $("book").innerHTML = `<option value="${DEFAULT_BOOK}">Heaven Swallowing…</option>`;
      log(`Studio offline: ${e.message}`, "err");
    }

    if (tabId && /wtr-lab\.com/i.test(url)) {
      try {
      await ensureContent(tab);
      const detected = await tabMsg("wtr.detect").catch(() => null);
      if (detected?.chapterNo || detected?.rawId) {
        info = { ...(info || {}), ...detected };
        showPage(info, url);
      }
      log(`Tab OK · click-bot · ch ${info?.chapterNo ?? "?"} · keep tab open`, "ok");
      } catch (e) {
        if (info?.rawId) log(`Using URL parse (${e.message})`, "warn");
        else log(`Detect failed: ${e.message}`, "err");
      }
    } else {
      log("Active tab is not wtr-lab — open the chapter URL first", "warn");
    }

    await refreshJob();
    chrome.storage.onChanged.addListener((changes, area) => {
      if (area === "local" && changes.wtrJob) renderJob(changes.wtrJob.newValue);
    });
    tickTimer = setInterval(refreshJob, 500);
  }

  $("start").addEventListener("click", async () => {
    if (!tabId) {
      log("No tab id", "err");
      return;
    }
    if (!pageInfo?.chapterNo && !pageInfo?.rawId) {
      log("Open the novel chapter tab first", "err");
      return;
    }
    const bookId = $("book").value;
    const bookTitle = $("book").selectedOptions[0]?.textContent || "";
    const from = Math.max(1, Number($("from").value) || 1);
    let count = Math.min(100, Math.max(1, Number($("count").value) || 1));
    $("count").value = count;
    try {
      await bg("job.start", {
        tabId,
        bookId,
        bookTitle,
        origin: pageInfo.origin || "https://wtr-lab.com",
        rawId: pageInfo.rawId,
        language: pageInfo.language || "en",
        from,
        count,
        dmin: Math.max(1, Number($("dmin").value) || 10),
        dmax: Math.max(1, Number($("dmax").value) || 20),
        queue: $("queue").checked,
      });
      log(`Click-bot started ch ${from}→${from + count - 1} — keep the WTR tab open`, "ok");
      await refreshJob();
    } catch (e) {
      log(`Start failed: ${e.message}`, "err");
    }
  });

  $("stop").addEventListener("click", async () => {
    try {
      await bg("job.stop");
      log("Stop requested", "warn");
    } catch (e) {
      log(e.message, "err");
    }
  });

  $("kick").addEventListener("click", async () => {
    try {
      await bg("job.kick");
      log("Resumed / kicked job", "ok");
      await refreshJob();
    } catch (e) {
      log(e.message, "err");
    }
  });

  $("clear").addEventListener("click", async () => {
    try {
      const job = await bg("job.get");
      if (job.status === "running" || job.status === "waiting") {
        log("Stop the job before clearing", "warn");
        return;
      }
      await bg("job.clear");
      renderJob(null);
      log("Stats cleared", "info");
    } catch (e) {
      log(e.message, "err");
    }
  });

  window.addEventListener("unload", () => {
    if (tickTimer) clearInterval(tickTimer);
  });

  init();
})();
