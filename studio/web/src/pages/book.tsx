import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { DndContext, closestCenter, PointerSensor, useSensor, useSensors, type DragEndEvent } from "@dnd-kit/core";
import { arrayMove, SortableContext, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { ArrowLeft, BookPlus, Clapperboard, Clock3, Combine, Copy, Cpu, FileUp, GripVertical, Hash, ImagePlus, Link2, ListPlus,
  ListVideo, MoreHorizontal, Pencil, Play, Search, Sparkles, Trash2, X } from "lucide-react";
import { toast } from "sonner";
import { Youtube } from "@/components/icons";
import { Select } from "@/components/ui/select";
import { UploadDialog } from "@/components/upload-dialog";
import { api, onYouTube, upload, useAction, useBook, useStatus, type Book, type Chapter } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger, Empty, Switch, Tip } from "@/components/ui/misc";
import { ChapterControls, Confirm, ProgressLine, StatusBadge, TaskBadge, YtLiveBadge } from "@/components/common";
import { BookDialog, Cover } from "@/pages/library";
import { usePlayer } from "@/components/player";
import { AddChaptersButton } from "@/components/add-chapters";
import { cn, fmtAgo, fmtDur, fmtLong, fmtNum } from "@/lib/utils";

type Filter = "all" | "merged" | "parts" | "unmerged" | "saved" | "working" | "ready" | "no_video" | "not_uploaded" | "uploaded" | "duplicates" | "problems";
type Ctx = { parts: Set<string>; dups: Set<string> };
const FILTERS: { k: Filter; label: string; tip: string; test: (c: Chapter, x: Ctx) => boolean }[] = [
  { k: "all", label: "All", tip: "Everything in this book", test: () => true },
  { k: "merged", label: "Merged videos", tip: "Long videos made from several chapters", test: c => isMerged(c) },
  { k: "parts", label: "Already merged", tip: "Single chapters that are already inside a merged video (safe to delete)", test: (c, x) => x.parts.has(c.id) },
  { k: "unmerged", label: "Not merged yet", tip: "Single chapters that no merged video contains", test: (c, x) => !isMerged(c) && !x.parts.has(c.id) },
  { k: "saved", label: "Not generated", tip: "Saved text, no audio yet", test: c => c.status === "draft" },
  { k: "working", label: "In progress", tip: "Queued, generating or paused", test: c => ["queued", "generating", "paused"].includes(c.status) },
  { k: "ready", label: "Ready", tip: "Audio finished", test: c => c.status === "done" },
  { k: "no_video", label: "Needs video", tip: "Audio finished but no video rendered", test: c => c.status === "done" && c.video_status !== "done" },
  { k: "not_uploaded", label: "Not on YouTube", tip: "Finished but not uploaded", test: c => c.status === "done" && !onYouTube(c) },
  { k: "uploaded", label: "On YouTube", tip: "Uploaded", test: c => onYouTube(c) },
  { k: "duplicates", label: "Duplicates", tip: "The same chapter number imported more than once", test: (c, x) => x.dups.has(c.id) },
  { k: "problems", label: "Problems", tip: "Something failed", test: c => c.status === "failed" || c.status === "cancelled" || [c.video_status, c.yt_status, c.master_status].includes("failed") },
];

const chapterNo = (c: Chapter) => { const m = c.title.match(/\d+/); return m ? +m[0] : null; };
const isMerged = (c: Chapter) => !!c.markers && c.markers.length > 1;

/** The single chapters a merged video was made from (and any duplicate imports of them) that still exist. */
function partsOf(m: Chapter, rows: Chapter[]): Chapter[] {
  const mk = m.markers || [];
  const ids = new Set(mk.map(x => x.id).filter(Boolean));
  const nums = new Set(mk.map(x => x.title.match(/\d+/)?.[0]).filter(Boolean).map(Number));
  const titles = new Set(mk.map(x => x.title.trim().toLowerCase()));
  return rows.filter(r => r.id !== m.id && !isMerged(r) && (ids.has(r.id)
    || (chapterNo(r) != null ? nums.has(chapterNo(r)!) : titles.has(r.title.trim().toLowerCase()))));
}

