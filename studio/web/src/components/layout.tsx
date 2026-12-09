import { Youtube } from "@/components/icons";
import { NavLink, Outlet, Link, useNavigate } from "react-router-dom";
import { Activity, BarChart3, BookMarked, BookOpen, Cpu, LayoutDashboard, ListOrdered, Loader2, Moon, Pause, Play, Search, Settings, Sun } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { api, useAction, useBooks, useLiveUpdates, useStatus } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Tip } from "@/components/ui/misc";
import { PlayerBar } from "@/components/player";
import { AddChaptersButton } from "@/components/add-chapters";
import { cn, fmtLong } from "@/lib/utils";

const GROUPS = [
  { name: "Work", items: [
    { to: "/", label: "Home", icon: LayoutDashboard, end: true, key: "1" },
    { to: "/library", label: "Books", icon: BookOpen, key: "2" },
    { to: "/queue", label: "Queue", icon: ListOrdered, key: "3" }] },
  { name: "Insights", items: [
    { to: "/stats", label: "Stats", icon: BarChart3, key: "4" },
    { to: "/activity", label: "Activity", icon: Activity, key: "5" }] },
  { name: "Help", items: [
    { to: "/playbook", label: "Playbook", icon: BookMarked, key: "6" },
    { to: "/settings", label: "Settings", icon: Settings, key: "7" }] },
];
const NAV = GROUPS.flatMap(g => g.items);

/** Ctrl+K: jump to any page or book by typing. */
function QuickJump({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [q, setQ] = useState("");
  const [i, setI] = useState(0);
  const nav = useNavigate();
  const { data: books } = useBooks();
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => { if (open) { setQ(""); setI(0); setTimeout(() => ref.current?.focus(), 0); } }, [open]);
  const items = useMemo(() => {
    const all = [...NAV.map(n => ({ to: n.to, label: n.label, hint: "Page" })),
      ...(books || []).map(b => ({ to: `/books/${b.id}`, label: b.title, hint: `${b.done}/${b.chapters} ready` }))];
    const s = q.trim().toLowerCase();
    return (s ? all.filter(x => x.label.toLowerCase().includes(s)) : all).slice(0, 12);
  }, [q, books]);
  if (!open) return null;
  const go = (to: string) => { nav(to); onClose(); };
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center bg-black/40 p-4 pt-[15vh] backdrop-blur-sm" onClick={onClose}>
      <div className="w-full max-w-lg overflow-hidden rounded-2xl border bg-popover shadow-2xl" onClick={e => e.stopPropagation()}>
        <div className="flex items-center gap-2 border-b px-4"><Search className="size-4 text-muted-foreground" />
          <input ref={ref} value={q} onChange={e => { setQ(e.target.value); setI(0); }} placeholder="Go to a page or book…"
            className="h-12 flex-1 bg-transparent text-sm outline-none"
            onKeyDown={e => {
              if (e.key === "Escape") onClose();
              if (e.key === "ArrowDown") { e.preventDefault(); setI(x => Math.min(x + 1, items.length - 1)); }
              if (e.key === "ArrowUp") { e.preventDefault(); setI(x => Math.max(x - 1, 0)); }
              if (e.key === "Enter" && items[i]) go(items[i].to);
            }} />
          <kbd className="rounded border px-1.5 text-[10px] text-muted-foreground">Esc</kbd>
        </div>
        <div className="max-h-80 overflow-y-auto p-1.5">
          {items.map((x, k) => (
            <button key={x.to} onMouseEnter={() => setI(k)} onClick={() => go(x.to)}
              className={cn("flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm", k === i && "bg-accent")}>
              <span className="truncate">{x.label}</span><span className="ml-3 shrink-0 text-xs text-muted-foreground">{x.hint}</span>
            </button>
          ))}
          {!items.length && <div className="p-4 text-center text-sm text-muted-foreground">Nothing found</div>}
        </div>
      </div>
    </div>
  );
}

