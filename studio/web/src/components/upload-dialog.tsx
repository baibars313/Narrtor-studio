import { Youtube } from "@/components/icons";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { CalendarClock, Combine, Globe, Link2, ListVideo, Loader2, Lock, Sparkles, Video } from "lucide-react";
import { toast } from "sonner";
import { useQueryClient } from "@tanstack/react-query";
import { api, onYouTube, useBook, useStatus, YT_MAX_SECONDS, type Chapter } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input, Label } from "@/components/ui/input";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Switch } from "@/components/ui/misc";
import { cn, fmtDur } from "@/lib/utils";

type Privacy = "public" | "unlisted" | "private";
const PREFS = "studio:upload-prefs";

function Choice({ on, onClick, icon, title, sub }: { on: boolean; onClick: () => void; icon: React.ReactNode; title: string; sub: string }) {
  return (
    <button type="button" onClick={onClick} className={cn("flex flex-1 items-start gap-2.5 rounded-lg border p-3 text-left transition-colors [&_svg]:mt-0.5 [&_svg]:size-4",
      on ? "border-primary bg-primary/8 ring-1 ring-primary/40" : "hover:bg-accent")}>
      {icon}<span><span className="block text-sm font-medium">{title}</span><span className="block text-xs text-muted-foreground">{sub}</span></span>
    </button>
  );
}

/**
 * Asked every time something goes to YouTube: playlist or single video, visibility, schedule, AI details.
 * mode "merge" first joins the chapters into one episode (audio reused) and uploads that.
 */
