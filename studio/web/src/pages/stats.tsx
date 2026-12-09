import { Youtube } from "@/components/icons";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, BookOpen, Clock3, Cpu, Eye, Headphones, MessageSquare, Sparkles, ThumbsUp, Zap } from "lucide-react";
import { api, useStats } from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Stat } from "@/components/ui/misc";
import { PageHeader } from "@/components/common";
import { DailyChart, SpeedChart } from "@/pages/dashboard";
import { fmtAgo, fmtBytes, fmtDur, fmtLong, fmtNum } from "@/lib/utils";

type Perf = { videos: { id: string; title: string; book_title: string; yt_video_id: string; yt_uploaded_at: number; master_seconds: number | null;
  viewCount?: number; likeCount?: number; commentCount?: number; privacy?: string }[]; error?: string };

const STATUS_LABEL: Record<string, string> = { draft: "Saved", queued: "Queued", generating: "Generating", paused: "Paused", done: "Ready", failed: "Failed", cancelled: "Stopped" };

export default function StatsPage() {
  const { data: st } = useStats();
  const { data: perf } = useQuery<Perf>({ queryKey: ["yt-perf"], queryFn: () => api("/api/youtube/performance"), staleTime: 300_000 });
  const views = (perf?.videos || []).reduce((a, v) => a + (v.viewCount || 0), 0);
  const tokens = (st?.cleanup.prompt_tokens || 0) + (st?.cleanup.completion_tokens || 0);
  const total = Object.values(st?.status_counts || {}).reduce((a, b) => a + b, 0) || 1;

  return (
    <>
      <PageHeader title="Stats" subtitle="Production, speed, AI cleanup and YouTube performance." />
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4 xl:grid-cols-8">
        <Stat label="Audio produced" value={fmtLong(st?.audio_seconds)} sub={`${fmtNum(st?.done)} chapters ready`} icon={<Headphones />} />
        <Stat label="GPU time" value={fmtLong(st?.gen_seconds)} sub={`${fmtNum(st?.batches)} batches`} icon={<Cpu />} />
        <Stat label="Avg speed" value={st?.speed ? `${st.speed}×` : "–"} sub="audio per GPU second" icon={<Zap />} />
        <Stat label="Books" value={fmtNum(st?.books)} sub={`${fmtNum(st?.chapters)} chapters`} icon={<BookOpen />} />
        <Stat label="Text" value={fmtNum(st?.chars)} sub="characters" icon={<Clock3 />} />
        <Stat label="AI cleaned" value={fmtNum(st?.cleanup.cleaned)} sub={`${fmtNum(tokens)} tokens total`} icon={<Sparkles />} />
        <Stat label="On YouTube" value={fmtNum(st?.uploaded)} sub={`${fmtNum(views)} views`} icon={<Youtube />} />
        <Stat label="Storage" value={st ? fmtBytes(st.storage_bytes) : "–"} sub={`${fmtNum(st?.failures)} failed tasks`} icon={<AlertTriangle />} />
      </div>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader><CardTitle>Production</CardTitle><CardDescription>Audio per day (14 days) and speed of recent batches</CardDescription></CardHeader>
          <CardContent className="grid gap-6 md:grid-cols-2"><DailyChart data={st?.daily || []} /><SpeedChart data={st?.recent || []} /></CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle>Chapters by status</CardTitle></CardHeader>
          <CardContent className="space-y-2.5">
            {Object.entries(st?.status_counts || {}).sort((a, b) => b[1] - a[1]).map(([k, n]) => (
              <div key={k} className="space-y-1 text-sm">
                <div className="flex justify-between"><span>{STATUS_LABEL[k] || k}</span><span className="tabular text-muted-foreground">{n}</span></div>
                <div className="h-1.5 overflow-hidden rounded-full bg-secondary"><div className="h-full rounded-full bg-primary/70" style={{ width: `${(100 * n) / total}%` }} /></div>
              </div>
            ))}
          </CardContent>
        </Card>
      </div>

      <Card className="mt-6">
        <CardHeader><CardTitle>Books</CardTitle><CardDescription>Audio length, GPU time and publishing per book</CardDescription></CardHeader>
        <CardContent className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-xs text-muted-foreground"><tr className="border-b">
              <th className="py-2 pr-3 font-medium">Book</th><th className="px-3 font-medium">Ready</th><th className="px-3 font-medium">Audio</th>
              <th className="px-3 font-medium">GPU time</th><th className="px-3 font-medium">Speed</th><th className="px-3 font-medium">Videos</th>
              <th className="px-3 font-medium">Uploaded</th><th className="pl-3 font-medium">Last finished</th></tr></thead>
            <tbody className="divide-y tabular">
              {(st?.per_book || []).map(b => (
                <tr key={b.id} className="hover:bg-accent/40">
                  <td className="max-w-xs truncate py-2 pr-3"><Link to={`/books/${b.id}`} className="font-medium hover:underline">{b.title}</Link></td>
                  <td className="px-3">{b.done || 0}/{b.chapters}</td><td className="px-3">{fmtLong(b.audio)}</td><td className="px-3">{fmtLong(b.gen)}</td>
                  <td className="px-3">{b.gen ? `${(b.audio / b.gen).toFixed(1)}×` : "–"}</td><td className="px-3">{b.videos || 0}</td><td className="px-3">{b.uploaded || 0}</td>
                  <td className="pl-3 text-muted-foreground">{b.last_done ? fmtAgo(b.last_done) : "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </CardContent>
      </Card>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader><CardTitle className="flex items-center gap-2"><Youtube className="size-5 text-red-500" />YouTube performance</CardTitle>
            <CardDescription>{perf?.error ? perf.error : "Views, likes and comments of your uploads (refreshed every 5 minutes)"}</CardDescription></CardHeader>
          <CardContent className="divide-y">
            {(perf?.videos || []).map(v => (
              <div key={v.id} className="flex items-center gap-3 py-2 text-sm">
                <div className="min-w-0 flex-1"><Link to={`/chapters/${v.id}`} className="block truncate font-medium hover:underline">{v.title}</Link>
                  <div className="text-xs text-muted-foreground">{v.book_title} · {fmtAgo(v.yt_uploaded_at)}{v.privacy ? ` · ${v.privacy}` : ""}{v.master_seconds ? ` · ${fmtDur(v.master_seconds)}` : ""}</div></div>
                <span className="flex items-center gap-1 tabular" title="Views"><Eye className="size-3.5 text-muted-foreground" />{fmtNum(v.viewCount ?? 0)}</span>
                <span className="flex w-14 items-center gap-1 tabular" title="Likes"><ThumbsUp className="size-3.5 text-muted-foreground" />{fmtNum(v.likeCount ?? 0)}</span>
                <span className="flex w-12 items-center gap-1 tabular" title="Comments"><MessageSquare className="size-3.5 text-muted-foreground" />{fmtNum(v.commentCount ?? 0)}</span>
                <a className="text-xs text-primary hover:underline" href={`https://youtu.be/${v.yt_video_id}`} target="_blank" rel="noreferrer">open</a>
              </div>
            ))}
            {!perf?.videos.length && <div className="py-8 text-center text-sm text-muted-foreground">No uploads yet.</div>}
          </CardContent>
        </Card>
        <div className="space-y-6">
          <Card>
            <CardHeader><CardTitle>Longest chapters</CardTitle></CardHeader>
            <CardContent className="space-y-1.5 text-sm">{(st?.longest || []).map(c => <Link key={c.id} to={`/chapters/${c.id}`} className="flex justify-between gap-3 hover:underline"><span className="truncate">{c.title}</span><span className="tabular text-muted-foreground">{fmtDur(c.seconds)}</span></Link>)}</CardContent>
          </Card>
          <Card>
            <CardHeader><CardTitle>AI cleanup</CardTitle><CardDescription>DeepSeek usage, all time</CardDescription></CardHeader>
            <CardContent className="grid grid-cols-2 gap-2 text-sm">
              <div><div className="text-xs text-muted-foreground">Requests</div><div className="font-semibold tabular">{fmtNum(st?.cleanup.calls || 0)}</div></div>
              <div><div className="text-xs text-muted-foreground">Failed chapters</div><div className="font-semibold tabular">{fmtNum(st?.cleanup.failed || 0)}</div></div>
              <div><div className="text-xs text-muted-foreground">Input tokens</div><div className="font-semibold tabular">{fmtNum(st?.cleanup.prompt_tokens || 0)}</div></div>
              <div><div className="text-xs text-muted-foreground">Output tokens</div><div className="font-semibold tabular">{fmtNum(st?.cleanup.completion_tokens || 0)}</div></div>
            </CardContent>
          </Card>
        </div>
      </div>
    </>
  );
}
