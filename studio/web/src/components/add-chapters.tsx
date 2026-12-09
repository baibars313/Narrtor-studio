import { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { BookPlus, FileUp, Loader2, Play, Save, Sparkles } from "lucide-react";
import { api, useAction, useBooks, useStatus } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input, Label, Textarea } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Switch, Tip } from "@/components/ui/misc";
import { fmtDur, fmtNum } from "@/lib/utils";

type Detected = { title: string; chars: number; estimated_seconds: number; first_line: string };
const LAST_BOOK = "studio:last-book";

/**
 * One place to add text: paste one chapter or many. Headings like "Chapter 285 …" become titles,
 * several chapters are split automatically. Save keeps them in the book; Generate also queues them.
 */
export function AddChaptersDialog({ bookId, onClose }: { bookId?: string; onClose: () => void }) {
  const nav = useNavigate();
  const { data: books = [] } = useBooks();
  const { data: s } = useStatus();
  const [book, setBook] = useState(bookId || localStorage.getItem(LAST_BOOK) || "");
  const [text, setText] = useState("");
  const [title, setTitle] = useState("");
  const [clean, setClean] = useState(true);
  const [found, setFound] = useState<Detected[] | null>(null);
  const [detecting, setDetecting] = useState(false);
  const ai = s?.cleanup;

  useEffect(() => { if (ai) setClean(ai.enabled && ai.available); }, [ai?.enabled, ai?.available]);
  useEffect(() => { if (!book && books.length) setBook(books[0].id); }, [books, book]);
  useEffect(() => {
    if (!text.trim()) { setFound(null); return; }
    setDetecting(true);
    const t = setTimeout(() => api<{ chapters: Detected[] }>("/api/detect", { method: "POST", json: { text } })
      .then(r => setFound(r.chapters)).catch(() => setFound(null)).finally(() => setDetecting(false)), 350);
    return () => clearTimeout(t);
  }, [text]);

  const single = found?.length === 1;
  const needsTitle = single && !found![0].title;
  const total = useMemo(() => (found || []).reduce((a, c) => a + c.estimated_seconds, 0), [found]);

  const add = useAction((queue: boolean) => api<{ created: number; ids: string[] }>(`/api/books/${book}/import`,
    { method: "POST", json: { text, title: needsTitle ? title : "", queue, clean } }),
    r => `${r.created === 1 ? "Chapter" : `${r.created} chapters`} saved`);
  const submit = (queue: boolean) => add.mutate(queue, {
    onSuccess: (r: any) => {
      localStorage.setItem(LAST_BOOK, book);
      onClose();
      nav(r.ids.length === 1 ? `/chapters/${r.ids[0]}` : `/books/${book}`);
    },
  });
  const readFiles = async (files: FileList | null) => {
    if (!files?.length) return;
    const parts = await Promise.all(Array.from(files).sort((a, b) => a.name.localeCompare(b.name)).map(f => f.text()));
    setText(t => [t, ...parts].filter(Boolean).join("\n\n"));
  };

  const noBooks = books.length === 0;
  return (
    <Dialog open onOpenChange={o => !o && onClose()}>
      <DialogContent className="w-[min(96vw,860px)]">
        <DialogHeader>
          <DialogTitle>Add chapters</DialogTitle>
          <DialogDescription>Paste one chapter or a whole batch. Titles like “Chapter 285: …” are picked up and every chapter is saved separately.</DialogDescription>
        </DialogHeader>

        {!bookId && (
          noBooks
            ? <div className="rounded-lg border border-dashed p-3 text-sm text-muted-foreground">Create a book in the <a className="underline" href="/library">Library</a> first; chapters live inside a book.</div>
            : <Label>Book<Select value={book} onValueChange={setBook} options={books.map(b => ({ value: b.id, label: b.title }))} /></Label>
        )}

        <div className="relative">
          <Textarea autoFocus rows={13} value={text} onChange={e => setText(e.target.value)}
            className="font-[450] leading-relaxed"
            placeholder={"Paste chapter text here…\n\nChapter 285: Soul Power Technique\nThe sects that had previously been observing now swarmed over…"}
            onDragOver={e => e.preventDefault()} onDrop={e => { e.preventDefault(); readFiles(e.dataTransfer.files); }} />
          <label className="absolute right-2 bottom-2 flex cursor-pointer items-center gap-1 rounded-md bg-secondary/80 px-2 py-1 text-xs text-muted-foreground hover:text-foreground">
            <FileUp className="size-3.5" />.txt files<input type="file" multiple hidden accept=".txt,.md,text/plain" onChange={e => { readFiles(e.target.files); e.target.value = ""; }} />
          </label>
        </div>

        {/* what the paste becomes */}
        {found && found.length > 0 && (
          <div className="rounded-lg border bg-secondary/30">
            <div className="flex items-center justify-between border-b px-3 py-2 text-xs text-muted-foreground">
              <span className="font-medium text-foreground">{found.length === 1 ? "1 chapter" : `${found.length} chapters`} detected</span>
              <span className="tabular">{fmtNum(text.length)} chars · ~{fmtDur(total)} of audio {detecting && <Loader2 className="ml-1 inline size-3 animate-spin" />}</span>
            </div>
            {needsTitle ? (
              <div className="p-3"><Label>Title<Input value={title} onChange={e => setTitle(e.target.value)} placeholder={found![0].first_line.slice(0, 80) || "Chapter title"} /></Label>
                <p className="mt-1.5 text-xs text-muted-foreground">No “Chapter …” heading found. Leave empty to use the first line.</p></div>
            ) : (
              <ol className="max-h-40 divide-y overflow-y-auto text-sm scrollbar-thin">
                {found.map((c, i) => (
                  <li key={i} className="flex items-center gap-3 px-3 py-1.5">
                    <span className="w-5 text-right text-xs text-muted-foreground tabular">{i + 1}</span>
                    <span className="min-w-0 flex-1 truncate">{c.title || <i className="text-muted-foreground">untitled</i>}</span>
                    <span className="text-xs text-muted-foreground tabular">{fmtNum(c.chars)} chars · ~{fmtDur(c.estimated_seconds)}</span>
                  </li>
                ))}
              </ol>
            )}
          </div>
        )}

        <div className="flex flex-wrap items-center gap-3 rounded-lg border px-3 py-2.5 text-sm">
          <Sparkles className="size-4 text-primary" />
          <div className="min-w-0 flex-1">
            <div className="font-medium">Clean up text with AI</div>
            <div className="text-xs text-muted-foreground">
              {ai?.available ? "Fixes translation English, stutters, symbols and site notes for smooth narration. The original is kept."
                : "Add DEEPSEEK_API_KEY to studio/.env and restart to enable. Basic cleanup still runs."}
            </div>
          </div>
          <Tip content={ai?.available ? (clean ? "On" : "Off") : "Not configured"}>
            <span><Switch checked={clean} disabled={!ai?.available} onCheckedChange={setClean} /></span>
          </Tip>
        </div>

        <DialogFooter className="flex-wrap">
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="outline" disabled={!text.trim() || !book || add.isPending} onClick={() => submit(false)}><Save />Save</Button>
          <Button disabled={!text.trim() || !book || add.isPending} onClick={() => submit(true)}>
            {add.isPending ? <Loader2 className="animate-spin" /> : <Play />}Save &amp; generate
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function AddChaptersButton({ bookId, size = "sm", variant = "default", label = "Add chapters" }:
  { bookId?: string; size?: "sm" | "default"; variant?: "default" | "outline"; label?: string }) {
  const [open, setOpen] = useState(false);
  return <>
    <Button size={size} variant={variant} onClick={() => setOpen(true)}><BookPlus />{label}</Button>
    {open && <AddChaptersDialog bookId={bookId} onClose={() => setOpen(false)} />}
  </>;
}
