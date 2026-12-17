import { Youtube } from "@/components/icons";
import * as React from "react";
import { useState } from "react";
import { AlertTriangle, CheckCircle2, CircleDashed, Clapperboard, Headphones, Loader2, MoreHorizontal, Pause, Play,
  FileText, RefreshCw, RotateCcw, Scissors, Sparkles, Square, Trash2, Upload } from "lucide-react";
import { api, onYouTube, useAction, YT_MAX_SECONDS, type Chapter, type ChapterStatus, type TaskStatus } from "@/lib/api";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger, Tip } from "@/components/ui/misc";
import { usePlayer } from "@/components/player";
import { UploadDialog } from "@/components/upload-dialog";
import { cn } from "@/lib/utils";

const STATUS: Record<ChapterStatus, { label: string; variant: any; icon: React.ReactNode }> = {
  draft: { label: "Saved", variant: "secondary", icon: <FileText /> },
  queued: { label: "Queued", variant: "warning", icon: <CircleDashed /> },
  generating: { label: "Generating", variant: "default", icon: <Loader2 className="animate-spin" /> },
  paused: { label: "Paused", variant: "info", icon: <Pause /> },
  done: { label: "Ready", variant: "success", icon: <CheckCircle2 /> },
  failed: { label: "Failed", variant: "destructive", icon: <AlertTriangle /> },
  cancelled: { label: "Stopped", variant: "secondary", icon: <Square /> },
};

export function StatusBadge({ ch }: { ch: Pick<Chapter, "status" | "seg_done" | "seg_total" | "stale"> & Partial<Pick<Chapter, "clean_status" | "clean_error">> }) {
  const s = STATUS[ch.status];
  const cleaning = ch.clean_status === "pending" || ch.clean_status === "running";
  return (
    <span className="inline-flex items-center gap-1">
      <Badge variant={s.variant}>{s.icon}{s.label}{ch.status === "generating" && ch.seg_total ? ` ${ch.seg_done}/${ch.seg_total}` : ""}</Badge>
      {cleaning && <Tip content={ch.status === "queued" ? "Generation starts as soon as the AI cleanup finishes" : "DeepSeek is cleaning the text"}>
        <Badge variant="info"><Loader2 className="animate-spin" />AI cleaning</Badge></Tip>}
      {ch.clean_status === "done" && <Tip content={ch.clean_error || "Text cleaned with AI; the original is kept"}><Badge variant="secondary"><Sparkles />cleaned</Badge></Tip>}
      {ch.clean_status === "failed" && <Tip content={`${ch.clean_error || "AI cleanup failed"}. Basic cleanup was used.`}><Badge variant="warning"><Sparkles />cleanup failed</Badge></Tip>}
      {ch.stale && <Tip content="Text or voice changed since the audio was generated"><Badge variant="warning">edited</Badge></Tip>}
    </span>
  );
}

export function TaskBadge({ kind, status, progress }: { kind: "video" | "youtube" | "master"; status: TaskStatus; progress?: number }) {
  if (status === "none") return null;
  const icon = kind === "youtube" ? <Youtube /> : kind === "video" ? <Clapperboard /> : <Headphones />;
  const busy = ["queued", "pending", "running", "rendering", "uploading"].includes(status);
  const variant = status === "done" ? "success" : status === "failed" ? "destructive" : busy ? "info" : "secondary";
  const label = { video: "Video", youtube: "YouTube", master: "Master" }[kind];
  const txt = status === "done" ? "" : status === "failed" ? " failed" :
    (status === "rendering" || status === "uploading" || (kind === "master" && status === "running")) && progress != null
      ? ` ${Math.round(progress * 100)}%` : kind === "master" && status === "running" ? "ing" : ` ${status}`;
  return <Badge variant={variant as any}>{busy ? <Loader2 className="animate-spin" /> : icon}{label}{txt}</Badge>;
}

/** What YouTube is doing with an uploaded video: processing -> live (or a problem). */
export function YtLiveBadge({ ch }: { ch: Pick<Chapter, "yt_live" | "yt_status"> }) {
  const l = ch.yt_live;
  if (ch.yt_status !== "done" || !l) return null;
  if (l.state === "processing") return <Tip content={l.note || ""}><Badge variant="info"><Loader2 className="animate-spin" />YouTube processing{l.pct != null ? ` ${Math.round(l.pct * 100)}%` : ""}</Badge></Tip>;
  if (l.state === "problem") return <Tip content={l.note || ""}><Badge variant="destructive"><AlertTriangle />YouTube: {l.note?.slice(0, 30)}</Badge></Tip>;
  if (l.state === "deleted") return <Badge variant="secondary">deleted on YouTube</Badge>;
  const sched = l.publish_at && l.privacy === "private";
  return <Badge variant="success"><CheckCircle2 />{sched ? `scheduled ${new Date(l.publish_at!).toLocaleString([], { dateStyle: "short", timeStyle: "short" })}` : `live · ${l.privacy}`}</Badge>;
}

