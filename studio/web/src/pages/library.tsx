import { Youtube } from "@/components/icons";
import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { BookOpen, Headphones, Plus, Search } from "lucide-react";
import { api, useAction, useBooks, useVoices, type Book } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input, Label, Textarea } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Empty } from "@/components/ui/misc";
import { PageHeader } from "@/components/common";
import { fmtLong } from "@/lib/utils";

export default function Library() {
  const [q, setQ] = useState("");
  const { data: books = [], isLoading } = useBooks(q);
  const [open, setOpen] = useState(false);
  return (
    <>
      <PageHeader title="Library" subtitle="Books and stories. Each has its own chapters, voice, cover and YouTube playlist.">
        <div className="relative"><Search className="absolute left-2.5 top-2.5 size-4 text-muted-foreground" /><Input className="w-60 pl-8" placeholder="Search books…" value={q} onChange={e => setQ(e.target.value)} /></div>
        <Button onClick={() => setOpen(true)}><Plus />New book</Button>
      </PageHeader>
      {!isLoading && !books.length ? (
        <Empty icon={<BookOpen />} title={q ? "No books match" : "Your library is empty"}>
          {!q && <>Create a book, then paste or upload chapters. <Button variant="link" className="px-1" onClick={() => setOpen(true)}>Create your first book</Button></>}
        </Empty>
      ) : (
        <div className="grid grid-cols-2 gap-5 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5">
          {books.map(b => <BookCard key={b.id} b={b} />)}
        </div>
      )}
      <BookDialog open={open} onOpenChange={setOpen} />
    </>
  );
}

export function Cover({ b, className = "" }: { b: Pick<Book, "id" | "title" | "has_cover" | "updated_at">; className?: string }) {
  return b.has_cover
    ? <img src={`/api/books/${b.id}/cover?t=${Math.round(b.updated_at)}`} alt="" className={`aspect-[3/4] w-full rounded-lg object-cover shadow-md ${className}`} />
    : <div className={`grid aspect-[3/4] w-full place-items-center rounded-lg bg-gradient-to-br from-primary/40 via-primary/15 to-secondary p-4 text-center font-semibold leading-snug shadow-md ${className}`}>{b.title}</div>;
}

function BookCard({ b }: { b: Book }) {
  const pct = b.chapters ? (100 * b.done) / b.chapters : 0;
  return (
    <Link to={`/books/${b.id}`} className="group">
      <div className="transition-transform group-hover:-translate-y-1"><Cover b={b} /></div>
      <div className="mt-2.5 truncate font-medium">{b.title}</div>
      <div className="truncate text-xs text-muted-foreground">{b.author || "—"}</div>
      <div className="mt-2 h-1 overflow-hidden rounded-full bg-secondary"><div className="h-full bg-success" style={{ width: `${pct}%` }} /></div>
      <div className="mt-1.5 flex items-center gap-3 text-[11.5px] text-muted-foreground tabular">
        <span>{b.done}/{b.chapters} ch</span>
        <span className="flex items-center gap-1"><Headphones className="size-3" />{fmtLong(b.audio_seconds)}</span>
        {b.uploaded > 0 && <span className="flex items-center gap-1"><Youtube className="size-3" />{b.uploaded}</span>}
        {b.active > 0 && <span className="text-primary">● {b.active} active</span>}
      </div>
    </Link>
  );
}

export function BookDialog({ open, onOpenChange, book }: { open: boolean; onOpenChange: (o: boolean) => void; book?: Book }) {
  const nav = useNavigate();
  const { data: v } = useVoices();
  const [f, setF] = useState(() => ({
    title: book?.title || "", author: book?.author || "", description: book?.description || "",
    speaker: book?.speaker || "Aiden", language: book?.language || "English", instruct: book?.instruct ?? "A calm, composed male narrator reading an audiobook. Clear articulation, steady medium pace, warm and even tone.", temperature: book?.temperature ?? 0.6,
    yt_niche: book?.yt_niche || "",
  }));
  const set = (k: string, val: any) => setF(p => ({ ...p, [k]: val }));
  const save = useAction(() => book ? api(`/api/books/${book.id}`, { method: "PATCH", json: f }) : api("/api/books", { method: "POST", json: f }),
    book ? "Saved" : "Book created");
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader><DialogTitle>{book ? "Edit book" : "New book"}</DialogTitle><DialogDescription>Voice settings here are the defaults for new chapters.</DialogDescription></DialogHeader>
        <form className="grid gap-3" onSubmit={e => { e.preventDefault(); save.mutate(undefined, { onSuccess: (r: any) => { onOpenChange(false); if (!book) nav(`/books/${r.id}`); } }); }}>
          <Label>Title<Input required value={f.title} onChange={e => set("title", e.target.value)} placeholder="The Lighthouse Keeper" autoFocus /></Label>
          <Label>Author<Input value={f.author} onChange={e => set("author", e.target.value)} /></Label>
          <Label>Description<Textarea rows={3} value={f.description} onChange={e => set("description", e.target.value)} placeholder="Used for the YouTube playlist and public page" /></Label>
          <div className="grid grid-cols-2 gap-3">
            <Label>Voice<Select value={f.speaker} onValueChange={x => set("speaker", x)} options={v?.speakers || [f.speaker]} /></Label>
            <Label>Language<Select value={f.language} onValueChange={x => set("language", x)} options={v?.languages || [f.language]} /></Label>
          </div>
          <Label>YouTube niche (search phrase for AI titles &amp; tags)<Input value={f.yt_niche} onChange={e => set("yt_niche", e.target.value)} placeholder="e.g. xianxia cultivation audiobook" /></Label>
          <Label>Narration style<Input value={f.instruct} onChange={e => set("instruct", e.target.value)} placeholder="e.g. Calm, warm audiobook narration" /></Label>
          <DialogFooter><Button type="button" variant="outline" onClick={() => onOpenChange(false)}>Cancel</Button><Button type="submit" disabled={save.isPending}>{book ? "Save" : "Create book"}</Button></DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