export function UploadDialog({ chapters, bookId, mode = "each", details, onClose }: {
  chapters: Chapter[]; bookId: string; mode?: "each" | "merge";
  details?: { title: string; description: string; tags: string }; onClose: () => void;
}) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const { data: s } = useStatus();
  const { data: book } = useBook(bookId);
  const saved = JSON.parse(localStorage.getItem(PREFS) || "{}");
  const [playlist, setPlaylist] = useState<boolean>(saved.playlist ?? true);
  const [privacy, setPrivacy] = useState<Privacy>(saved.privacy ?? "public");
  const [schedule, setSchedule] = useState(false);
  const [when, setWhen] = useState(() => { const d = new Date(Date.now() + 3600_000); d.setMinutes(0, 0, 0); return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16); });
  const [every, setEvery] = useState<number>(saved.every ?? 24);
  const [keepMine, setKeepMine] = useState(false);
  const [mergeTitle, setMergeTitle] = useState(() => {
    const n = chapters.map(c => c.title.match(/\d+/)?.[0]);
    return n.every(Boolean) ? `Chapters ${n[0]}–${n[n.length - 1]}` : "";
  });
  const [busy, setBusy] = useState(false);
  const already = mode !== "merge" && chapters.length === 1 && onYouTube(chapters[0]);
  const [again, setAgain] = useState(false);

  const many = chapters.length > 1 && mode === "each";
  const notReady = chapters.filter(c => c.status !== "done");
  const total = chapters.reduce((a, c) => a + (c.status === "done" ? c.audio_seconds : c.estimated_seconds), 0);
  // finished length after the tempo change: what YouTube will see (limit: 12 hours per video)
  const finalLen = (c: Chapter) => c.status === "done" && c.master_seconds ? c.master_seconds : (c.status === "done" ? c.audio_seconds : c.estimated_seconds * c.speed) / (c.speed || 1);
  const tooLong = mode === "merge" ? (chapters.reduce((a, c) => a + finalLen(c), 0) > YT_MAX_SECONDS ? [`this merge`] : [])
    : chapters.filter(c => finalLen(c) > YT_MAX_SECONDS).map(c => `“${c.title}”`);
  const hasOwn = !!details && (details.title || details.description);

  const go = async () => {
    setBusy(true);
    localStorage.setItem(PREFS, JSON.stringify({ playlist, privacy, every }));
    const publish_at = schedule ? new Date(when).toISOString() : null;
    const body: any = { privacy: schedule ? "private" : privacy, publish_at, playlist, ai_meta: true, fresh_meta: !keepMine, again };
    if (details && keepMine) Object.assign(body, details);  // only when asked: your edited details instead of fresh AI ones
    try {
      if (mode === "merge") {
        const m = await api<Chapter>(`/api/books/${bookId}/merge`, { method: "POST", json: { ids: chapters.map(c => c.id), title: mergeTitle } });
        await api(`/api/chapters/${m.id}/youtube`, { method: "POST", json: body });
        toast.success("Merged and queued for YouTube");
        onClose(); nav(`/chapters/${m.id}`);
      } else if (many) {
        const r = await api<{ queued: number }>(`/api/books/${bookId}/youtube`, { method: "POST", json: { ...body, ids: chapters.map(c => c.id), every_hours: schedule ? every : 0 } });
        toast.success(`${r.queued} videos queued for YouTube` + ((r as any).skipped_already_uploaded?.length ? ` (${(r as any).skipped_already_uploaded.length} already uploaded, skipped)` : ""));
        onClose();
      } else {
        await api(`/api/chapters/${chapters[0].id}/youtube`, { method: "POST", json: body });
        toast.success("Queued for YouTube");
        onClose();
      }
      qc.invalidateQueries();
    } catch (e: any) { toast.error(e.message); } finally { setBusy(false); }
  };

  const heading = mode === "merge" ? `Merge ${chapters.length} chapters into one video` : many ? `Upload ${chapters.length} chapters` : "Upload to YouTube";
  return (
    <Dialog open onOpenChange={o => !o && onClose()}>
      <DialogContent className="w-[min(96vw,640px)]">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2"><Youtube className="size-5 text-red-500" />{heading}</DialogTitle>
          <DialogDescription>
            {mode === "merge" ? "One episode with timestamps for every chapter. Finished audio is reused." : many ? "Each chapter becomes its own video, uploaded in reading order." : chapters[0]?.title}
            {" "}· ~{fmtDur(total)}
          </DialogDescription>
        </DialogHeader>

        {!s?.youtube_connected && <div className="rounded-lg bg-warning/10 p-3 text-sm text-warning">YouTube is not connected. <Link to="/settings" className="underline" onClick={onClose}>Connect it in Settings</Link> first.</div>}
        {already && <label className="flex cursor-pointer items-start gap-3 rounded-lg border border-warning/50 bg-warning/10 p-3 text-sm text-warning">
          <Switch checked={again} onCheckedChange={setAgain} /><span>This chapter is already on YouTube (<a className="underline" href={`https://youtu.be/${chapters[0].yt_video_id}`} target="_blank" rel="noreferrer">youtu.be/{chapters[0].yt_video_id}</a>). Upload a second copy anyway?</span></label>}
        {tooLong.length > 0 && <div className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive">
          {tooLong.join(", ")} {tooLong.length === 1 ? "is" : "are"} over YouTube’s 12-hour limit, and YouTube deletes such uploads right away.
          {mode === "merge" ? " Select fewer chapters." : " Use … → Split in half on the chapter first."}</div>}
        {mode === "merge" && <Label>Episode title<Input value={mergeTitle} onChange={e => setMergeTitle(e.target.value)} placeholder="Chapters 285–288" /></Label>}

        <div className="space-y-1.5">
          <div className="text-sm font-medium">Where</div>
          <div className="flex gap-2">
            <Choice on={playlist} onClick={() => setPlaylist(true)} icon={<ListVideo />} title="Book playlist"
              sub={book?.yt_playlist_id ? "Added to the existing playlist" : "Playlist is created automatically"} />
            <Choice on={!playlist} onClick={() => setPlaylist(false)} icon={<Video />} title="Single video" sub="Not added to any playlist" />
          </div>
        </div>

        <div className="space-y-1.5">
          <div className="text-sm font-medium">Visibility</div>
          <div className="flex gap-2">
            <Choice on={!schedule && privacy === "public"} onClick={() => { setSchedule(false); setPrivacy("public"); }} icon={<Globe />} title="Public" sub="Everyone, in search" />
            <Choice on={!schedule && privacy === "unlisted"} onClick={() => { setSchedule(false); setPrivacy("unlisted"); }} icon={<Link2 />} title="Unlisted" sub="Only with the link" />
            <Choice on={!schedule && privacy === "private"} onClick={() => { setSchedule(false); setPrivacy("private"); }} icon={<Lock />} title="Private" sub="Only you" />
          </div>
          <label className="flex cursor-pointer items-center gap-2 pt-1 text-sm"><Switch checked={schedule} onCheckedChange={setSchedule} /><CalendarClock className="size-4 text-muted-foreground" />Schedule: go public at a set time</label>
          {schedule && (
            <div className="flex flex-wrap items-end gap-3 pl-11">
              <Label>{many ? "First video" : "Publish at"}<Input type="datetime-local" value={when} onChange={e => setWhen(e.target.value)} /></Label>
              {many && <Label>Then one every<div className="flex items-center gap-2"><Input type="number" min={1} max={720} className="w-20" value={every} onChange={e => setEvery(Math.max(1, +e.target.value || 24))} /><span className="text-sm text-muted-foreground">hours</span></div></Label>}
            </div>
          )}
        </div>

        <div className="flex items-start gap-3 rounded-lg border border-primary/30 bg-primary/5 p-3 text-sm">
          <Sparkles className="mt-0.5 size-4 text-primary" />
          <span className="flex-1"><span className="block font-medium">AI writes the title, description, tags &amp; thumbnail</span>
            <span className="block text-xs text-muted-foreground">Fresh for every upload: SEO title, hook, summary, timestamps, episode links, tags and hashtags.</span>
            {!s?.cleanup.available && <span className="block text-xs text-warning">DeepSeek key missing: the chapter title is used instead.</span>}
            {hasOwn && <label className="mt-2 flex cursor-pointer items-center gap-2 text-xs"><input type="checkbox" checked={keepMine} onChange={e => setKeepMine(e.target.checked)} className="accent-[var(--color-primary)]" />Use my edited details instead</label>}
          </span>
        </div>

        {notReady.length > 0 && <p className="rounded-lg bg-info/10 px-3 py-2 text-xs text-info">
          {notReady.length} chapter(s) have no finished audio yet. They are generated first, then mastered, rendered and uploaded automatically.</p>}
        {(privacy !== "private" || schedule) && <p className="text-xs text-muted-foreground">If your Google API project is not verified yet, YouTube makes API uploads private; switch them in YouTube Studio until the project passes the audit.</p>}

        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button disabled={busy || !s?.youtube_connected || (mode === "merge" && chapters.length < 2) || (already && !again) || tooLong.length > 0} onClick={go}>
            {busy ? <Loader2 className="animate-spin" /> : mode === "merge" ? <Combine /> : <Youtube />}
            {mode === "merge" ? "Merge & upload" : many ? `Upload ${chapters.length}` : "Upload"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