export function ProgressLine({ ch, className }: { ch: Chapter; className?: string }) {
  if (!ch.seg_total || ch.status === "done" || ch.status === "draft") return null;
  const pct = (100 * ch.seg_done) / ch.seg_total;
  return (
    <div className={cn("h-1 w-full overflow-hidden rounded-full bg-secondary", className)}>
      <div className={cn("h-full transition-all duration-700", ch.status === "generating" ? "bg-primary" : ch.status === "failed" ? "bg-destructive" : "bg-info")}
        style={{ width: `${pct}%` }} />
    </div>
  );
}

export function Confirm({ open, onOpenChange, title, body, action, onConfirm, destructive = true }: {
  open: boolean; onOpenChange: (o: boolean) => void; title: string; body?: React.ReactNode; action: string; onConfirm: () => void; destructive?: boolean;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(94vw,420px)]">
        <DialogHeader><DialogTitle>{title}</DialogTitle>{body && <DialogDescription>{body}</DialogDescription>}</DialogHeader>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button>
          <Button variant={destructive ? "destructive" : "default"} onClick={() => { onConfirm(); onOpenChange(false); }}>{action}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Play / generate / pause / resume / stop controls for a chapter. */
export function ChapterControls({ ch, compact = false }: { ch: Chapter; compact?: boolean }) {
  const player = usePlayer();
  const post = (path: string) => api(`/api/chapters/${ch.id}/${path}`, { method: "POST" });
  const gen = useAction((restart: boolean) => post(`generate?restart=${restart}`), "Added to queue");
  const pause = useAction(() => post("pause"), "Pausing after the current batch");
  const resume = useAction(() => post("resume"), "Resumed");
  const stop = useAction(() => post("stop"), "Stopping");
  const render = useAction(() => post("render"), "Video render queued");
  const del = useAction(() => api(`/api/chapters/${ch.id}`, { method: "DELETE" }), "Chapter deleted");
  const split = useAction(() => post("split?parts=2"), (r: any) => `Split into ${r.chapters.map((c: any) => c.title).join(" and ")} (audio reused, mastering now)`);
  const merged = !!ch.markers && ch.markers.length > 1;
  const ytGone = ch.yt_live?.state === "deleted";
  const [confirm, setConfirm] = useState<null | "delete" | "restart">(null);
  const [uploading, setUploading] = useState(false);
  const canPlay = ch.has_master || ch.streamable || ch.seg_done > 0;
  const isPlaying = player.chapterId === ch.id && player.playing;
  const size = compact ? "icon-sm" : "sm";

  return (
    <div className="flex items-center gap-1.5">
      {canPlay && (
        <Tip content={ch.has_master ? "Play" : ch.status === "generating" ? "Listen live while it generates" : "Play generated part"}>
          <Button size={size as any} variant={compact ? "ghost" : "default"} onClick={() => isPlaying ? player.toggle() : player.play(ch.id)}>
            {isPlaying ? <Pause /> : <Play />}{!compact && (isPlaying ? "Pause" : ch.has_master ? "Play" : "Listen live")}
          </Button>
        </Tip>
      )}
      {(ch.status === "draft" || ch.status === "cancelled" || ch.status === "failed") && (
        <Button size={size as any} variant={canPlay ? "outline" : "default"} disabled={!ch.chars} onClick={() => ch.status === "draft" ? gen.mutate(false) : resume.mutate()}>
          <Play />{!compact && (ch.status === "draft" ? "Generate" : ch.seg_done ? "Resume" : "Retry")}
        </Button>
      )}
      {ch.status === "generating" && <>
        <Tip content="Pause after the current batch (keeps progress)"><Button size={size as any} variant="outline" onClick={() => pause.mutate()}><Pause />{!compact && "Pause"}</Button></Tip>
        <Tip content="Stop (keeps generated part)"><Button size={size as any} variant="outline" onClick={() => stop.mutate()}><Square />{!compact && "Stop"}</Button></Tip>
      </>}
      {ch.status === "queued" && <Tip content="Hold in queue"><Button size={size as any} variant="outline" onClick={() => pause.mutate()}><Pause />{!compact && "Hold"}</Button></Tip>}
      {ch.status === "paused" && <Button size={size as any} onClick={() => resume.mutate()}><Play />{!compact && "Resume"}</Button>}
      {ytGone && !["queued", "uploading"].includes(ch.yt_status) && (
        <Tip content={(ch.master_seconds || 0) > YT_MAX_SECONDS ? "Over YouTube's 12-hour limit: split it in half first" : "YouTube deleted this video: upload it again"}>
          <Button size={"sm" as any} variant="outline" onClick={() => (ch.master_seconds || 0) > YT_MAX_SECONDS ? split.mutate() : setUploading(true)}>
            <Youtube />{(ch.master_seconds || 0) > YT_MAX_SECONDS ? "Split & re-upload" : "Re-upload"}</Button></Tip>)}
      <DropdownMenu>
        <DropdownMenuTrigger asChild><Button size="icon-sm" variant="ghost"><MoreHorizontal /></Button></DropdownMenuTrigger>
        <DropdownMenuContent>
          {ch.status !== "generating" && ch.chars > 0 && <DropdownMenuItem onSelect={() => ch.seg_done ? setConfirm("restart") : gen.mutate(false)}><RotateCcw />Regenerate from scratch</DropdownMenuItem>}
          {ch.stale && ch.status !== "generating" && <DropdownMenuItem onSelect={() => gen.mutate(false)}><RefreshCw />Regenerate with edits</DropdownMenuItem>}
          {ch.status === "done" && <DropdownMenuItem onSelect={() => render.mutate()}><Clapperboard />Render video</DropdownMenuItem>}
          {ch.chars > 0 && !["queued", "uploading"].includes(ch.yt_status) && <DropdownMenuItem onSelect={() => setUploading(true)}><Youtube />{ytGone ? "Re-upload (deleted on YouTube)…" : ch.yt_video_id ? "Upload to YouTube again…" : "Upload to YouTube…"}</DropdownMenuItem>}
          {merged && ch.status !== "generating" && <DropdownMenuItem onSelect={() => split.mutate()}><Scissors />Split in half (two videos)</DropdownMenuItem>}
          {ch.has_master && <DropdownMenuItem asChild><a href={`/api/chapters/${ch.id}/audio?format=mp3&download=true`}><Upload className="rotate-180" />Download MP3</a></DropdownMenuItem>}
          {ch.has_master && <DropdownMenuItem asChild><a href={`/api/chapters/${ch.id}/audio?format=flac&download=true`}><Upload className="rotate-180" />Download FLAC (lossless)</a></DropdownMenuItem>}
          {ch.video_status === "done" && <DropdownMenuItem asChild><a href={`/api/chapters/${ch.id}/video?download=true`}><Upload className="rotate-180" />Download MP4</a></DropdownMenuItem>}
          {ch.yt_url && <DropdownMenuItem asChild><a href={ch.yt_url} target="_blank" rel="noreferrer"><Youtube />Open on YouTube</a></DropdownMenuItem>}
          <DropdownMenuSeparator />
          <DropdownMenuItem className="text-destructive [&_svg]:text-destructive" onSelect={() => setConfirm("delete")}><Trash2 />Delete chapter</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      {uploading && <UploadDialog chapters={[ch]} bookId={ch.book_id} onClose={() => setUploading(false)} />}
      <Confirm open={confirm === "delete"} onOpenChange={o => !o && setConfirm(null)} title={`Delete “${ch.title}”?`}
        body="Text, audio, video and history for this chapter are removed. YouTube videos are not touched." action="Delete" onConfirm={() => del.mutate()} />
      <Confirm open={confirm === "restart"} onOpenChange={o => !o && setConfirm(null)} title="Regenerate from scratch?"
        body="All generated audio for this chapter is discarded and it is queued again." action="Regenerate" destructive={false} onConfirm={() => gen.mutate(true)} />
    </div>
  );
}

export function PageHeader({ title, subtitle, children, back }: { title: React.ReactNode; subtitle?: React.ReactNode; children?: React.ReactNode; back?: React.ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0">
        {back}
        <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
        {subtitle && <div className="mt-1 text-sm text-muted-foreground">{subtitle}</div>}
      </div>
      <div className="flex flex-wrap items-center gap-2">{children}</div>
    </div>
  );
}
