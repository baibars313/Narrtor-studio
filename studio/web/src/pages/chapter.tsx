import { Youtube } from "@/components/icons";
import * as React from "react";
import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { AlertTriangle, ArrowLeft, ChevronLeft, ChevronRight, Clapperboard, Copy, Download, ExternalLink, FileText, Headphones,
  History, ImagePlus, Link2, Loader2, Pause, Pencil, Play, Radio, RefreshCw, RotateCcw, Save, Sparkles, Undo2, Upload, BookOpen, CheckCircle2, Search } from "lucide-react";
import { toast } from "sonner";
import { useQuery } from "@tanstack/react-query";
import { api, upload, useAction, type Research, type YTSuggestion, useChapter, useEvents, useSegments, useStatus, useVoices, useYT, type Chapter } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Textarea } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Empty, Slider, Switch, Tip } from "@/components/ui/misc";
import { Progress } from "@/components/ui/progress";
import { ChapterControls, ProgressLine, StatusBadge, TaskBadge } from "@/components/common";
import { usePlayer, Visualizer } from "@/components/player";
import { UploadDialog } from "@/components/upload-dialog";
import { cn, fmtAgo, fmtDate, fmtDur, fmtLong, fmtNum } from "@/lib/utils";

export default function ChapterPage() {
  const { id } = useParams();
  const { data: c, isLoading } = useChapter(id);
  const [tab, setTab] = useState<string>("");
  useEffect(() => { if (c && !tab) setTab(c.seg_done || c.status === "generating" ? "listen" : "script"); }, [c, tab]);
  useEffect(() => setTab(""), [id]);
  if (isLoading) return <div className="text-muted-foreground">Loading…</div>;
  if (!c) return <Empty title="Chapter not found"><Link to="/library" className="underline">Back to library</Link></Empty>;

  return (
    <>
      <div className="mb-4 flex items-center justify-between">
        <Link to={`/books/${c.book_id}`} className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"><ArrowLeft className="size-4" />{c.book?.title}</Link>
        <div className="flex gap-1">
          <Button asChild variant="ghost" size="sm" disabled={!c.prev_id}>{c.prev_id ? <Link to={`/chapters/${c.prev_id}`}><ChevronLeft />Prev</Link> : <span><ChevronLeft />Prev</span>}</Button>
          <Button asChild variant="ghost" size="sm" disabled={!c.next_id}>{c.next_id ? <Link to={`/chapters/${c.next_id}`}>Next<ChevronRight /></Link> : <span>Next<ChevronRight /></span>}</Button>
        </div>
      </div>
      <div className="mb-5 flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2"><h1 className="text-2xl font-semibold tracking-tight">{c.title}</h1><StatusBadge ch={c} /></div>
          <div className="mt-1 flex flex-wrap gap-x-4 text-sm text-muted-foreground tabular">
            <span>{c.speaker} · {c.language}</span><span>{fmtNum(c.chars)} chars</span>
            <span>{c.status === "done" ? fmtDur(c.master_seconds || c.audio_seconds) : `~${fmtDur(c.estimated_seconds)} est.`}</span>
            {c.gen_seconds > 0 && <span>made in {fmtLong(c.gen_seconds)} ({(c.audio_seconds / c.gen_seconds).toFixed(1)}× realtime)</span>}
          </div>
          {c.error && <div className="mt-2 flex items-center gap-1.5 text-sm text-destructive"><AlertTriangle className="size-4" />{c.error}</div>}
        </div>
        <ChapterControls ch={c} />
      </div>
      <ProgressLine ch={c} className="mb-5" />

      <Tabs value={tab} onValueChange={setTab}>
        <TabsList>
          <TabsTrigger value="listen"><Headphones />Listen</TabsTrigger>
          <TabsTrigger value="script"><FileText />Text & voice</TabsTrigger>
          <TabsTrigger value="video"><Clapperboard />Video</TabsTrigger>
          <TabsTrigger value="youtube"><Youtube />YouTube</TabsTrigger>
          <TabsTrigger value="history"><History />History</TabsTrigger>
        </TabsList>
        <TabsContent value="listen"><ListenTab c={c} /></TabsContent>
        <TabsContent value="script"><ScriptTab key={c.id} c={c} /></TabsContent>
        <TabsContent value="video"><VideoTab key={c.id} c={c} /></TabsContent>
        <TabsContent value="youtube"><YouTubeTab key={c.id} c={c} /></TabsContent>
        <TabsContent value="history"><HistoryTab c={c} /></TabsContent>
      </Tabs>
    </>
  );
}

