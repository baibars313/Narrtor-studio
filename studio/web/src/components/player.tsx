import * as React from "react";
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { FastForward, Gauge, Loader2, Pause, Play, Radio, Rewind, SkipBack, SkipForward, Volume2, VolumeX, X } from "lucide-react";
import { useChapter, useSegments, type Segment } from "@/lib/api";
import { cn, fmtDur } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger, Slider, Tip } from "@/components/ui/misc";

export const RATES = [0.75, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2];

interface PlayerCtx {
  chapterId: string | null; playing: boolean; buffering: boolean; time: number; duration: number;
  live: boolean; rate: number; volume: number; muted: boolean; segIdx: number;
  analyser: AnalyserNode | null;
  play: (chapterId: string, at?: number) => void; toggle: () => void; seek: (t: number) => void; skip: (d: number) => void;
  setRate: (r: number) => void; setVolume: (v: number) => void; setMuted: (m: boolean) => void; close: () => void;
}
const Ctx = createContext<PlayerCtx | null>(null);
export const usePlayer = () => useContext(Ctx)!;

const segUrl = (cid: string, s: Segment) => `/api/chapters/${cid}/segments/${s.idx}/audio?v=${s.version}`;

export function PlayerProvider({ children }: { children: React.ReactNode }) {
  const els = useRef<HTMLAudioElement[]>([]);
  if (els.current.length === 0 && typeof Audio !== "undefined") {
    els.current = [new Audio(), new Audio()];
    els.current.forEach(e => { e.preload = "auto"; (e as any).preservesPitch = true; });
  }
  const [chapterId, setChapterId] = useState<string | null>(() => localStorage.getItem("player.chapter"));
  const [playing, setPlaying] = useState(false);
  const [buffering, setBuffering] = useState(false);
  const [time, setTime] = useState(0);
  const [rate, setRateS] = useState(() => Number(localStorage.getItem("player.rate")) || 1);
  const [volume, setVolumeS] = useState(() => Number(localStorage.getItem("player.volume") ?? 1));
  const [muted, setMutedS] = useState(false);
  const [segIdx, setSegIdx] = useState(0);
  const [analyser, setAnalyser] = useState<AnalyserNode | null>(null);

  const chapter = useChapter(chapterId).data;
  const [liveMode, setLiveMode] = useState(false);  // fixed when playback starts
  const segs = useSegments(chapter && (!chapter.has_master || liveMode) ? chapterId : null).data;
  const live = liveMode;

  const st = useRef({ active: 0, segIdx: 0, waiting: -1, live: false, segs: [] as Segment[], cid: "" as string | null, wantPlay: false });
  st.current.live = live; st.current.segs = segs || []; st.current.cid = chapterId;

  const duration = live ? (segs || []).reduce((a, s) => a + (s.duration || 0), 0) : (chapter?.master_seconds || chapter?.audio_seconds || 0);
  const activeEl = () => els.current[st.current.active];

  // ---- Web Audio graph for the visualiser (created on first user gesture)
  const ensureGraph = useCallback(() => {
    if (analyser) { analyser.context.state === "suspended" && (analyser.context as AudioContext).resume(); return; }
    try {
      const ctx = new AudioContext();
      const an = ctx.createAnalyser();
      an.fftSize = 256; an.smoothingTimeConstant = 0.78;
      els.current.forEach(e => ctx.createMediaElementSource(e).connect(an));
      an.connect(ctx.destination);
      setAnalyser(an);
    } catch { /* visualiser is optional */ }
  }, [analyser]);

  // ---- live (segment) playback
  const loadSeg = useCallback((i: number, offset = 0, autoplay = true) => {
    const s = st.current, seg = s.segs[i], cid = s.cid;
    if (!cid) return;
    if (!seg || seg.status !== "done") { s.waiting = i; setBuffering(true); return; }
    s.waiting = -1; setBuffering(false);
    const other = els.current[1 - s.active];
    let el: HTMLAudioElement;
    if (other.dataset.key === `${cid}:${i}:${seg.version}`) { s.active = 1 - s.active; el = other; }  // preloaded
    else { el = activeEl(); el.src = segUrl(cid, seg); el.dataset.key = `${cid}:${i}:${seg.version}`; }
    els.current[1 - s.active].pause();
    el.currentTime = offset;
    el.playbackRate = Number(localStorage.getItem("player.rate")) || 1;
    s.segIdx = i; setSegIdx(i);
    if (autoplay) el.play().catch(() => setPlaying(false));
    const nxt = s.segs[i + 1], o = els.current[1 - s.active];
    if (nxt && nxt.status === "done" && o.dataset.key !== `${cid}:${i + 1}:${nxt.version}`) {
      o.src = segUrl(cid, nxt); o.dataset.key = `${cid}:${i + 1}:${nxt.version}`; o.load();
    }
  }, []);

  // resume when the segment we were waiting for gets generated
  useEffect(() => {
    const s = st.current;
    if (s.waiting >= 0 && segs?.[s.waiting]?.status === "done") loadSeg(s.waiting, 0, true);
  }, [segs, loadSeg]);

  // element events
  useEffect(() => {
    const handlers = els.current.map((el, k) => {
      const onTime = () => {
        if (k !== st.current.active) return;
        const base = st.current.live ? (st.current.segs[st.current.segIdx]?.start || 0) : 0;
        setTime(base + el.currentTime);
      };
      const onEnded = () => {
        if (k !== st.current.active) return;
        if (st.current.live) {
          const n = st.current.segIdx + 1;
          if (n < st.current.segs.length) loadSeg(n, 0, true);
          else { setPlaying(false); }
        } else setPlaying(false);
      };
      const onPlay = () => k === st.current.active && setPlaying(true);
      const onPause = () => k === st.current.active && !el.ended && setPlaying(false);
      const onWaiting = () => k === st.current.active && setBuffering(true);
      const onPlaying = () => k === st.current.active && setBuffering(false);
      const map: [string, any][] = [["timeupdate", onTime], ["ended", onEnded], ["play", onPlay], ["pause", onPause],
        ["waiting", onWaiting], ["playing", onPlaying]];
      map.forEach(([e, h]) => el.addEventListener(e, h));
      return () => map.forEach(([e, h]) => el.removeEventListener(e, h));
    });
    return () => handlers.forEach(h => h());
  }, [loadSeg]);

  // remember position per chapter
  useEffect(() => {
    if (!chapterId || !time) return;
    const t = window.setTimeout(() => localStorage.setItem(`pos:${chapterId}`, String(time)), 1500);
    return () => clearTimeout(t);
  }, [chapterId, Math.floor(time / 5)]);

  const seek = useCallback((t: number) => {
    t = Math.max(0, t);
    if (st.current.live) {
      const ss = st.current.segs;
      let i = ss.findIndex(s => s.start + (s.duration || 0) > t);
      if (i < 0) i = Math.max(0, ss.filter(s => s.status === "done").length - 1);
      const playingNow = !activeEl().paused || st.current.wantPlay;
      loadSeg(i, Math.max(0, t - (ss[i]?.start || 0)), playingNow);
    } else {
      activeEl().currentTime = t;
    }
    setTime(t);
  }, [loadSeg]);

  const startChapter = useCallback((cid: string, at?: number) => {
    els.current.forEach(e => { e.pause(); e.removeAttribute("src"); e.dataset.key = ""; e.load(); });
    st.current.active = 0; st.current.segIdx = 0; st.current.waiting = -1; st.current.wantPlay = true;
    setTime(at ?? Number(localStorage.getItem(`pos:${cid}`) || 0));
    setChapterId(cid); localStorage.setItem("player.chapter", cid);
    pendingStart.current = { cid, at: at ?? Number(localStorage.getItem(`pos:${cid}`) || 0) };
  }, []);
  const pendingStart = useRef<{ cid: string; at: number } | null>(null);

  // once chapter (and segments if live) are loaded, actually start
  useEffect(() => {
    const p = pendingStart.current;
    if (!p || !chapter || chapter.id !== p.cid) return;
    const isLive = !chapter.has_master;
    if (isLive && !segs) return;
    pendingStart.current = null;
    setLiveMode(isLive); st.current.live = isLive;
    const live = isLive;
    const dur = live ? (segs || []).reduce((a, s) => a + (s.duration || 0), 0) : (chapter.master_seconds || 0);
    const at = p.at > dur - 3 ? 0 : p.at;
    if (live) {
      const ss = segs || [];
      let i = ss.findIndex(s => s.start + (s.duration || 0) > at);
      if (i < 0) i = 0;
      loadSeg(i, Math.max(0, at - (ss[i]?.start || 0)), true);
    } else {
      const el = activeEl();
      el.src = `/api/chapters/${chapter.id}/audio?format=mp3&t=${Math.round(chapter.updated_at)}`;
      el.playbackRate = Number(localStorage.getItem("player.rate")) || 1;
      el.currentTime = at;
      el.play().catch(() => setPlaying(false));
    }
  }, [chapter, segs, loadSeg]);

  const play = useCallback((cid: string, at?: number) => { ensureGraph(); startChapter(cid, at); }, [ensureGraph, startChapter]);
  const toggle = useCallback(() => {
    ensureGraph();
    const el = activeEl();
    if (!el.src && chapterId) { startChapter(chapterId, time); return; }
    if (el.paused) { st.current.wantPlay = true; el.play().catch(() => {}); } else { st.current.wantPlay = false; el.pause(); }
  }, [ensureGraph, chapterId, time, startChapter]);
  const skip = useCallback((d: number) => seek(time + d), [seek, time]);
  const setRate = useCallback((r: number) => { setRateS(r); localStorage.setItem("player.rate", String(r)); els.current.forEach(e => e.playbackRate = r); }, []);
  const setVolume = useCallback((v: number) => { setVolumeS(v); localStorage.setItem("player.volume", String(v)); els.current.forEach(e => e.volume = v); }, []);
  const setMuted = useCallback((m: boolean) => { setMutedS(m); els.current.forEach(e => e.muted = m); }, []);
  const close = useCallback(() => { els.current.forEach(e => { e.pause(); e.removeAttribute("src"); e.load(); }); setChapterId(null); localStorage.removeItem("player.chapter"); setPlaying(false); }, []);

  useEffect(() => { els.current.forEach(e => { e.volume = volume; e.playbackRate = rate; }); }, []);

  // OS media controls
  useEffect(() => {
    if (!("mediaSession" in navigator) || !chapter) return;
    navigator.mediaSession.metadata = new MediaMetadata({ title: chapter.title, artist: chapter.book?.author || "", album: chapter.book?.title || "",
      artwork: [{ src: `/api/chapters/${chapter.id}/artwork`, sizes: "512x512" }] });
    navigator.mediaSession.setActionHandler("play", toggle);
    navigator.mediaSession.setActionHandler("pause", toggle);
    navigator.mediaSession.setActionHandler("seekbackward", () => skip(-15));
    navigator.mediaSession.setActionHandler("seekforward", () => skip(15));
  }, [chapter?.id, toggle, skip]);

  // keyboard: space = play/pause, ←/→ = ±10s (when not typing)
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (!chapterId || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName) || t.isContentEditable) return;
      if (e.code === "Space") { e.preventDefault(); toggle(); }
      if (e.code === "ArrowLeft" && e.shiftKey) skip(-10);
      if (e.code === "ArrowRight" && e.shiftKey) skip(10);
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [chapterId, toggle, skip]);

  const value = useMemo<PlayerCtx>(() => ({ chapterId, playing, buffering, time, duration, live, rate, volume, muted, segIdx, analyser,
    play, toggle, seek, skip, setRate, setVolume, setMuted, close }),
    [chapterId, playing, buffering, time, duration, live, rate, volume, muted, segIdx, analyser, play, toggle, seek, skip, setRate, setVolume, setMuted, close]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

// ===================================================================== visualiser
export function Visualizer({ className, bars = 48, mirror = false }: { className?: string; bars?: number; mirror?: boolean }) {
  const { analyser, playing } = usePlayer();
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const c = ref.current;
    if (!c) return;
    const g = c.getContext("2d")!;
    let raf = 0;
    const data = new Uint8Array(analyser ? analyser.frequencyBinCount : 128);
    const color = getComputedStyle(document.documentElement).getPropertyValue("--primary").trim() || "#7c5cff";
    const draw = () => {
      const dpr = window.devicePixelRatio || 1;
      const w = c.clientWidth, h = c.clientHeight;
      if (c.width !== w * dpr) { c.width = w * dpr; c.height = h * dpr; }
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, w, h);
      if (analyser && playing) analyser.getByteFrequencyData(data); else data.fill(0);
      const bw = w / bars;
      for (let i = 0; i < bars; i++) {
        const lo = Math.floor(Math.pow(i / bars, 1.6) * data.length * 0.7), hi = Math.max(lo + 1, Math.floor(Math.pow((i + 1) / bars, 1.6) * data.length * 0.7));
        let v = 0; for (let j = lo; j < hi; j++) v = Math.max(v, data[j]);
        const bh = Math.max(2, (v / 255) ** 1.4 * h * (mirror ? 0.5 : 0.95));
        g.fillStyle = color;
        g.globalAlpha = 0.35 + 0.65 * (v / 255);
        const x = i * bw + bw * 0.18, ww = bw * 0.64;
        if (mirror) g.fillRect(x, h / 2 - bh, ww, bh * 2);
        else g.fillRect(x, h - bh, ww, bh);
      }
      raf = requestAnimationFrame(draw);
    };
    draw();
    return () => cancelAnimationFrame(raf);
  }, [analyser, playing, bars, mirror]);
  return <canvas ref={ref} className={cn("w-full", className)} />;
}

