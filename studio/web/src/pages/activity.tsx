import { useState } from "react";
import { Link } from "react-router-dom";
import { AlertTriangle, Info, Trash2, XCircle } from "lucide-react";
import { api, useAction, useEvents } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Confirm, PageHeader } from "@/components/common";
import { cn, fmtDate } from "@/lib/utils";

export default function ActivityPage() {
  const [level, setLevel] = useState("");
  const { data: ev = [] } = useEvents(level, "", 500);
  const clear = useAction(() => api("/api/events", { method: "DELETE" }), "Activity cleared");
  const [confirm, setConfirm] = useState(false);
  const filters = [["", "All"], ["error", "Errors"], ["warn", "Warnings"], ["info", "Info"]];
  return (
    <>
      <PageHeader title="Activity" subtitle="Every generation, render, upload, warning and error.">
        <div className="flex rounded-lg bg-secondary p-1">
          {filters.map(([v, l]) => <button key={v} onClick={() => setLevel(v)} className={cn("cursor-pointer rounded-md px-3 py-1 text-sm", level === v ? "bg-card shadow-sm" : "text-muted-foreground")}>{l}</button>)}
        </div>
        <Button variant="outline" onClick={() => setConfirm(true)}><Trash2 />Clear</Button>
      </PageHeader>
      <Card className="divide-y">
        {ev.map(e => (
          <div key={e.id} className="flex items-start gap-3 px-4 py-2.5 text-sm">
            {e.level === "error" ? <XCircle className="mt-0.5 size-4 shrink-0 text-destructive" /> : e.level === "warn" ? <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" /> : <Info className="mt-0.5 size-4 shrink-0 text-muted-foreground" />}
            <span className="w-16 shrink-0 pt-0.5 text-[11px] uppercase tracking-wide text-muted-foreground">{e.kind}</span>
            <span className="min-w-0 flex-1 break-words">{e.chapter_id ? <Link to={`/chapters/${e.chapter_id}`} className="hover:underline">{e.message}</Link> : e.book_id ? <Link to={`/books/${e.book_id}`} className="hover:underline">{e.message}</Link> : e.message}</span>
            <span className="shrink-0 text-xs text-muted-foreground tabular">{fmtDate(e.ts)}</span>
          </div>
        ))}
        {!ev.length && <div className="py-14 text-center text-sm text-muted-foreground">Nothing here.</div>}
      </Card>
      <Confirm open={confirm} onOpenChange={setConfirm} title="Clear all activity?" action="Clear" onConfirm={() => clear.mutate()} />
    </>
  );
}