/** "288-317, 320" or "1-9": chapter numbers from titles; if a number matches no title, it means the n-th row. */
function parseRange(q: string, rows: Chapter[]): Set<string> {
  const out = new Set<string>();
  const byNo = new Map<number, string[]>();
  rows.forEach(r => { const n = chapterNo(r); if (n != null) byNo.set(n, [...(byNo.get(n) || []), r.id]); });
  for (const part of q.split(/[,\s]+/).filter(Boolean)) {
    const m = part.match(/^#?(\d+)(?:[-–](\d+))?$/);
    if (!m) continue;
    const a = +m[1], b = m[2] ? +m[2] : a;
    const byPosition = part.startsWith("#") || ![...Array(b - a + 1)].some((_, i) => byNo.has(a + i));
    for (let n = Math.min(a, b); n <= Math.max(a, b); n++) {
      if (byPosition) { const r = rows[n - 1]; if (r) out.add(r.id); }
      else (byNo.get(n) || []).forEach(id => out.add(id));
    }
  }
  return out;
}

export default function BookPage() {
  const { id } = useParams();
  const nav = useNavigate();
  const { data: b, isLoading } = useBook(id);
  const player = usePlayer();
  const [dlg, setDlg] = useState<null | "edit" | "delete" | "merge" | "merge-upload" | "upload" | "delete-sel">(null);
  const [rows, setRows] = useState<Chapter[]>([]);
  const [sel, setSel] = useState<Set<string>>(new Set());
  const [anchor, setAnchor] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const [q, setQ] = useState("");
  const [range, setRange] = useState("");
  const coverInput = useRef<HTMLInputElement>(null);
  const fileInput = useRef<HTMLInputElement>(null);
  useEffect(() => { if (b?.chapter_list) setRows(b.chapter_list); }, [b?.chapter_list]);
  useEffect(() => { setSel(new Set()); setFilter("all"); setQ(""); }, [id]);

  // merged videos always come first, then the single chapters in book order
  const ordered = useMemo(() => [...rows.filter(isMerged), ...rows.filter(r => !isMerged(r))], [rows]);
  const ctx = useMemo<Ctx>(() => {
    const parts = new Set<string>();
    rows.filter(isMerged).forEach(m => partsOf(m, rows).forEach(p => parts.add(p.id)));
    const byNo = new Map<number, string[]>();
    rows.forEach(r => { const n = chapterNo(r); if (n != null && !isMerged(r)) byNo.set(n, [...(byNo.get(n) || []), r.id]); });
    return { parts, dups: new Set([...byNo.values()].filter(v => v.length > 1).flat()) };
  }, [rows]);
  const visible = useMemo(() => {
    const f = FILTERS.find(x => x.k === filter)!;
    const s = q.trim().toLowerCase();
    return ordered.filter(c => f.test(c, ctx) && (!s || c.title.toLowerCase().includes(s)));
  }, [ordered, ctx, filter, q]);
  const counts = useMemo(() => Object.fromEntries(FILTERS.map(f => [f.k, rows.filter(c => f.test(c, ctx)).length])), [rows, ctx]);
  const visMerged = visible.filter(isMerged), visSingle = visible.filter(c => !isMerged(c));
  const selected = rows.filter(r => sel.has(r.id));
  const selSeconds = selected.reduce((a, c) => a + (c.status === "done" ? (c.master_seconds || c.audio_seconds) : c.estimated_seconds), 0);

  // Esc clears the selection, Ctrl/Cmd+A selects everything visible
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      const typing = (e.target as HTMLElement)?.closest("input, textarea, [contenteditable]");
      if (e.key === "Escape" && sel.size && !typing) setSel(new Set());
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a" && !typing) { e.preventDefault(); setSel(new Set(visible.map(v => v.id))); }
      if (e.key === "Delete" && sel.size && !typing) setDlg("delete-sel");
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [sel, visible]);

  const pick = (c: Chapter, e: { shiftKey: boolean; ctrlKey: boolean; metaKey: boolean }) => {
    setSel(prev => {
      const n = new Set(prev);
      if (e.shiftKey && anchor) {  // range between the last clicked row and this one (in the visible order)
        const ids = visible.map(v => v.id);
        const [i, j] = [ids.indexOf(anchor), ids.indexOf(c.id)].sort((x, y) => x - y);
        if (i >= 0) ids.slice(i, j + 1).forEach(x => n.add(x));
      } else n.has(c.id) ? n.delete(c.id) : n.add(c.id);
      return n;
    });
    setAnchor(c.id);
  };
  const selectParts = (ms: Chapter[]) => {
    const ids = ms.flatMap(m => partsOf(m, rows).map(p => p.id));
    if (!ids.length) { toast.info("Their separate chapters are already gone"); return; }
    setSel(new Set(ids)); setFilter("all"); setQ("");
    toast.success(`Selected ${ids.length} separate chapter(s) inside the merged video${ms.length > 1 ? "s" : ""}. Press Delete to remove them.`);
  };
  const applyRange = () => {
    const ids = parseRange(range, rows);
    if (!ids.size) { toast.error("No chapters match. Try 288-317, 1-9 or #1-#9 for row numbers"); return; }
    setSel(new Set([...sel, ...ids])); setRange("");
    toast.success(`Selected ${ids.size} chapter(s)`);
  };

  const queueAll = useAction(() => api(`/api/books/${id}/queue-all`, { method: "POST" }), r => `Queued ${r.queued} chapter(s)`);
  const renderAll = useAction(() => api(`/api/books/${id}/render-all`, { method: "POST" }), r => `Rendering ${r.queued} video(s)`);
  const remaster = useAction(() => api(`/api/remaster?book_id=${id}`, { method: "POST" }), r => `Remastering ${r.queued} chapter(s) — about a minute each, no regeneration`);
  const genSel = useAction(async () => { for (const c of selected) if (!["queued", "generating", "done"].includes(c.status)) await api(`/api/chapters/${c.id}/generate`, { method: "POST" }); return selected.length; }, "Queued the selected chapters");
  const share = useAction((on: boolean) => api(`/api/books/${id}/share?enable=${on}`, { method: "POST" }));
  const del = useAction(() => api(`/api/books/${id}`, { method: "DELETE" }), "Book deleted");
  const cover = useAction((f: File) => upload(`/api/books/${id}/cover`, f), "Cover updated");
  const files = useAction((fs: File[]) => upload(`/api/books/${id}/upload`, fs, "files"), r => `Added ${r.created} chapter(s)`);
  const order = useAction((ids: string[]) => api(`/api/books/${id}/order`, { method: "POST", json: { ids } }));
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }));

  if (isLoading) return <div className="text-muted-foreground">Loading…</div>;
  if (!b) return <Empty title="Book not found"><Link to="/library" className="underline">Back to library</Link></Empty>;

  const shareUrl = b.share_token ? `${location.origin}/listen/${b.share_token}` : "";
  const firstPlayable = rows.find(c => c.has_master || c.streamable);
  const canDrag = filter === "all" && !q && !sel.size;
  const onDragEnd = (e: DragEndEvent) => {
    if (!e.over || e.active.id === e.over.id || rows.find(r => r.id === e.over!.id && isMerged(r))) return;
    const next = arrayMove(rows, rows.findIndex(r => r.id === e.active.id), rows.findIndex(r => r.id === e.over!.id));
    setRows(next);
    order.mutate(next.map(r => r.id));
  };

  return (
    <div className="pb-24">
      <Link to="/library" className="mb-4 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"><ArrowLeft className="size-4" />Library</Link>

      {/* ---------------------------------------------------------------- header */}
      <div className="flex flex-col gap-6 rounded-2xl border bg-card p-5 shadow-sm sm:flex-row">
        <button className="group relative w-28 shrink-0 cursor-pointer self-start" onClick={() => coverInput.current?.click()} title="Change cover">
          <Cover b={b} />
          <div className="absolute inset-0 grid place-items-center rounded-lg bg-black/55 text-white opacity-0 transition-opacity group-hover:opacity-100"><ImagePlus className="size-5" /></div>
        </button>
        <input ref={coverInput} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={e => { const f = e.target.files?.[0]; if (f) cover.mutate(f); e.target.value = ""; }} />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0">
              <h1 className="text-2xl font-semibold tracking-tight sm:text-3xl">{b.title}</h1>
              <div className="mt-1 text-sm text-muted-foreground">{b.author ? `by ${b.author} · ` : ""}{b.speaker} voice</div>
            </div>
            <div className="flex flex-wrap gap-2">
              {firstPlayable && <Button variant="outline" onClick={() => player.play(firstPlayable.id)}><Play />Play</Button>}
              <AddChaptersButton bookId={b.id} size="default" />
              <DropdownMenu>
                <DropdownMenuTrigger asChild><Button variant="outline" size="icon" aria-label="More"><MoreHorizontal /></Button></DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuItem onSelect={() => setDlg("edit")}><Pencil />Edit book, voice &amp; niche</DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => fileInput.current?.click()}><FileUp />Upload .txt files</DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem onSelect={() => queueAll.mutate()}><ListPlus />Generate all chapters</DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => renderAll.mutate()}><Clapperboard />Render all videos</DropdownMenuItem>
                  <DropdownMenuItem onSelect={() => remaster.mutate()}><Sparkles />Remaster all (new voice tone)</DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem className="text-destructive [&_svg]:text-destructive" onSelect={() => setDlg("delete")}><Trash2 />Delete book</DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
              <input ref={fileInput} type="file" multiple accept=".txt,.md,.markdown,text/plain" hidden onChange={e => { const fs = Array.from(e.target.files || []); if (fs.length) files.mutate(fs); e.target.value = ""; }} />
            </div>
          </div>
          <div className="mt-4 grid grid-cols-2 gap-2 sm:grid-cols-4">
            <Pill k="Ready" v={`${b.done} / ${b.chapters}`} />
            <Pill k="Audio" v={fmtLong(b.audio_seconds)} />
            <Pill k="On YouTube" v={fmtNum(b.uploaded)} />
            <Pill k="GPU time" v={fmtLong(rows.reduce((a, c) => a + (c.gen_seconds || 0), 0))} />
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-2 text-sm">
            <PlaylistRow b={b} />
            <div className="flex items-center gap-2 rounded-full border px-3 py-1">
              <Link2 className="size-3.5 text-muted-foreground" />Public page<Switch checked={!!b.share_token} onCheckedChange={on => share.mutate(on)} />
              {shareUrl && <button className="text-xs text-primary hover:underline" onClick={() => { navigator.clipboard.writeText(shareUrl); toast.success("Link copied"); }}><Copy className="inline size-3" /> copy link</button>}
            </div>
          </div>
        </div>
      </div>

      {/* ---------------------------------------------------------------- toolbar */}
      <div className="sticky top-0 z-20 -mx-1 mt-6 space-y-2 bg-background/90 px-1 py-2 backdrop-blur">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-48 flex-1 sm:max-w-xs">
            <Search className="absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input value={q} onChange={e => setQ(e.target.value)} placeholder="Search chapters" className="pl-8" />
          </div>
          <form className="relative" onSubmit={e => { e.preventDefault(); applyRange(); }}>
            <Hash className="absolute left-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" />
            <Input value={range} onChange={e => setRange(e.target.value)} placeholder="Select 288-317 or 1-9" className="w-52 pl-8" />
          </form>
          <Tip content="Click a checkbox to select · Shift+click for a range · Ctrl+A selects all shown · Esc clears">
            <span className="hidden cursor-help text-xs text-muted-foreground lg:inline">Shift+click = range</span>
          </Tip>
        </div>
        <div className="flex gap-1.5 overflow-x-auto pb-0.5 scrollbar-thin">
          {FILTERS.map(f => (
            <button key={f.k} title={f.tip} onClick={() => setFilter(f.k)} className={cn("shrink-0 rounded-full border px-3 py-1 text-xs transition-colors",
              filter === f.k ? "border-primary bg-primary/15 font-medium text-foreground" : "text-muted-foreground hover:bg-accent hover:text-foreground",
              f.k === "problems" && counts[f.k] > 0 && filter !== f.k && "border-destructive/50 text-destructive",
              f.k !== "all" && counts[f.k] === 0 && filter !== f.k && "hidden")}>
              {f.label} <span className="tabular opacity-70">{counts[f.k]}</span>
            </button>
          ))}
        </div>
      </div>

      {/* ---------------------------------------------------------------- list */}
      <div className="mt-2 overflow-hidden rounded-2xl border bg-card shadow-sm">
        {visible.length ? (
          <>
            <div className="flex items-center gap-3 border-b bg-secondary/30 px-3 py-2 text-xs text-muted-foreground">
              <input type="checkbox" aria-label="Select all shown" className="size-4 accent-[var(--color-primary)]"
                checked={visible.length > 0 && visible.every(v => sel.has(v.id))}
                onChange={e => setSel(e.target.checked ? new Set([...sel, ...visible.map(v => v.id)]) : new Set([...sel].filter(x => !visible.some(v => v.id === x))))} />
              <span>{visible.length} chapter{visible.length === 1 ? "" : "s"}{filter !== "all" || q ? " shown" : ""}</span>
              {!canDrag && filter === "all" && !q && <span className="ml-auto">Clear the selection to reorder by dragging</span>}
            </div>
            {visMerged.length > 0 && <>
              {visSingle.length > 0 && <GroupHead icon={<Combine className="size-3.5" />} label="Merged videos" n={visMerged.length} />}
              <div className="divide-y border-b">{visMerged.map(c => <ChapterRow key={c.id} c={c} n={rows.indexOf(c) + 1} drag={false}
                selected={sel.has(c.id)} onPick={e => pick(c, e)} parts={partsOf(c, rows).length} onParts={() => selectParts([c])} />)}</div>
            </>}
            {visSingle.length > 0 && <>
              {visMerged.length > 0 && <GroupHead label="Chapters" n={visSingle.length} />}
              <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd}>
                <SortableContext items={visSingle.map(r => r.id)} strategy={verticalListSortingStrategy}>
                  <div className="divide-y">{visSingle.map(c => <ChapterRow key={c.id} c={c} n={rows.indexOf(c) + 1} drag={canDrag}
                    selected={sel.has(c.id)} onPick={e => pick(c, e)} merged={ctx.parts.has(c.id)} dup={ctx.dups.has(c.id)} />)}</div>
                </SortableContext>
              </DndContext>
            </>}
          </>
        ) : rows.length ? (
          <div className="p-10 text-center text-sm text-muted-foreground">No chapters match. <button className="text-primary underline" onClick={() => { setFilter("all"); setQ(""); }}>Show all</button></div>
        ) : (
          <div className="p-6">
            <Empty icon={<BookPlus />} title="No chapters yet">
              Paste one chapter or many at once. “Chapter …” headings become titles, and the text is cleaned before narration.
              <div className="mt-4 flex justify-center gap-2">
                <AddChaptersButton bookId={b.id} label="Paste chapters" />
                <Button size="sm" variant="outline" onClick={() => fileInput.current?.click()}><FileUp />Upload files</Button>
              </div>
            </Empty>
          </div>
        )}
      </div>

      {/* ---------------------------------------------------------------- selection bar */}
      {sel.size > 0 && (
        <div className="fixed inset-x-0 bottom-24 z-30 flex justify-center px-4">
          <div className="flex max-w-full flex-wrap items-center gap-2 rounded-2xl border bg-popover/95 px-3 py-2 shadow-2xl backdrop-blur">
            <span className="px-1 text-sm"><b className="tabular">{sel.size}</b> selected <span className="text-muted-foreground tabular">· {fmtLong(selSeconds)}</span></span>
            <div className="mx-1 h-6 w-px bg-border" />
            <Button size="sm" variant="ghost" onClick={() => genSel.mutate()} disabled={!selected.some(c => !["queued", "generating", "done"].includes(c.status))}><Play />Generate</Button>
            <Button size="sm" variant="ghost" disabled={sel.size < 2} onClick={() => setDlg("merge")}><Combine />Merge</Button>
            <Button size="sm" variant="outline" disabled={sel.size < 2} onClick={() => setDlg("merge-upload")}><Combine />Merge &amp; upload</Button>
            <Button size="sm" onClick={() => setDlg("upload")}><Youtube />Upload{sel.size > 1 ? ` ${sel.size}` : ""}</Button>
            {selected.some(isMerged) && <Tip content="Select the separate chapters these merged videos were made from">
              <Button size="sm" variant="ghost" onClick={() => selectParts(selected.filter(isMerged))}><ListPlus />Select parts</Button></Tip>}
            <Button size="sm" variant="ghost" className="text-destructive hover:text-destructive" onClick={() => setDlg("delete-sel")}><Trash2 />Delete</Button>
            <Button size="icon-sm" variant="ghost" aria-label="Clear selection" onClick={() => setSel(new Set())}><X /></Button>
          </div>
        </div>
      )}

      {(dlg === "upload" || dlg === "merge-upload") && <UploadDialog bookId={b.id} chapters={selected}
        mode={dlg === "merge-upload" ? "merge" : "each"} onClose={() => { setDlg(null); setSel(new Set()); }} />}
      {dlg === "merge" && <MergeDialog bookId={b.id} chapters={selected} onClose={() => setDlg(null)} onDone={() => setSel(new Set())} />}
      {dlg === "delete-sel" && <DeleteDialog bookId={b.id} chapters={selected} rows={rows} onClose={() => setDlg(null)} onDone={() => setSel(new Set())} />}
      {dlg === "edit" && <BookDialog open onOpenChange={o => !o && setDlg(null)} book={b} />}
      <Confirm open={dlg === "delete"} onOpenChange={o => !o && setDlg(null)} title={`Delete “${b.title}”?`}
        body={`All ${b.chapters} chapters with their audio and videos are deleted. YouTube videos are not touched.`} action="Delete book"
        onConfirm={() => del.mutate(undefined, { onSuccess: () => nav("/library") })} />
    </div>
  );
}