// ===================================================================== bar
export function PlayerBar() {
  const p = usePlayer();
  const { data: ch } = useChapter(p.chapterId);
  const segs = useSegments(ch && p.live ? p.chapterId : null).data;
  const [drag, setDrag] = useState<number | null>(null);
  if (!p.chapterId || !ch) return null;
  const generated = p.duration;
  const total = p.live ? Math.max(generated, ch.estimated_seconds || 0) : p.duration;
  const generating = ch.status === "generating" || ch.status === "queued";
  const t = drag ?? p.time;
  return (
    <div className="border-t bg-card/95 backdrop-blur supports-[backdrop-filter]:bg-card/80">
      <div className="flex items-center gap-4 px-4 py-2.5">
        <Link to={`/chapters/${ch.id}`} className="flex min-w-0 w-64 items-center gap-3 group">
          <img src={`/api/chapters/${ch.id}/artwork?t=${Math.round(ch.updated_at)}`} className="size-11 rounded-md object-cover bg-secondary" alt="" />
          <div className="min-w-0">
            <div className="truncate text-sm font-medium group-hover:underline">{ch.title}</div>
            <div className="truncate text-xs text-muted-foreground">{ch.book?.title}</div>
          </div>
        </Link>
        <div className="flex flex-1 flex-col items-center gap-1 min-w-0">
          <div className="flex items-center gap-1">
            <Tip content="Previous chapter"><Button variant="ghost" size="icon-sm" disabled={!ch.prev_id} onClick={() => ch.prev_id && p.play(ch.prev_id, 0)}><SkipBack /></Button></Tip>
            <Tip content="Back 15s (Shift+←)"><Button variant="ghost" size="icon-sm" onClick={() => p.skip(-15)}><Rewind /></Button></Tip>
            <Button size="icon" className="rounded-full" onClick={p.toggle}>
              {p.buffering && p.playing ? <Loader2 className="animate-spin" /> : p.playing ? <Pause /> : <Play className="translate-x-px" />}
            </Button>
            <Tip content="Forward 15s (Shift+→)"><Button variant="ghost" size="icon-sm" onClick={() => p.skip(15)}><FastForward /></Button></Tip>
            <Tip content="Next chapter"><Button variant="ghost" size="icon-sm" disabled={!ch.next_id} onClick={() => ch.next_id && p.play(ch.next_id, 0)}><SkipForward /></Button></Tip>
          </div>
          <div className="flex w-full max-w-2xl items-center gap-2 text-[11px] text-muted-foreground tabular">
            <span className="w-11 text-right">{fmtDur(t)}</span>
            <div className="relative flex-1">
              {p.live && total > 0 && <div className="pointer-events-none absolute inset-y-0 left-0 my-auto h-1.5 rounded-full bg-primary/20" style={{ width: `${(generated / total) * 100}%` }} />}
              <Slider value={[Math.min(t, total)]} max={Math.max(1, total)} step={0.5}
                onValueChange={([v]) => setDrag(Math.min(v, generated))} onValueCommit={([v]) => { setDrag(null); p.seek(Math.min(v, Math.max(0, generated - 0.5))); }} />
            </div>
            <span className="w-11">{p.live && generating ? `~${fmtDur(total)}` : fmtDur(total)}</span>
          </div>
        </div>
        <div className="flex w-72 items-center justify-end gap-2">
          {p.live && (
            <Tip content={generating ? "Streaming while it generates" : "Playing segments (mastered file not ready yet)"}>
              <span className="flex items-center gap-1 rounded-full bg-primary/15 px-2 py-0.5 text-[11px] font-semibold text-primary">
                <Radio className={cn("size-3", generating && "animate-pulse-dot")} />LIVE {segs ? `${segs.filter(s => s.status === "done").length}/${segs.length}` : ""}
              </span>
            </Tip>
          )}
          <Visualizer className="h-8 w-20" bars={14} />
          <DropdownMenu>
            <DropdownMenuTrigger asChild><Button variant="ghost" size="sm" className="tabular w-16"><Gauge />{p.rate}×</Button></DropdownMenuTrigger>
            <DropdownMenuContent>{RATES.map(r => <DropdownMenuItem key={r} onSelect={() => p.setRate(r)} className={cn(r === p.rate && "text-primary font-semibold")}>{r}× {r === 1 && "(normal)"}</DropdownMenuItem>)}</DropdownMenuContent>
          </DropdownMenu>
          <Button variant="ghost" size="icon-sm" onClick={() => p.setMuted(!p.muted)}>{p.muted || p.volume === 0 ? <VolumeX /> : <Volume2 />}</Button>
          <Slider className="w-20" value={[p.muted ? 0 : p.volume]} max={1} step={0.01} onValueChange={([v]) => { p.setVolume(v); p.setMuted(false); }} />
          <Button variant="ghost" size="icon-sm" onClick={p.close}><X /></Button>
        </div>
      </div>
    </div>
  );
}