function useTheme() {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains("dark"));
  const toggle = () => {
    const d = !dark;
    setDark(d);
    document.documentElement.classList.toggle("dark", d);
    localStorage.setItem("theme", d ? "dark" : "light");
  };
  return { dark, toggle };
}

export function Layout() {
  const live = useLiveUpdates();
  const { data: s } = useStatus();
  const theme = useTheme();
  const pauseQ = useAction(() => api("/api/queue/pause", { method: "POST" }), "Queue paused");
  const resumeQ = useAction(() => api("/api/queue/resume", { method: "POST" }), "Queue resumed");
  const queued = (s?.counts.queued || 0) + (s?.counts.generating || 0);
  const [jump, setJump] = useState(false);
  const nav = useNavigate();
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setJump(j => !j); return; }
      const typing = (e.target as HTMLElement)?.closest("input, textarea, select, [contenteditable], [role=dialog]");
      if (e.altKey && !typing) { const n = NAV.find(x => x.key === e.key); if (n) { e.preventDefault(); nav(n.to); } }
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [nav]);

  return (
    <div className="flex h-full flex-col">
      <div className="flex min-h-0 flex-1">
        <aside className="hidden w-56 shrink-0 flex-col border-r bg-card/40 md:flex">
          <Link to="/" className="flex items-center gap-2.5 px-5 py-5">
            <img src="/favicon.svg" className="size-7" alt="" />
            <div>
              <div className="font-semibold leading-tight">Narrator Studio</div>
              <div className="text-[11px] text-muted-foreground">Qwen3-TTS · fast engine</div>
            </div>
          </Link>
          <button onClick={() => setJump(true)} className="mx-3 mb-3 flex items-center gap-2 rounded-lg border bg-background/60 px-3 py-2 text-sm text-muted-foreground hover:text-foreground">
            <Search className="size-4" />Jump to…<kbd className="ml-auto rounded border px-1 text-[10px]">Ctrl K</kbd>
          </button>
          <nav className="flex flex-col gap-4 px-3">
            {GROUPS.map(g => (
              <div key={g.name} className="flex flex-col gap-0.5">
                <div className="px-3 pb-1 text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/70">{g.name}</div>
                {g.items.map(n => (
                  <NavLink key={n.to} to={n.to} end={n.end} title={`Alt+${n.key}`} className={({ isActive }) => cn(
                    "relative flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-muted-foreground transition-colors hover:bg-accent hover:text-foreground",
                    isActive && "bg-primary/12 font-medium text-foreground before:absolute before:inset-y-1.5 before:left-0 before:w-1 before:rounded-full before:bg-primary")}>
                    <n.icon className="size-4" />{n.label}
                    {n.to === "/queue" && queued > 0 && <span className="ml-auto rounded-full bg-primary/15 px-1.5 text-[11px] font-semibold text-primary">{queued}</span>}
                  </NavLink>
                ))}
              </div>
            ))}
          </nav>
          <div className="mt-auto space-y-3 p-4 text-xs text-muted-foreground">
            {s?.gpu && (
              <div className="space-y-1.5">
                <div className="flex items-center gap-1.5"><Cpu className="size-3.5" /><span className="truncate">{s.gpu.name.replace("NVIDIA GeForce ", "")}</span></div>
                <div className="h-1 overflow-hidden rounded-full bg-secondary"><div className="h-full bg-primary/70" style={{ width: `${(100 * s.gpu.used_gb) / s.gpu.total_gb}%` }} /></div>
                <div className="tabular">{s.gpu.used_gb} / {s.gpu.total_gb} GB VRAM</div>
              </div>
            )}
            <div className="flex items-center gap-1.5"><Youtube className="size-3.5" />{s?.youtube_connected ? "YouTube connected" : <Link to="/settings" className="underline">Connect YouTube</Link>}</div>
            <div className="flex items-center justify-between">
              <span className="flex items-center gap-1.5"><span className={cn("size-2 rounded-full", live ? "bg-success" : "bg-warning animate-pulse-dot")} />{live ? "Live" : "Reconnecting…"}</span>
              <Button variant="ghost" size="icon-sm" onClick={theme.toggle}>{theme.dark ? <Sun /> : <Moon />}</Button>
            </div>
          </div>
        </aside>

        <div className="flex min-w-0 flex-1 flex-col">
          {/* status strip */}
          <div className="flex h-12 shrink-0 items-center gap-3 border-b px-5 text-sm">
            <EngineDot status={s?.engine} error={s?.engine_error} />
            {s?.current ? (
              <Link to={`/chapters/${s.current.chapter_id}`} className="flex min-w-0 items-center gap-2 hover:underline">
                <Loader2 className="size-3.5 animate-spin text-primary" />
                <span className="truncate">Generating <b className="font-medium">{s.current.title}</b></span>
                <span className="tabular text-muted-foreground">{s.current.seg_done}/{s.current.seg_total} · ~{fmtLong(s.current.eta_seconds)} left</span>
              </Link>
            ) : s?.queue_paused ? <span className="text-info">Queue paused</span>
              : <span className="text-muted-foreground">{s?.engine === "ready" ? "Idle — nothing in the queue" : ""}</span>}
            <div className="ml-auto flex items-center gap-2">
              {s && queued > 0 && <span className="hidden text-xs text-muted-foreground lg:inline tabular">{queued} in queue · ~{fmtLong(s.queue_eta_seconds)}</span>}
              {s?.speed && <Tip content="Recent generation speed"><span className="hidden rounded-full bg-secondary px-2 py-0.5 text-xs tabular sm:inline">{s.speed}× realtime</span></Tip>}
              {s && s.cleanup.pending > 0 && <Tip content="Chapters waiting for DeepSeek cleanup"><span className="hidden items-center gap-1 rounded-full bg-info/15 px-2 py-0.5 text-xs text-info sm:inline-flex"><Loader2 className="size-3 animate-spin" />cleaning {s.cleanup.pending}</span></Tip>}
              <AddChaptersButton />
              {s && (s.queue_paused
                ? <Button size="sm" onClick={() => resumeQ.mutate()}><Play />Resume queue</Button>
                : <Button size="sm" variant="outline" onClick={() => pauseQ.mutate()}><Pause />Pause queue</Button>)}
            </div>
          </div>
          <nav className="flex shrink-0 gap-1 overflow-x-auto border-b px-3 py-1.5 md:hidden">
            {NAV.map(n => (
              <NavLink key={n.to} to={n.to} end={n.end} className={({ isActive }) => cn("flex shrink-0 items-center gap-1.5 rounded-full px-3 py-1 text-xs text-muted-foreground", isActive && "bg-primary/15 text-foreground")}>
                <n.icon className="size-3.5" />{n.label}</NavLink>
            ))}
          </nav>
          <main className="min-h-0 flex-1 overflow-y-auto scrollbar-thin">
            <div className="mx-auto max-w-7xl px-5 py-6 md:px-8"><Outlet /></div>
          </main>
        </div>
      </div>
      <PlayerBar />
      <QuickJump open={jump} onClose={() => setJump(false)} />
    </div>
  );
}

function EngineDot({ status, error }: { status?: string; error?: string | null }) {
  const map: Record<string, [string, string]> = {
    ready: ["bg-success", "Model ready"], loading: ["bg-warning animate-pulse-dot", "Loading model…"],
    idle: ["bg-warning animate-pulse-dot", "Starting…"], error: ["bg-destructive", "Model error"],
  };
  const [c, l] = map[status || "idle"] || map.idle;
  return <Tip content={error || l}><span className="flex items-center gap-1.5 text-xs text-muted-foreground"><span className={cn("size-2 rounded-full", c)} />{l}</span></Tip>;
}