const Pill = ({ k, v }: { k: string; v: React.ReactNode }) => (
  <div className="rounded-xl bg-secondary/60 px-3 py-2"><div className="text-[11px] uppercase tracking-wide text-muted-foreground">{k}</div><div className="font-semibold tabular">{v}</div></div>
);

const STRIPE: Record<string, string> = { done: "bg-success", generating: "bg-primary", queued: "bg-warning", paused: "bg-info", failed: "bg-destructive", cancelled: "bg-muted-foreground/40", draft: "bg-transparent" };

const GroupHead = ({ icon, label, n }: { icon?: React.ReactNode; label: string; n: number }) => (
  <div className="flex items-center gap-1.5 border-b bg-secondary/20 px-4 py-1.5 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{icon}{label}<span className="tabular opacity-70">{n}</span></div>
);

function ChapterRow({ c, n, selected, onPick, drag, parts, onParts, merged, dup }: { c: Chapter; n: number; selected: boolean; drag: boolean;
  onPick: (e: { shiftKey: boolean; ctrlKey: boolean; metaKey: boolean }) => void; parts?: number; onParts?: () => void; merged?: boolean; dup?: boolean }) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id: c.id, disabled: !drag });
  const audio = c.master_seconds || c.audio_seconds;
  return (
    <div ref={setNodeRef} style={{ transform: CSS.Transform.toString(transform), transition }}
      onClick={e => { if (e.ctrlKey || e.metaKey || e.shiftKey) { e.preventDefault(); onPick(e); } }}
      className={cn("group relative flex items-center gap-3 py-2.5 pl-4 pr-3 transition-colors hover:bg-accent/40",
        isDragging && "z-10 bg-accent shadow-lg", selected && "bg-primary/10 hover:bg-primary/15")}>
      <span className={cn("absolute inset-y-0 left-0 w-1", STRIPE[c.status])} />
      <input type="checkbox" checked={selected} aria-label={`Select ${c.title}`} className="size-4 shrink-0 cursor-pointer accent-[var(--color-primary)]"
        onClick={e => { e.stopPropagation(); onPick(e); }} onChange={() => {}} />
      {drag ? <button className="cursor-grab text-muted-foreground/40 hover:text-foreground touch-none" aria-label="Drag to reorder" {...attributes} {...listeners}><GripVertical className="size-4" /></button> : null}
      <span className="w-8 shrink-0 text-right text-xs text-muted-foreground tabular">{n}</span>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-1.5">
          <Link to={`/chapters/${c.id}`} className="truncate font-medium hover:text-primary" onClick={e => (e.ctrlKey || e.metaKey || e.shiftKey) && e.preventDefault()}>{c.title}</Link>
          <StatusBadge ch={c} />
          {isMerged(c) && <span className="rounded-full bg-primary/15 px-2 py-0.5 text-[11px] font-medium text-primary"><Combine className="mr-0.5 inline size-3" />{c.markers!.length} chapters</span>}
          {isMerged(c) && !!parts && <button onClick={onParts} className="rounded-full border px-2 py-0.5 text-[11px] text-muted-foreground hover:border-primary hover:text-foreground">
            {parts} separate part{parts === 1 ? "" : "s"} still here · select</button>}
          {merged && <span className="rounded-full bg-secondary px-2 py-0.5 text-[11px] text-muted-foreground">in a merged video</span>}
          {dup && <span className="rounded-full bg-warning/15 px-2 py-0.5 text-[11px] text-warning">duplicate</span>}
          {(c.master_status === "running" || (c.master_status === "pending" && c.status === "done")) && <TaskBadge kind="master" status={c.master_status} progress={c.master_progress} />}
          <TaskBadge kind="video" status={c.video_status} progress={c.video_progress} />
          <TaskBadge kind="youtube" status={c.yt_status} progress={c.yt_progress} />
          <YtLiveBadge ch={c} />
        </div>
        <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs text-muted-foreground tabular">
          {c.status === "done" || c.seg_done > 0
            ? <span><Clock3 className="mr-0.5 inline size-3" />{fmtDur(audio)}{c.status !== "done" && c.seg_total ? ` of ~${fmtDur(c.estimated_seconds)}` : ""}</span>
            : <span>~{fmtDur(c.estimated_seconds)}</span>}
          {c.gen_seconds > 0 && <span><Cpu className="mr-0.5 inline size-3" />{fmtLong(c.gen_seconds)} · {(c.audio_seconds / c.gen_seconds).toFixed(1)}×</span>}
          {c.finished_at && c.status === "done" && <span>{fmtAgo(c.finished_at)}</span>}
          {c.error && <span className="truncate text-destructive">{c.error}</span>}
        </div>
        <ProgressLine ch={c} className="mt-1.5 max-w-md" />
      </div>
      <div className="opacity-70 transition-opacity group-hover:opacity-100"><ChapterControls ch={c} compact /></div>
    </div>
  );
}

