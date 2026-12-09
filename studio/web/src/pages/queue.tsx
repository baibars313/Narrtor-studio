import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { DndContext, closestCenter, PointerSensor, useSensor, useSensors, type DragEndEvent } from "@dnd-kit/core";
import { arrayMove, SortableContext, useSortable, verticalListSortingStrategy } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import { GripVertical, ListOrdered, Pause, Play } from "lucide-react";
import { api, useAction, useChapters, useQueue, useStatus, type Chapter } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Empty } from "@/components/ui/misc";
import { ChapterControls, PageHeader, ProgressLine, StatusBadge, TaskBadge } from "@/components/common";
import { fmtAgo, fmtDur, fmtLong } from "@/lib/utils";

export default function QueuePage() {
  const { data: s } = useStatus();
  const { data: q = [] } = useQueue();
  const { data: recent = [] } = useChapters("done,failed,cancelled");
  const [rows, setRows] = useState<Chapter[]>([]);
  const waiting = q.filter(c => c.status === "queued");
  useEffect(() => setRows(waiting), [JSON.stringify(waiting.map(c => [c.id, c.updated_at]))]);
  const order = useAction((ids: string[]) => api("/api/queue/order", { method: "POST", json: { ids } }));
  const pauseQ = useAction(() => api("/api/queue/pause", { method: "POST" }), "Queue paused");
  const resumeQ = useAction(() => api("/api/queue/resume", { method: "POST" }), "Queue resumed");
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }));
  const onDragEnd = (e: DragEndEvent) => {
    if (!e.over || e.active.id === e.over.id) return;
    const next = arrayMove(rows, rows.findIndex(r => r.id === e.active.id), rows.findIndex(r => r.id === e.over!.id));
    setRows(next); order.mutate(next.map(r => r.id));
  };
  const generating = q.filter(c => c.status === "generating");
  const paused = q.filter(c => c.status === "paused");

  return (
    <>
      <PageHeader title="Queue" subtitle={`What is being made now, what is next, and what is done. ${waiting.length ? `~${fmtLong(s?.queue_eta_seconds)} of work queued.` : ""}`}>
        {s?.queue_paused ? <Button onClick={() => resumeQ.mutate()}><Play />Resume queue</Button> : <Button variant="outline" onClick={() => pauseQ.mutate()}><Pause />Pause queue</Button>}
      </PageHeader>
      {s?.queue_paused && <div className="mb-4 rounded-lg border border-info/40 bg-info/10 px-4 py-2.5 text-sm text-info">The queue is paused. Generation stops after the current batch and resumes where it left off.</div>}
      <div className="grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <Section title="Now" desc="One chapter at a time on the GPU; segments are generated 8 at a time in reading order.">
            {generating.map(c => <Row key={c.id} c={c} />)}
            {!generating.length && <div className="px-4 py-6 text-sm text-muted-foreground">Nothing generating.</div>}
          </Section>
          <Section title={`Up next (${rows.length})`} desc="Drag to reorder.">
            {rows.length ? (
              <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={onDragEnd}>
                <SortableContext items={rows.map(r => r.id)} strategy={verticalListSortingStrategy}>
                  {rows.map((c, i) => <SortRow key={c.id} c={c} n={i + 1} />)}
                </SortableContext>
              </DndContext>
            ) : <div className="p-4"><Empty icon={<ListOrdered />} title="Queue is empty">Queue chapters from a book page or with “Generate all chapters”.</Empty></div>}
          </Section>
          {paused.length > 0 && <Section title={`On hold (${paused.length})`} desc="Paused chapters keep their progress.">{paused.map(c => <Row key={c.id} c={c} />)}</Section>}
        </div>
        <Card>
          <CardHeader><CardTitle>Finished recently</CardTitle><CardDescription>Done, failed and stopped</CardDescription></CardHeader>
          <CardContent className="space-y-1">
            {recent.slice(0, 25).map(c => (
              <Link to={`/chapters/${c.id}`} key={c.id} className="block rounded-md px-2 py-1.5 hover:bg-accent">
                <div className="flex items-center justify-between gap-2"><span className="truncate text-sm">{c.title}</span><StatusBadge ch={c} /></div>
                <div className="mt-0.5 flex justify-between text-xs text-muted-foreground"><span className="truncate">{c.book_title}</span><span className="tabular">{c.status === "done" ? fmtDur(c.audio_seconds) : ""} · {fmtAgo(c.finished_at || c.updated_at)}</span></div>
                <div className="mt-1 flex gap-1"><TaskBadge kind="video" status={c.video_status} progress={c.video_progress} /><TaskBadge kind="youtube" status={c.yt_status} progress={c.yt_progress} /></div>
              </Link>
            ))}
            {!recent.length && <div className="py-6 text-center text-sm text-muted-foreground">Nothing yet.</div>}
          </CardContent>
        </Card>
      </div>
    </>
  );
}

const Section = ({ title, desc, children }: { title: string; desc?: string; children: React.ReactNode }) => (
  <Card><CardHeader className="pb-3"><CardTitle>{title}</CardTitle>{desc && <CardDescription>{desc}</CardDescription>}</CardHeader><div className="divide-y border-t">{children}</div></Card>
);

function Row({ c, handle }: { c: Chapter; handle?: React.ReactNode }) {
  return (
    <div className="flex items-center gap-3 px-4 py-3">
      {handle}
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2"><Link to={`/chapters/${c.id}`} className="truncate font-medium hover:underline">{c.title}</Link><StatusBadge ch={c} /></div>
        <div className="text-xs text-muted-foreground">{c.book_title} · {c.speaker} · ~{fmtDur(c.estimated_seconds)} audio</div>
        <ProgressLine ch={c} className="mt-1.5 max-w-md" />
      </div>
      <ChapterControls ch={c} compact />
    </div>
  );
}

function SortRow({ c, n }: { c: Chapter; n: number }) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id: c.id });
  return (
    <div ref={setNodeRef} style={{ transform: CSS.Transform.toString(transform), transition }} className={isDragging ? "relative z-10 bg-accent shadow-lg" : ""}>
      <Row c={c} handle={<><button className="cursor-grab touch-none text-muted-foreground/60 hover:text-foreground" {...attributes} {...listeners}><GripVertical className="size-4" /></button><span className="w-5 text-sm text-muted-foreground tabular">{n}</span></>} />
    </div>
  );
}
