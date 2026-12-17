import { Youtube } from "@/components/icons";
import { Link } from "react-router-dom";
import { AlertTriangle, AudioLines, BookOpen, CheckCircle2, Clapperboard, Gauge, HardDrive, Headphones, ListOrdered, Radio, Zap } from "lucide-react";
import { useEvents, useQueue, useStats, useStatus } from "@/lib/api";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Empty, Stat } from "@/components/ui/misc";
import { Progress } from "@/components/ui/progress";
import { ChapterControls, PageHeader, StatusBadge, TaskBadge } from "@/components/common";
import { usePlayer, Visualizer } from "@/components/player";
import { cn, fmtAgo, fmtBytes, fmtDur, fmtLong, fmtNum } from "@/lib/utils";

export default function Dashboard() {
  const { data: s } = useStatus();
  const { data: st } = useStats();
  const { data: queue = [] } = useQueue();
  const { data: issues = [] } = useEvents("", "", 40);
  const player = usePlayer();
  const cur = s?.current;
  const curCh = queue.find(c => c.id === cur?.chapter_id);
  const next = queue.filter(c => c.status === "queued").slice(0, 6);

  return (
    <>
      <PageHeader title="Dashboard" subtitle="Everything that is generating, rendering and publishing, live.">
        <Button asChild variant="outline"><Link to="/queue"><ListOrdered />Queue</Link></Button>
        <Button asChild><Link to="/library"><BookOpen />Library</Link></Button>
      </PageHeader>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
        <Stat label="Audio produced" value={fmtLong(st?.audio_seconds)} sub={`${fmtNum(st?.done)} of ${fmtNum(st?.chapters)} chapters`} icon={<Headphones />} />
        <Stat label="Speed" value={st?.speed ? `${st.speed}×` : "–"} sub="faster than realtime" icon={<Zap />} />
        <Stat label="Books" value={fmtNum(st?.books)} sub={`${fmtNum(st?.chars)} characters`} icon={<BookOpen />} />
        <Stat label="Videos" value={fmtNum(st?.videos)} sub={`${fmtNum(st?.uploaded)} on YouTube`} icon={<Youtube />} />
        <Stat label="Storage" value={st ? fmtBytes(st.storage_bytes) : "–"} sub="audio, video, images" icon={<HardDrive />} />
        <Stat label="Issues" value={<span className={cn(st?.failures ? "text-destructive" : "")}>{fmtNum(st?.failures)}</span>} sub="failed tasks" icon={<AlertTriangle />} />
      </div>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2 overflow-hidden">
          <CardHeader className="flex-row items-center justify-between">
            <div><CardTitle>Now generating</CardTitle><CardDescription>Listen while it is being made: audio streams as soon as the first part is ready.</CardDescription></div>
            {s?.queue_paused && <span className="text-sm text-info">Queue paused</span>}
          </CardHeader>
          <CardContent>
            {cur && curCh ? (
              <div className="space-y-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div className="min-w-0">
                    <Link to={`/chapters/${cur.chapter_id}`} className="text-lg font-semibold hover:underline">{cur.title}</Link>
                    <div className="text-sm text-muted-foreground">{curCh.book_title} · {curCh.speaker} · {curCh.language}</div>
                  </div>
                  <ChapterControls ch={curCh} />
                </div>
                <div className="relative h-24 rounded-lg bg-secondary/50">
                  <Visualizer className="absolute inset-0 h-full" bars={64} mirror />
                  {player.chapterId !== cur.chapter_id && (
                    <div className="absolute inset-0 grid place-items-center">
                      <Button variant="secondary" disabled={!curCh.seg_done} onClick={() => player.play(cur.chapter_id, 0)}><Radio />Listen live</Button>
                    </div>
                  )}
                </div>
                <div className="space-y-1.5">
                  <Progress value={(100 * cur.seg_done) / Math.max(1, cur.seg_total)} />
                  <div className="flex justify-between text-xs text-muted-foreground tabular">
                    <span>{cur.seg_done} / {cur.seg_total} segments · {fmtDur(cur.audio_seconds)} audio ready</span>
                    <span>~{fmtLong(cur.eta_seconds)} left</span>
                  </div>
                </div>
              </div>
            ) : (
              <Empty icon={<AudioLines />} title={s?.engine === "ready" ? "Nothing generating" : "Model is loading…"}>
                Queue a chapter from the library. With several queued, they run one after another automatically.
              </Empty>
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle>Up next</CardTitle><CardDescription>{next.length ? `~${fmtLong(s?.queue_eta_seconds)} for the whole queue` : "Queue is empty"}</CardDescription></CardHeader>
          <CardContent className="space-y-2">
            {next.map((c, i) => (
              <Link key={c.id} to={`/chapters/${c.id}`} className="flex items-center gap-3 rounded-lg px-2 py-1.5 hover:bg-accent">
                <span className="w-5 text-center text-xs text-muted-foreground tabular">{i + 1}</span>
                <div className="min-w-0 flex-1"><div className="truncate text-sm">{c.title}</div><div className="truncate text-xs text-muted-foreground">{c.book_title}</div></div>
                <span className="text-xs text-muted-foreground tabular">~{fmtDur(c.estimated_seconds)}</span>
              </Link>
            ))}
            {queue.filter(c => c.status === "paused").length > 0 && <div className="pt-2 text-xs text-muted-foreground">{queue.filter(c => c.status === "paused").length} paused</div>}
            {!next.length && <div className="py-6 text-center text-sm text-muted-foreground">No chapters waiting.</div>}
          </CardContent>
        </Card>
      </div>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader><CardTitle>Production</CardTitle><CardDescription>Audio generated per day (last 14 days) and recent batch speed</CardDescription></CardHeader>
          <CardContent className="grid gap-6 md:grid-cols-2">
            <DailyChart data={st?.daily || []} />
            <SpeedChart data={st?.recent || []} />
          </CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle>Rendering & publishing</CardTitle><CardDescription>Mastering, video and YouTube tasks</CardDescription></CardHeader>
          <CardContent className="space-y-2.5">
            {(s?.media || []).map(m => (
              <Link key={m.id} to={`/chapters/${m.id}`} className="block rounded-lg border p-2.5 hover:bg-accent">
                <div className="truncate text-sm font-medium">{m.title}</div>
                <div className="mt-1.5 flex flex-wrap gap-1.5">
                  <TaskBadge kind="master" status={m.master_status} />
                  <TaskBadge kind="video" status={m.video_status} progress={m.video_progress} />
                  <TaskBadge kind="youtube" status={m.yt_status} progress={m.yt_progress} />
                </div>
              </Link>
            ))}
            {!s?.media.length && <div className="py-6 text-center text-sm text-muted-foreground"><Clapperboard className="mx-auto mb-2 size-6 opacity-60" />No tasks running.</div>}
          </CardContent>
        </Card>
      </div>

      <Card className="mt-6">
        <CardHeader className="flex-row items-center justify-between">
          <div><CardTitle>Recent activity</CardTitle><CardDescription>Warnings and errors are highlighted</CardDescription></div>
          <Button asChild variant="ghost" size="sm"><Link to="/activity">View all</Link></Button>
        </CardHeader>
        <CardContent className="divide-y">
          {issues.slice(0, 10).map(e => (
            <div key={e.id} className="flex items-start gap-3 py-2 text-sm">
              {e.level === "error" ? <AlertTriangle className="mt-0.5 size-4 shrink-0 text-destructive" /> : e.level === "warn" ? <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" /> : <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-muted-foreground" />}
              <div className="min-w-0 flex-1">{e.chapter_id ? <Link className="hover:underline" to={`/chapters/${e.chapter_id}`}>{e.message}</Link> : e.message}</div>
              <span className="shrink-0 text-xs text-muted-foreground">{fmtAgo(e.ts)}</span>
            </div>
          ))}
          {!issues.length && <div className="py-6 text-center text-sm text-muted-foreground">No activity yet.</div>}
        </CardContent>
      </Card>
    </>
  );
}

export function DailyChart({ data }: { data: { day: string; audio: number }[] }) {
  const days = Array.from({ length: 14 }, (_, i) => {
    const d = new Date(Date.now() - (13 - i) * 86400e3);
    const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    return { key, label: d.toLocaleDateString(undefined, { day: "numeric" }), v: data.find(x => x.day === key)?.audio || 0 };
  });
  const max = Math.max(60, ...days.map(d => d.v));
  return (
    <div>
      <div className="mb-2 text-xs text-muted-foreground">Audio minutes / day</div>
      <div className="flex h-36 items-end gap-1.5">
        {days.map(d => (
          <div key={d.key} className="group flex flex-1 flex-col items-center gap-1">
            <div className="relative w-full flex-1 flex items-end">
              <div className="w-full rounded-t bg-primary/80 transition-all group-hover:bg-primary" style={{ height: `${Math.max(d.v ? 4 : 1, (d.v / max) * 100)}%` }} title={`${d.key}: ${fmtLong(d.v)}`} />
            </div>
            <span className="text-[10px] text-muted-foreground">{d.label}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

export function SpeedChart({ data }: { data: { audio_seconds: number; gen_seconds: number }[] }) {
  const pts = data.map(r => r.gen_seconds ? r.audio_seconds / r.gen_seconds : 0);
  const max = Math.max(5, ...pts);
  const W = 300, H = 120;
  const path = pts.map((v, i) => `${i ? "L" : "M"}${(i / Math.max(1, pts.length - 1)) * W},${H - (v / max) * (H - 8)}`).join(" ");
  const avg = pts.length ? pts.reduce((a, b) => a + b, 0) / pts.length : 0;
  return (
    <div>
      <div className="mb-2 flex justify-between text-xs text-muted-foreground"><span><Gauge className="mr-1 inline size-3.5" />Generation speed (× realtime)</span><span className="tabular">avg {avg.toFixed(1)}×</span></div>
      {pts.length > 1 ? (
        <svg viewBox={`0 0 ${W} ${H}`} className="h-36 w-full overflow-visible" preserveAspectRatio="none">
          <defs><linearGradient id="sg" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stopColor="var(--primary)" stopOpacity=".35" /><stop offset="1" stopColor="var(--primary)" stopOpacity="0" /></linearGradient></defs>
          <path d={`${path} L${W},${H} L0,${H} Z`} fill="url(#sg)" />
          <path d={path} fill="none" stroke="var(--primary)" strokeWidth="2" vectorEffect="non-scaling-stroke" />
        </svg>
      ) : <div className="grid h-36 place-items-center text-sm text-muted-foreground">Not enough data yet</div>}
    </div>
  );
}