function PlaylistRow({ b }: { b: Book }) {
  const { data: s } = useStatus();
  const [privacy, setPrivacy] = useState<string>(b.yt_playlist_privacy || "public");
  const create = useAction(() => api(`/api/books/${b.id}/playlist`, { method: "POST", json: { privacy } }), "Playlist created on YouTube");
  const setPriv = useAction((p: string) => api(`/api/books/${b.id}`, { method: "PATCH", json: { yt_playlist_privacy: p } }));
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-full border px-3 py-1">
      <Youtube className="size-3.5 text-red-500" /><span>Playlist</span>
      {b.yt_playlist_id
        ? <a className="text-primary underline" target="_blank" rel="noreferrer" href={`https://www.youtube.com/playlist?list=${b.yt_playlist_id}`}>open playlist</a>
        : <span className="text-xs text-muted-foreground">made on first upload</span>}
      {!b.yt_playlist_id && <>
        <Select value={privacy} onValueChange={x => { setPrivacy(x); setPriv.mutate(x); }} className="h-8 w-32"
          options={[{ value: "public", label: "Public" }, { value: "unlisted", label: "Unlisted" }, { value: "private", label: "Private" }]} />
        <Button size="sm" variant="outline" disabled={!s?.youtube_connected || create.isPending} onClick={() => create.mutate()}><ListVideo />Create playlist</Button>
        {!s?.youtube_connected && <Link to="/settings" className="text-xs underline text-muted-foreground">connect YouTube</Link>}
      </>}
    </div>
  );
}