// ================================================================ listen
function ListenTab({ c }: { c: Chapter }) {
  const p = usePlayer();
  const { data: segs = [] } = useSegments(c.id);
  const regen = useAction((idx: number) => api(`/api/chapters/${c.id}/segments/${idx}/regenerate`, { method: "POST" }), "Segment queued for re-generation");
  const active = p.chapterId === c.id;
  const done = segs.filter(s => s.status === "done").length;
  const listRef = useRef<HTMLDivElement>(null);
  const curIdx = active ? (p.live ? p.segIdx : segs.findIndex(s => s.start + (s.duration || 0) > p.time)) : -1;
  useEffect(() => {
    if (curIdx < 0) return;
    listRef.current?.querySelector(`[data-idx="${curIdx}"]`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [curIdx]);

  if (!segs.length) return <Empty icon={<Headphones />} title="No audio yet">Generate this chapter to listen. Playback can start while it is still generating.</Empty>;
  const speedNote = !c.has_master && c.speed !== 1;
  return (
    <div className="grid gap-6 lg:grid-cols-5">
      <Card className="overflow-hidden lg:col-span-2">
        <div className="relative">
          <img src={`/api/chapters/${c.id}/artwork?t=${Math.round(c.updated_at)}`} className="aspect-video w-full object-cover" alt="" />
          <div className="absolute inset-x-0 bottom-0 h-28 bg-gradient-to-t from-black/80 to-transparent" />
          <Visualizer className="absolute inset-x-0 bottom-0 h-24" bars={56} />
        </div>
        <CardContent className="space-y-4">
          <div className="flex items-center gap-3">
            <Button size="lg" className="rounded-full" disabled={!c.has_master && !c.streamable && !done} onClick={() => active ? p.toggle() : p.play(c.id)}>
              {active && p.playing ? <Pause /> : <Play />}{active && p.playing ? "Pause" : c.has_master ? "Play" : <>Listen live</>}
            </Button>
            {!c.has_master && c.status === "generating" && <span className="flex items-center gap-1.5 text-sm text-primary"><Radio className="size-4 animate-pulse-dot" />streaming while it generates</span>}
            {c.master_status === "running" || c.master_status === "pending" ? <span className="flex items-center gap-1.5 text-sm text-muted-foreground"><Loader2 className="size-4 animate-spin" />{c.master_status === "running" ? `mastering ${Math.round((c.master_progress || 0) * 100)}%` : "waiting to master…"}</span> : null}
          </div>
          {active && (
            <div className="space-y-1">
              <Slider value={[p.time]} max={Math.max(1, p.duration)} step={0.5} onValueCommit={([v]) => p.seek(v)} />
              <div className="flex justify-between text-xs text-muted-foreground tabular"><span>{fmtDur(p.time)}</span><span>{fmtDur(p.duration)}</span></div>
            </div>
          )}
          <div className="grid grid-cols-3 gap-3 text-center text-sm">
            <div className="rounded-lg bg-secondary/60 p-2"><div className="text-xs text-muted-foreground">Segments</div><div className="font-semibold tabular">{done}/{segs.length}</div></div>
            <div className="rounded-lg bg-secondary/60 p-2"><div className="text-xs text-muted-foreground">Length</div><div className="font-semibold tabular">{fmtDur(c.master_seconds || c.audio_seconds)}</div></div>
            <div className="rounded-lg bg-secondary/60 p-2"><div className="text-xs text-muted-foreground">Mastered</div><div className="font-semibold">{c.has_master ? "-16 LUFS" : "not yet"}</div></div>
          </div>
          {c.has_master && (
            <div className="flex flex-wrap gap-2">
              <Button asChild variant="outline" size="sm"><a href={`/api/chapters/${c.id}/audio?format=mp3&download=true`}><Download />MP3</a></Button>
              <Button asChild variant="outline" size="sm"><a href={`/api/chapters/${c.id}/audio?format=flac&download=true`}><Download />FLAC (lossless)</a></Button>
              <ShareToggle c={c} />
            </div>
          )}
          {speedNote && <p className="text-xs text-muted-foreground">Output speed {c.speed}× is applied when the chapter is mastered.</p>}
        </CardContent>
      </Card>

      <Card className="lg:col-span-3">
        <CardHeader><CardTitle>Segments</CardTitle><CardDescription>Click a segment to jump there. Re-generate any segment that doesn't sound right; the rest stays untouched.</CardDescription></CardHeader>
        <CardContent>
          <div ref={listRef} className="max-h-[520px] space-y-1 overflow-y-auto pr-1 scrollbar-thin">
            {segs.map(s => (
              <div key={s.idx} data-idx={s.idx}
                className={cn("group flex items-start gap-3 rounded-lg px-2.5 py-2 text-sm transition-colors",
                  s.idx === curIdx ? "bg-primary/12 ring-1 ring-primary/40" : "hover:bg-accent", s.status !== "done" && "opacity-55")}>
                <button className="mt-0.5 w-12 shrink-0 cursor-pointer text-left text-xs text-muted-foreground tabular hover:text-foreground disabled:cursor-default"
                  disabled={s.status !== "done"} onClick={() => active ? p.seek(s.start + 0.01) : p.play(c.id, s.start + 0.01)}>
                  {s.status === "done" ? fmtDur(s.start) : s.idx + 1 === done + 1 && c.status === "generating" ? <Loader2 className="size-3.5 animate-spin" /> : "…"}
                </button>
                <div className={cn("min-w-0 flex-1 leading-relaxed", s.status === "done" && "cursor-pointer")}
                  onClick={() => s.status === "done" && (active ? p.seek(s.start + 0.01) : p.play(c.id, s.start + 0.01))}>{s.text}</div>
                <span className="w-10 shrink-0 text-right text-xs text-muted-foreground tabular">{s.duration ? `${s.duration.toFixed(1)}s` : ""}</span>
                <Tip content="Re-generate this segment">
                  <Button variant="ghost" size="icon-sm" className="opacity-0 group-hover:opacity-100" disabled={c.status === "generating" || s.status !== "done"} onClick={() => regen.mutate(s.idx)}><RotateCcw /></Button>
                </Tip>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}

function ShareToggle({ c }: { c: Chapter }) {
  const share = useAction((on: boolean) => api(`/api/chapters/${c.id}/share?enable=${on}`, { method: "POST" }));
  const url = c.share_token ? `${location.origin}/listen/${c.share_token}` : "";
  return (
    <div className="flex items-center gap-2 text-sm">
      <Link2 className="size-4 text-muted-foreground" />Public link<Switch checked={!!c.share_token} onCheckedChange={on => share.mutate(on)} />
      {url && <Button size="sm" variant="ghost" onClick={() => { navigator.clipboard.writeText(url); toast.success("Link copied"); }}><Copy />Copy</Button>}
    </div>
  );
}

// ================================================================ script
function ScriptTab({ c }: { c: Chapter }) {
  const { data: v } = useVoices();
  const [f, setF] = useState(() => pick(c));
  const [base, setBase] = useState(() => pick(c));
  const [split, setSplit] = useState<{ count: number; estimated_seconds: number } | null>(null);
  const [mode, setMode] = useState<"read" | "edit" | "original">("read");
  const set = (k: string, val: any) => setF(p => ({ ...p, [k]: val }));
  const dirty = JSON.stringify(f) !== JSON.stringify(base);
  // server-side changes (AI cleanup finishing, edits elsewhere) flow in unless you have unsaved edits
  useEffect(() => {
    const next = pick(c);
    if (!dirty) setF(next);
    setBase(next);
  }, [c.updated_at]); // eslint-disable-line react-hooks/exhaustive-deps
  const cleaning = c.clean_status === "pending" || c.clean_status === "running";
  const reclean = useAction(() => api(`/api/chapters/${c.id}/clean`, { method: "POST" }), "Cleaning with AI…");
  const revert = useAction(() => api(`/api/chapters/${c.id}/revert`, { method: "POST" }), "Using the original text");
  const save = useAction(() => api(`/api/chapters/${c.id}`, { method: "PATCH", json: { ...f, seed: f.seed ?? undefined, clear_seed: f.seed == null } }), "Saved");
  const saveGen = useAction(async () => { await save.mutateAsync(); return api(`/api/chapters/${c.id}/generate`, { method: "POST" }); }, "Saved and queued");
  const locked = c.status === "generating";
  const stream = !!useStatus().data?.stream;

  useEffect(() => {
    const t = setTimeout(() => f.text.trim() ? api("/api/split", { method: "POST", json: { text: f.text, chunk_chars: f.chunk_chars } }).then(setSplit).catch(() => {}) : setSplit(null), 400);
    return () => clearTimeout(t);
  }, [f.text, f.chunk_chars]);

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <Card className="lg:col-span-2">
        <CardContent className="space-y-3">
          <Label>Title<Input value={f.title} onChange={e => set("title", e.target.value)} /></Label>
          <Label>Description<Textarea rows={2} value={f.description} onChange={e => set("description", e.target.value)} placeholder="Shown on the public page; default for the YouTube description" /></Label>
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-medium">Text</span>
              <div className="inline-flex rounded-md border p-0.5 text-xs">
                {([["read", <><BookOpen />Read</>], ["edit", <><Pencil />Edit</>], ...(c.has_original ? [["original", <><FileText />Original</>]] : [])] as [string, React.ReactNode][]).map(([k, l]) => (
                  <button key={k} onClick={() => setMode(k as any)} className={cn("flex items-center gap-1 rounded px-2 py-1 [&_svg]:size-3.5", mode === k ? "bg-secondary font-medium text-foreground" : "text-muted-foreground hover:text-foreground")}>{l}</button>
                ))}
              </div>
              <span className="ml-auto text-xs text-muted-foreground tabular">{fmtNum(f.text.length)} chars{split ? ` · ${split.count} segments · ~${fmtDur(split.estimated_seconds)}` : ""}</span>
            </div>
            {cleaning && <div className="flex items-center gap-2 rounded-lg bg-info/10 px-3 py-2 text-sm text-info"><Loader2 className="size-4 animate-spin" />
              AI is cleaning this chapter (usually under 15 s).{c.status === "queued" ? " Generation starts right after." : ""}</div>}
            {c.clean_status === "failed" && <div className="rounded-lg bg-warning/10 px-3 py-2 text-sm text-warning">AI cleanup failed: {c.clean_error}. The basic cleanup is used.</div>}
            {mode === "read" && <ReadView text={f.text} />}
            {mode === "original" && <ReadView text={c.original_text || ""} muted />}
            {mode === "edit" && <Textarea autoFocus className="min-h-[460px] font-[450] leading-relaxed" value={f.text} disabled={locked || cleaning} onChange={e => set("text", e.target.value)} />}
            <div className="flex flex-wrap items-center gap-2">
              {(c.has_original || c.clean_status !== "none") && !cleaning && <Button size="sm" variant="ghost" disabled={locked} onClick={() => reclean.mutate()}><Sparkles />Clean again with AI</Button>}
              {c.clean_status === "none" && !c.has_original && <Button size="sm" variant="ghost" disabled={locked || !f.text.trim()} onClick={() => reclean.mutate()}><Sparkles />Clean with AI</Button>}
              {c.has_original && <Button size="sm" variant="ghost" disabled={locked || cleaning} onClick={() => revert.mutate()}><Undo2 />Use original text</Button>}
              {locked && <p className="text-xs text-warning">Pause or stop generation to edit the text.</p>}
            </div>
          </div>
        </CardContent>
      </Card>
      <div className="space-y-6">
        <Card>
          <CardHeader><CardTitle>Voice</CardTitle><CardDescription>Changing these marks generated audio as outdated.</CardDescription></CardHeader>
          <CardContent className="space-y-3">
            <div className="grid grid-cols-2 gap-3">
              <Label>Voice<Select disabled={locked} value={f.speaker} onValueChange={x => set("speaker", x)} options={v?.speakers || [f.speaker]} /></Label>
              <Label>Language<Select disabled={locked} value={f.language} onValueChange={x => set("language", x)} options={v?.languages || [f.language]} /></Label>
            </div>
            <Label>Narration style<Input disabled={locked} value={f.instruct} onChange={e => set("instruct", e.target.value)} placeholder="e.g. Tense, whispering" /></Label>
            <Label><span className="flex justify-between">Expressiveness (temperature)<span className="tabular">{f.temperature.toFixed(2)}</span></span>
              <Slider disabled={locked} value={[f.temperature]} min={0.5} max={1.2} step={0.05} onValueChange={([x]) => set("temperature", x)} /></Label>
            <div className="grid grid-cols-2 gap-3">
              <Label>Segment size<Input disabled={locked} type="number" min={80} max={600} step={10} value={f.chunk_chars} onChange={e => set("chunk_chars", +e.target.value || 280)} /></Label>
              <Label title={stream ? "Not used by the continuous-stream engine: sentences from several chapters share the GPU, so every take is random" : undefined}>Seed{stream ? " (not used)" : ""}<Input disabled={locked || stream} type="number" placeholder="random" value={f.seed ?? ""} onChange={e => set("seed", e.target.value === "" ? null : +e.target.value)} /></Label>
            </div>
          </CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle>Output</CardTitle><CardDescription>Applied when mastering. Pitch is preserved.</CardDescription></CardHeader>
          <CardContent>
            <Label><span className="flex justify-between">Narration speed<span className="tabular">{f.speed.toFixed(2)}×</span></span>
              <Slider value={[f.speed]} min={0.7} max={1.5} step={0.05} onValueChange={([x]) => set("speed", x)} /></Label>
          </CardContent>
        </Card>
        <div className="flex gap-2">
          <Button className="flex-1" disabled={!dirty || save.isPending} onClick={() => save.mutate()}><Save />Save</Button>
          <Button className="flex-1" variant="outline" disabled={locked || saveGen.isPending || !f.text.trim()} onClick={() => saveGen.mutate()}><RefreshCw />Save & generate</Button>
        </div>
      </div>
    </div>
  );
}
function ReadView({ text, muted }: { text: string; muted?: boolean }) {
  const paras = text.split(/\n\s*\n|\n/).map(p => p.trim()).filter(Boolean);
  return (
    <div className={cn("max-h-[560px] overflow-y-auto rounded-lg border bg-background/40 px-6 py-5 scrollbar-thin", muted && "opacity-80")}>
      <div className="mx-auto max-w-[68ch] space-y-4 font-serif text-[15.5px] leading-[1.75]">
        {paras.length ? paras.map((p, i) => p === "* * *" ? <div key={i} className="text-center tracking-[0.6em] text-muted-foreground">***</div> : <p key={i}>{p}</p>)
          : <p className="text-muted-foreground">No text.</p>}
      </div>
    </div>
  );
}

const pick = (c: Chapter) => ({ title: c.title, description: c.description, text: c.text || "", speaker: c.speaker, language: c.language,
  instruct: c.instruct, temperature: c.temperature, seed: c.seed, chunk_chars: c.chunk_chars, speed: c.speed });

// ================================================================= video
function VideoTab({ c }: { c: Chapter }) {
  const img = useRef<HTMLInputElement>(null);
  const setImg = useAction((f: File) => upload(`/api/chapters/${c.id}/image`, f), "Image updated");
  const rmImg = useAction(() => api(`/api/chapters/${c.id}/image`, { method: "DELETE" }), "Using book cover");
  const patch = useAction((j: any) => api(`/api/chapters/${c.id}`, { method: "PATCH", json: j }));
  const render = useAction(() => api(`/api/chapters/${c.id}/render`, { method: "POST" }), "Render queued");
  const busy = c.video_status === "queued" || c.video_status === "rendering";
  return (
    <div className="grid gap-6 lg:grid-cols-5">
      <Card className="lg:col-span-3 overflow-hidden">
        {c.video_status === "done"
          ? <video key={c.updated_at} controls preload="metadata" className="aspect-video w-full bg-black" src={`/api/chapters/${c.id}/video?t=${Math.round(c.updated_at)}`} poster={`/api/chapters/${c.id}/artwork`} />
          : <div className="relative">
              <img src={`/api/chapters/${c.id}/artwork?t=${Math.round(c.updated_at)}`} className="aspect-video w-full object-cover" alt="" />
              {busy && <div className="absolute inset-0 grid place-items-center bg-black/60 text-white"><div className="w-2/3 space-y-2 text-center text-sm">
                <Loader2 className="mx-auto size-6 animate-spin" />{c.video_status === "queued" ? (c.master_status === "running" ? `Mastering audio ${Math.round((c.master_progress || 0) * 100)}%…` : c.master_status !== "done" ? "Waiting for mastering…" : "Queued…") : `Rendering ${Math.round(c.video_progress * 100)}%`}
                <Progress value={c.video_progress * 100} /></div></div>}
            </div>}
        <CardContent className="flex flex-wrap items-center gap-2">
          <TaskBadge kind="video" status={c.video_status} progress={c.video_progress} />
          {c.video_error && <span className="text-sm text-destructive">{c.video_error.slice(0, 200)}</span>}
          <div className="ml-auto flex gap-2">
            {c.video_status === "done" && <Button asChild variant="outline" size="sm"><a href={`/api/chapters/${c.id}/video?download=true`}><Download />MP4</a></Button>}
            <Button size="sm" disabled={c.status !== "done" || busy} onClick={() => render.mutate()}><Clapperboard />{c.video_status === "done" ? "Re-render" : "Render video"}</Button>
          </div>
        </CardContent>
      </Card>
      <Card className="lg:col-span-2">
        <CardHeader><CardTitle>Artwork & style</CardTitle><CardDescription>1920×1080 MP4. Non-16:9 images get a blurred backdrop. No image → book cover → generated title card.</CardDescription></CardHeader>
        <CardContent className="space-y-4">
          <div className="flex gap-2">
            <Button variant="outline" size="sm" onClick={() => img.current?.click()}><ImagePlus />{c.has_image ? "Replace image" : "Upload image"}</Button>
            {c.has_image && <Button variant="ghost" size="sm" onClick={() => rmImg.mutate()}>Use book cover</Button>}
            <input ref={img} type="file" hidden accept="image/png,image/jpeg,image/webp" onChange={e => { const f = e.target.files?.[0]; if (f) setImg.mutate(f); e.target.value = ""; }} />
          </div>
          <Label>Style<Select value={c.video_style} onValueChange={x => patch.mutate({ video_style: x })}
            options={[{ value: "still", label: "Still image (fastest)" }, { value: "waveform", label: "Image + animated waveform" }]} /></Label>
          <label className="flex cursor-pointer items-center justify-between text-sm">Title & book name overlay<Switch checked={!!c.video_title_overlay} onCheckedChange={x => patch.mutate({ video_title_overlay: x })} /></label>
          {c.status !== "done" && <p className="text-xs text-muted-foreground">The video can be rendered once the audio is generated.</p>}
        </CardContent>
      </Card>
    </div>
  );
}

// =============================================================== youtube
const CATEGORIES = [{ value: "24", label: "Entertainment" }, { value: "22", label: "People & Blogs" }, { value: "27", label: "Education" },
  { value: "1", label: "Film & Animation" }, { value: "10", label: "Music" }, { value: "26", label: "Howto & Style" }, { value: "28", label: "Science & Technology" }];

function YouTubeTab({ c }: { c: Chapter }) {
  const { data: yt } = useYT();
  const [f, setF] = useState({
    yt_title: c.yt_title ?? `${c.title}${c.book ? ` | ${c.book.title}` : ""}`.slice(0, 100),
    yt_description: c.yt_description ?? (c.description || `${c.book?.title || ""}${c.book?.author ? ` by ${c.book.author}` : ""} — ${c.title}\n\nNarrated with AI text-to-speech.`),
    yt_tags: c.yt_tags ?? "audiobook, story", yt_privacy: c.yt_privacy, yt_publish_at: c.yt_publish_at ? c.yt_publish_at.slice(0, 16) : "",
    yt_category: c.yt_category, yt_made_for_kids: !!c.yt_made_for_kids, yt_synthetic: !!c.yt_synthetic, yt_playlist: !!c.yt_playlist,
  });
  const set = (k: string, v: any) => setF(p => ({ ...p, [k]: v }));
  const payload = () => ({ ...f, yt_publish_at: f.yt_publish_at ? new Date(f.yt_publish_at).toISOString() : "" });
  const save = useAction(() => api(`/api/chapters/${c.id}`, { method: "PATCH", json: payload() }), "Saved");
  const [uploadOpen, setUploadOpen] = useState(false);
  const [recap, setRecap] = useState(false);
  const write = useAction(() => api<YTSuggestion>(`/api/chapters/${c.id}/youtube/suggest?recap=${recap}`, { method: "POST" }), "Written by AI. Review it, then save or upload");
  const extra: Chapter["yt_extra"] = (write.data as any) ?? c.yt_extra;
  const fill = () => write.mutate(undefined, { onSuccess: (r: any) => setF(p => ({ ...p, yt_title: r.title, yt_description: r.description, yt_tags: r.tags })) });
  const addTag = (t: string) => setF(p => ({ ...p, yt_tags: p.yt_tags.split(",").map(x => x.trim()).filter(Boolean).includes(t) ? p.yt_tags : [p.yt_tags.trim().replace(/,$/, ""), t].filter(Boolean).join(", ") }));
  const refresh = useAction(() => api(`/api/chapters/${c.id}/youtube/refresh`, { method: "POST" }), (r: any) => `YouTube: ${r?.status?.uploadStatus || "?"}, ${r?.status?.privacyStatus || ""}`);
  const busy = ["queued", "uploading"].includes(c.yt_status);

  return (
    <div className="grid gap-6 lg:grid-cols-3">
      <Card className="lg:col-span-2">
        <CardHeader className="flex-row flex-wrap items-start justify-between gap-3">
          <div><CardTitle>Video details</CardTitle><CardDescription>Uploaded via the YouTube Data API to your connected channel. Left empty, the AI writes them at upload time.</CardDescription></div>
          <div className="flex items-center gap-2">
            <label className="flex cursor-pointer items-center gap-1.5 text-xs text-muted-foreground"><Switch checked={recap} onCheckedChange={setRecap} />Recap style</label>
            <Button size="sm" onClick={fill} disabled={write.isPending}>{write.isPending ? <Loader2 className="animate-spin" /> : <Sparkles />}Write with AI</Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          <Label><span className="flex justify-between">Title<span className="font-normal tabular">{f.yt_title.length}/100</span></span><Input maxLength={100} value={f.yt_title} onChange={e => set("yt_title", e.target.value)} /></Label>
          {!!extra?.title_options?.length && <div className="flex flex-wrap gap-1.5">
            <span className="text-xs text-muted-foreground">AI title options:</span>
            {extra.title_options.map((t, i) => <button key={i} onClick={() => set("yt_title", t)} className={cn("rounded-md border px-2 py-1 text-left text-xs hover:bg-accent", f.yt_title === t && "border-primary bg-primary/10")}>{t}</button>)}
          </div>}
          <Label><span className="flex justify-between">Description<span className="font-normal tabular">{f.yt_description.length}/5000</span></span><Textarea rows={12} value={f.yt_description} onChange={e => set("yt_description", e.target.value)} /></Label>
          <Label><span className="flex justify-between">Tags (comma separated)<span className={cn("font-normal tabular", f.yt_tags.length > 480 && "text-destructive")}>{f.yt_tags.length}/500</span></span>
            <Textarea rows={2} value={f.yt_tags} onChange={e => set("yt_tags", e.target.value)} /></Label>
          <div className="grid gap-3 sm:grid-cols-3">
            <Label>Visibility<Select value={f.yt_privacy} onValueChange={x => set("yt_privacy", x)} options={[{ value: "private", label: "Private" }, { value: "unlisted", label: "Unlisted" }, { value: "public", label: "Public" }]} /></Label>
            <Label>Category<Select value={f.yt_category} onValueChange={x => set("yt_category", x)} options={CATEGORIES} /></Label>
            <Label>Schedule publish (optional)<Input type="datetime-local" value={f.yt_publish_at} onChange={e => set("yt_publish_at", e.target.value)} /></Label>
          </div>
          <div className="grid gap-2 pt-1 text-sm sm:grid-cols-3">
            <label className="flex cursor-pointer items-center gap-2"><Switch checked={f.yt_playlist} onCheckedChange={x => set("yt_playlist", x)} />Add to book playlist</label>
            <label className="flex cursor-pointer items-center gap-2"><Switch checked={f.yt_synthetic} onCheckedChange={x => set("yt_synthetic", x)} />Disclose AI voice</label>
            <label className="flex cursor-pointer items-center gap-2"><Switch checked={f.yt_made_for_kids} onCheckedChange={x => set("yt_made_for_kids", x)} />Made for kids</label>
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button variant="outline" onClick={() => save.mutate()}><Save />Save details</Button>
            <Button disabled={busy || !c.chars} onClick={() => setUploadOpen(true)}><Upload />{c.yt_video_id ? "Upload again…" : "Upload…"}</Button>
          </div>
        </CardContent>
      </Card>
      <div className="space-y-6">
        <Card>
          <CardHeader><CardTitle>Status</CardTitle></CardHeader>
          <CardContent className="space-y-3 text-sm">
            {!yt?.connected && <div className="rounded-lg bg-warning/10 p-3 text-warning">YouTube is not connected. <Link to="/settings" className="underline">Connect in Settings</Link>.</div>}
            <div className="flex flex-wrap gap-2"><TaskBadge kind="video" status={c.video_status} progress={c.video_progress} /><TaskBadge kind="youtube" status={c.yt_status} progress={c.yt_progress} />
              {c.yt_status === "none" && <span className="text-muted-foreground">Not uploaded</span>}</div>
            <Pipeline c={c} />
            {c.yt_error && <div className="text-destructive">{c.yt_error}</div>}
            {c.yt_url && <div className="space-y-2">
              <a href={c.yt_url} target="_blank" rel="noreferrer" className="flex items-center gap-1.5 font-medium text-primary hover:underline"><ExternalLink className="size-4" />{c.yt_url}</a>
              <div className="text-xs text-muted-foreground">Uploaded {fmtDate(c.yt_uploaded_at)}</div>
              <Button size="sm" variant="outline" onClick={() => refresh.mutate()}><RefreshCw />Check processing status</Button>
            </div>}
          </CardContent>
        </Card>
        {extra && (extra.pinned_comment || extra.thumbnail_text) && <Card>
          <CardHeader><CardTitle>After uploading</CardTitle><CardDescription>Boosts engagement; pin the comment in YouTube Studio.</CardDescription></CardHeader>
          <CardContent className="space-y-3 text-sm">
            {extra.pinned_comment && <div><div className="mb-1 text-xs text-muted-foreground">Pinned comment</div>
              <div className="flex items-start gap-2 rounded-lg bg-secondary/60 p-2.5"><span className="flex-1">{extra.pinned_comment}</span>
                <Button size="icon-sm" variant="ghost" onClick={() => { navigator.clipboard.writeText(extra.pinned_comment!); toast.success("Copied"); }}><Copy /></Button></div></div>}
            {extra.thumbnail_text && <div><div className="mb-1 text-xs text-muted-foreground">Thumbnail (set automatically on upload; needs a phone-verified channel)</div>
              <img key={extra.thumbnail_text} src={`/api/chapters/${c.id}/thumbnail?t=${encodeURIComponent(extra.thumbnail_text)}`} className="w-full rounded-lg border" alt="thumbnail" /></div>}
          </CardContent>
        </Card>}
        <ResearchCard bookId={c.book_id} onTag={addTag} />
        <Card><CardContent className="space-y-2 text-xs text-muted-foreground">
          <p><b className="text-foreground">Good to know.</b> Default API quota allows about 6 uploads per day (each upload costs 1,600 of 10,000 units).</p>
          <p>Google locks uploads from <i>unverified</i> API projects to <b>private</b>. To publish publicly through the API, the project must pass YouTube's API audit; until then upload as private and switch visibility in YouTube Studio.</p>
          <p>Custom thumbnails need a verified channel (phone verification).</p>
        </CardContent></Card>
      </div>
      {uploadOpen && <UploadDialog chapters={[c]} bookId={c.book_id} details={{ title: f.yt_title, description: f.yt_description, tags: f.yt_tags }} onClose={() => setUploadOpen(false)} />}
    </div>
  );
}

function Pipeline({ c }: { c: Chapter }) {
  const steps: { label: string; state: "done" | "active" | "todo" | "failed"; pct?: number; note?: string }[] = [
    { label: "Audio generated", state: c.status === "done" ? "done" : c.status === "generating" ? "active" : c.status === "failed" ? "failed" : "todo",
      pct: c.seg_total ? c.seg_done / c.seg_total : undefined },
    { label: "Mastered", state: c.master_status === "done" ? "done" : c.master_status === "running" || c.master_status === "pending" ? "active" : c.master_status === "failed" ? "failed" : "todo" },
    { label: "Video rendered", state: c.video_status === "done" ? "done" : c.video_status === "rendering" || c.video_status === "queued" ? "active" : c.video_status === "failed" ? "failed" : "todo",
      pct: c.video_status === "rendering" ? c.video_progress : undefined },
    { label: "Uploaded to YouTube", state: c.yt_status === "done" ? "done" : c.yt_status === "uploading" || c.yt_status === "queued" ? "active" : c.yt_status === "failed" ? "failed" : "todo",
      pct: c.yt_status === "uploading" ? c.yt_progress : undefined, note: c.yt_status === "queued" ? "waiting for the video" : undefined },
    { label: c.yt_live?.state === "live" ? `Live on YouTube (${c.yt_live.privacy}${c.yt_live.publish_at && c.yt_live.privacy === "private" ? ", scheduled" : ""})` : "Processed & checked by YouTube",
      state: c.yt_live?.state === "live" ? "done" : c.yt_live?.state === "processing" ? "active" : c.yt_live?.state === "problem" ? "failed" : "todo",
      pct: c.yt_live?.state === "processing" && c.yt_live.pct != null ? c.yt_live.pct : undefined,
      note: c.yt_live?.state === "problem" ? c.yt_live.note : undefined },
  ];
  return (
    <ol className="space-y-2.5">
      {steps.map((st, i) => (
        <li key={i} className="space-y-1">
          <div className="flex items-center gap-2">
            {st.state === "done" ? <CheckCircle2 className="size-4 text-success" /> : st.state === "active" ? <Loader2 className="size-4 animate-spin text-primary" />
              : st.state === "failed" ? <AlertTriangle className="size-4 text-destructive" /> : <span className="grid size-4 place-items-center"><span className="size-2 rounded-full bg-muted-foreground/40" /></span>}
            <span className={cn(st.state === "todo" && "text-muted-foreground")}>{st.label}</span>
            {st.pct != null && st.state === "active" && <span className="ml-auto tabular text-xs text-muted-foreground">{Math.round(st.pct * 100)}%</span>}
            {st.note && <span className="ml-auto text-xs text-muted-foreground">{st.note}</span>}
          </div>
          {st.pct != null && st.state === "active" && <Progress value={st.pct * 100} className="h-1.5" />}
        </li>
      ))}
    </ol>
  );
}

function ResearchCard({ bookId, onTag }: { bookId: string; onTag: (t: string) => void }) {
  const [on, setOn] = useState(false);
  const { data: r, isFetching } = useQuery<Research>({ queryKey: ["research", bookId], queryFn: () => api(`/api/books/${bookId}/research`), enabled: on, staleTime: 3600_000 });
  return (
    <Card>
      <CardHeader className="flex-row items-center justify-between"><div><CardTitle>Niche research</CardTitle><CardDescription>What top videos in your niche use (YouTube API key)</CardDescription></div>
        {!on && <Button size="sm" variant="outline" onClick={() => setOn(true)}><Search />Look up</Button>}</CardHeader>
      {on && <CardContent className="space-y-3 text-sm">
        {isFetching && <div className="flex items-center gap-2 text-muted-foreground"><Loader2 className="size-4 animate-spin" />Searching YouTube…</div>}
        {r && !r.available && <p className="text-muted-foreground">Add <code>YOUTUBE_API_KEY</code> to studio/.env.</p>}
        {r?.error && <p className="text-destructive">{r.error}</p>}
        {r && r.available && !r.error && <>
          <div className="text-xs text-muted-foreground">Query: “{r.query}” · set the niche in the book settings</div>
          <div className="flex flex-wrap gap-1.5">{r.tags.slice(0, 30).map(t => <button key={t} onClick={() => onTag(t)} className="rounded-full bg-secondary px-2 py-0.5 text-xs hover:bg-primary/20" title="Add to tags">+ {t}</button>)}</div>
          <ol className="space-y-1.5">{r.videos.slice(0, 6).map(v => <li key={v.id} className="text-xs"><a href={`https://youtu.be/${v.id}`} target="_blank" rel="noreferrer" className="line-clamp-2 hover:underline">{v.title}</a>
            <span className="text-muted-foreground">{v.channel} · {fmtNum(v.views)} views</span></li>)}</ol>
        </>}
      </CardContent>}
    </Card>
  );
}

// =============================================================== history
function HistoryTab({ c }: { c: Chapter }) {
  const { data: ev = [] } = useEvents("", c.id, 200);
  return (
    <Card><CardContent className="divide-y">
      {ev.map(e => (
        <div key={e.id} className="flex items-start gap-3 py-2 text-sm">
          <span className={cn("mt-1.5 size-2 shrink-0 rounded-full", e.level === "error" ? "bg-destructive" : e.level === "warn" ? "bg-warning" : "bg-muted-foreground/50")} />
          <span className="w-20 shrink-0 text-xs uppercase tracking-wide text-muted-foreground">{e.kind}</span>
          <span className="flex-1">{e.message}</span>
          <span className="shrink-0 text-xs text-muted-foreground">{fmtAgo(e.ts)}</span>
        </div>
      ))}
      {!ev.length && <div className="py-8 text-center text-sm text-muted-foreground">No history yet.</div>}
    </CardContent></Card>
  );
}
