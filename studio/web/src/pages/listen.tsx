import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { Gauge, Pause, Play, SkipBack, SkipForward } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Slider } from "@/components/ui/misc";
import { RATES } from "@/components/player";
import { cn, fmtDur } from "@/lib/utils";

interface Pub { book: { title: string; author: string; description: string; has_cover: boolean }; chapters: { id: string; title: string; description: string; duration: number }[] }

/** Public, read-only listening page: /listen/:token */
export default function ListenPage() {
  const { token } = useParams();
  const [d, setD] = useState<Pub | null>(null);
  const [err, setErr] = useState("");
  const [i, setI] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [t, setT] = useState(0);
  const [rate, setRate] = useState(1);
  const a = useRef<HTMLAudioElement>(null);
  useEffect(() => { fetch(`/api/public/${token}`).then(r => r.ok ? r.json() : Promise.reject()).then(setD).catch(() => setErr("This link is not available.")); }, [token]);
  const ch = d?.chapters[i];
  useEffect(() => { if (a.current) a.current.playbackRate = rate; }, [rate, i]);
  if (err) return <div className="grid h-full place-items-center text-muted-foreground">{err}</div>;
  if (!d) return <div className="grid h-full place-items-center text-muted-foreground">Loading…</div>;
  const go = (n: number) => { setI(n); setT(0); setTimeout(() => a.current?.play(), 50); };
  return (
    <div className="min-h-full bg-gradient-to-b from-primary/15 to-background">
      <div className="mx-auto max-w-3xl px-5 py-10">
        <div className="flex flex-col items-center gap-6 sm:flex-row sm:items-end">
          {d.book.has_cover ? <img src={`/api/public/${token}/cover`} className="w-44 rounded-xl shadow-2xl" alt="" /> :
            <div className="grid aspect-[3/4] w-44 place-items-center rounded-xl bg-gradient-to-br from-primary/50 to-secondary p-4 text-center font-semibold shadow-2xl">{d.book.title}</div>}
          <div className="text-center sm:text-left">
            <div className="text-xs uppercase tracking-widest text-muted-foreground">Audiobook</div>
            <h1 className="mt-1 text-3xl font-bold">{d.book.title}</h1>
            {d.book.author && <div className="mt-1 text-muted-foreground">by {d.book.author}</div>}
            <div className="mt-1 text-sm text-muted-foreground">{d.chapters.length} chapter{d.chapters.length !== 1 && "s"} · {fmtDur(d.chapters.reduce((s, c) => s + (c.duration || 0), 0))}</div>
          </div>
        </div>
        {d.book.description && <p className="mt-6 whitespace-pre-line text-sm text-muted-foreground">{d.book.description}</p>}
        {ch && (
          <div className="sticky top-3 z-10 mt-8 rounded-2xl border bg-card/90 p-4 shadow-xl backdrop-blur">
            <div className="truncate font-semibold">{ch.title}</div>
            <audio ref={a} src={`/api/public/${token}/chapters/${ch.id}/audio`} onTimeUpdate={e => setT(e.currentTarget.currentTime)}
              onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={() => i + 1 < d.chapters.length ? go(i + 1) : setPlaying(false)} />
            <div className="mt-3 flex items-center gap-2 text-xs tabular text-muted-foreground">
              <span className="w-10">{fmtDur(t)}</span>
              <Slider value={[t]} max={Math.max(1, ch.duration)} step={1} onValueCommit={([v]) => { if (a.current) a.current.currentTime = v; }} />
              <span className="w-10 text-right">{fmtDur(ch.duration)}</span>
            </div>
            <div className="mt-2 flex items-center justify-center gap-2">
              <Button variant="ghost" size="icon" disabled={i === 0} onClick={() => go(i - 1)}><SkipBack /></Button>
              <Button size="icon" className="size-12 rounded-full" onClick={() => a.current && (a.current.paused ? a.current.play() : a.current.pause())}>{playing ? <Pause /> : <Play />}</Button>
              <Button variant="ghost" size="icon" disabled={i + 1 >= d.chapters.length} onClick={() => go(i + 1)}><SkipForward /></Button>
              <Button variant="ghost" size="sm" className="ml-4 tabular" onClick={() => setRate(RATES[(RATES.indexOf(rate) + 1) % RATES.length])}><Gauge />{rate}×</Button>
            </div>
          </div>
        )}
        <div className="mt-6 divide-y rounded-2xl border bg-card">
          {d.chapters.map((c, n) => (
            <button key={c.id} onClick={() => go(n)} className={cn("flex w-full cursor-pointer items-center gap-4 px-4 py-3 text-left hover:bg-accent", n === i && "bg-primary/10")}>
              <span className="w-6 text-sm text-muted-foreground tabular">{n + 1}</span>
              <span className="flex-1 truncate">{c.title}</span>
              <span className="text-xs text-muted-foreground tabular">{fmtDur(c.duration)}</span>
            </button>
          ))}
          {!d.chapters.length && <div className="p-6 text-center text-sm text-muted-foreground">No chapters published yet.</div>}
        </div>
        <div className="mt-10 text-center text-xs text-muted-foreground">Made with Narrator Studio</div>
      </div>
    </div>
  );
}