const Meta = ({ k, v }: { k: string; v: React.ReactNode }) => <div><span className="text-muted-foreground">{k}: </span>{v}</div>;

function MergeDialog({ bookId, chapters, onClose, onDone }: { bookId: string; chapters: Chapter[]; onClose: () => void; onDone: () => void }) {
  const nav = useNavigate();
  const nums = chapters.map(c => c.title.match(/\d+/)?.[0]);
  const [title, setTitle] = useState(nums.every(Boolean) ? `Chapters ${nums[0]}–${nums[nums.length - 1]}` : "");
  const [del, setDel] = useState(false);
  const allDone = chapters.every(c => c.status === "done" && !c.stale);
  const sameVoice = chapters.every(c => c.speaker === chapters[0].speaker && c.language === chapters[0].language);
  const total = chapters.reduce((a, c) => a + (c.status === "done" ? (c.audio_seconds || 0) : c.estimated_seconds), 0);
  const merge = useAction(() => api(`/api/books/${bookId}/merge`, { method: "POST", json: { ids: chapters.map(c => c.id), title, delete_sources: del } }), "Chapters merged");
  return (
    <Dialog open onOpenChange={o => !o && onClose()}>
      <DialogContent className="w-[min(94vw,560px)]">
        <DialogHeader><DialogTitle>Merge {chapters.length} chapters</DialogTitle>
          <DialogDescription>One chapter, one audio file, one video, with YouTube timestamps for each part.</DialogDescription></DialogHeader>
        <Label>Title<Input value={title} onChange={e => setTitle(e.target.value)} placeholder="Chapters 285–288" /></Label>
        <ol className="max-h-44 divide-y overflow-y-auto rounded-lg border text-sm scrollbar-thin">
          {chapters.map((c, i) => <li key={c.id} className="flex justify-between gap-3 px-3 py-1.5"><span className="truncate">{i + 1}. {c.title}</span>
            <span className="shrink-0 text-xs text-muted-foreground tabular">{c.status === "done" ? fmtDur(c.audio_seconds) : `~${fmtDur(c.estimated_seconds)}`}</span></li>)}
        </ol>
        <div className={`rounded-lg px-3 py-2 text-sm ${allDone && sameVoice ? "bg-success/10 text-success" : "bg-info/10 text-info"}`}>
          {allDone && sameVoice ? `All parts are generated: the audio is reused (${fmtDur(total)}), nothing is generated again.`
            : `Some parts have no finished audio${sameVoice ? "" : " or use different voices"}: the merged chapter is saved and you generate it once (~${fmtDur(total)}).`}
        </div>
        <label className="flex cursor-pointer items-center gap-2 text-sm"><Switch checked={del} onCheckedChange={setDel} />Delete the separate chapters afterwards</label>
        <DialogFooter><Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button disabled={merge.isPending} onClick={() => merge.mutate(undefined, { onSuccess: (r: any) => { onDone(); onClose(); nav(`/chapters/${r.id}`); } })}><Combine />Merge</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function DeleteDialog({ bookId, chapters, rows, onClose, onDone }: { bookId: string; chapters: Chapter[]; rows: Chapter[]; onClose: () => void; onDone: () => void }) {
  const merged = chapters.filter(isMerged);
  const extra = useMemo(() => {
    const picked = new Set(chapters.map(c => c.id));
    const out = new Map<string, Chapter>();
    merged.forEach(m => partsOf(m, rows).forEach(p => { if (!picked.has(p.id)) out.set(p.id, p); }));
    return [...out.values()];
  }, [chapters, rows]);
  const [withParts, setWithParts] = useState(false);
  const all = withParts ? [...chapters, ...extra] : chapters;
  const busy = all.filter(c => c.status === "generating").length;
  const onYt = all.filter(onYouTube).length;
  const del = useAction(() => api(`/api/books/${bookId}/delete-chapters`, { method: "POST", json: { ids: all.map(c => c.id) } }),
    (r: any) => `Deleted ${r.deleted} chapter(s)` + (r.skipped?.length ? ` · ${r.skipped.length} skipped (generating)` : ""));
  return (
    <Dialog open onOpenChange={o => !o && onClose()}>
      <DialogContent className="w-[min(94vw,520px)]">
        <DialogHeader><DialogTitle>Delete {all.length} chapter{all.length === 1 ? "" : "s"}?</DialogTitle>
          <DialogDescription>Their text, audio and videos are removed from Narrator Studio. This can’t be undone.</DialogDescription></DialogHeader>
        <ol className="max-h-48 divide-y overflow-y-auto rounded-lg border text-sm scrollbar-thin">
          {all.map(c => <li key={c.id} className="flex justify-between gap-3 px-3 py-1.5"><span className="truncate">{isMerged(c) && <Combine className="mr-1 inline size-3.5 text-primary" />}{c.title}</span>
            <span className="shrink-0 text-xs text-muted-foreground">{c.status === "done" ? fmtDur(c.master_seconds || c.audio_seconds) : c.status}</span></li>)}
        </ol>
        {extra.length > 0 && <label className="flex cursor-pointer items-center gap-2 text-sm"><Switch checked={withParts} onCheckedChange={setWithParts} />
          Also delete the {extra.length} separate chapter{extra.length === 1 ? "" : "s"} inside the selected merged video{merged.length > 1 ? "s" : ""}</label>}
        {merged.length > 0 && !withParts && <p className="text-xs text-muted-foreground">Tip: to keep a merged video and only remove its separate chapters, use “Select parts” instead.</p>}
        {(onYt > 0 || busy > 0) && <div className="rounded-lg bg-warning/10 px-3 py-2 text-sm text-warning">
          {onYt > 0 && <div>{onYt} of these {onYt === 1 ? "is" : "are"} on YouTube: the YouTube video{onYt === 1 ? "" : "s"} stay online.</div>}
          {busy > 0 && <div>{busy} {busy === 1 ? "is" : "are"} generating right now and will be skipped.</div>}
        </div>}
        <DialogFooter><Button variant="outline" onClick={onClose}>Cancel</Button>
          <Button variant="destructive" disabled={del.isPending} onClick={() => del.mutate(undefined, { onSuccess: () => { onDone(); onClose(); } })}><Trash2 />Delete {all.length}</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
