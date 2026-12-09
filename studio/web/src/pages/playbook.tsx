import { AlertTriangle, BadgeDollarSign, CalendarClock, Clapperboard, Image, Mic, Search, Sparkles } from "lucide-react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { PageHeader } from "@/components/common";

const SECTIONS: { icon: React.ReactNode; title: string; items: (string | [string, string])[] }[] = [
  { icon: <Mic />, title: "Narration that sounds like a good audiobook", items: [
    ["Steady settings", "Voice Aiden, language English (never Auto), expressiveness 0.6, and a style written only in positive words (“A calm, composed male narrator…”). Ryan is the model’s dynamic voice and whispers about a quarter of the time; naming “whispering” in the style makes it more likely, not less."],
    ["Automatic retakes", "Every segment is checked for whispering, loudness jumps and rushed or dragging pace against the rest of the chapter, and re-generated once if it sounds off."],
    ["One voice per book", "Keep the same voice for the whole series; listeners notice changes. Set it on the book, not per chapter."],
    ["Clean text first", "AI cleanup fixes translation English, stutters and site notes. Read a chapter in the Read view before generating a long batch."],
    ["Loudness", "−16 LUFS spoken-word master; YouTube plays it at the right level with no pumping."],
  ]},
  { icon: <Clapperboard />, title: "Video formats and length", items: [
    ["Daily chapter (10–20 min)", "One chapter per video, every day at the same hour. Best for search (“<novel> chapter 312”) and for subscribers who follow along."],
    ["Compilation (2–4 hours)", "10–20 chapters merged with timestamps. Best for watch time: people play them while working or sleeping. Use Merge & upload."],
    ["Avoid 6 h+ as your main format", "Very long videos take YouTube hours to process and in HD, and a single problem ruins a whole day of content. Split big arcs into 2–4 h parts."],
    ["Shorts", "A 30–60 s cliffhanger clip (vertical) pointing to the full chapter brings new viewers; post one per compilation."],
  ]},
  { icon: <Search />, title: "Titles, description, tags (what the algorithm reads)", items: [
    ["Title", "Novel name + chapter numbers + one concrete hook: “Heaven Swallowing Chaos Sutra Ch. 285 | Soul Power Awakens | Audiobook”. 60–90 characters."],
    ["First 150 characters", "Shown in search: repeat the novel name, “chapter …”, “audiobook” and the hook. Studio’s AI writes this line first."],
    ["Description", "Hook, spoiler-light summary with character and technique names, timestamps, previous-episode and playlist links, AI disclosure, 3 hashtags."],
    ["Tags", "Matter least; novel name, short form, main characters, genre (xianxia, cultivation). Studio uses your niche research for them."],
    ["Playlists", "One playlist per book, in order. Viewers binge it and YouTube recommends the next video automatically."],
  ]},
  { icon: <Image />, title: "Thumbnails", items: [
    ["2–4 words, huge", "Readable on a phone: yellow/white heavy letters with a black outline, chapter badge top-left. Studio makes these automatically."],
    ["Same layout every time", "A consistent look makes your videos recognisable in the feed. Change only the art and the headline."],
    ["Custom thumbnails", "Need a phone-verified channel (YouTube Studio → Settings → Channel → Feature eligibility)."],
  ]},
  { icon: <CalendarClock />, title: "Schedule and growth", items: [
    ["Consistency beats volume", "Same time every day. Use Upload → Schedule with “one every 24 hours” to queue a week in advance."],
    ["Engagement", "Pin the AI’s comment question; reply to early comments in the first hour. End screen: next episode + playlist."],
    ["Watch the numbers", "Stats page: views per video. In YouTube Studio look at CTR (aim for 4–8 %) and average view duration; change thumbnails that stay under 3 %."],
  ]},
  { icon: <BadgeDollarSign />, title: "Monetisation", items: [
    ["Partner Program", "Ads need roughly 1,000 subscribers plus 4,000 public watch hours in 12 months (or 10M Shorts views in 90 days). Check YouTube’s current numbers in YouTube Studio → Earn."],
    ["AI disclosure", "Keep “Disclose AI voice” on. Realistic synthetic media must be labelled; it does not block monetisation."],
    ["Add your own value", "YouTube rejects “reused” or mass-produced repetitive content. A consistent channel intro, recap segments, your own commentary and good packaging help show it is a curated product."],
  ]},
];

export default function PlaybookPage() {
  return (
    <>
      <PageHeader title="Playbook" subtitle="Best practices for narrated Chinese web novel / manhua channels: sound, packaging, schedule, monetisation." />
      <Card className="mb-6 border-warning/40 bg-warning/5">
        <CardContent className="flex gap-3 text-sm">
          <AlertTriangle className="mt-0.5 size-5 shrink-0 text-warning" />
          <div><b>Rights first.</b> Translated web novels are copyrighted by the author, the publisher and usually the translator.
            Uploading them without permission can get Content ID claims, strikes, and a rejected Partner Program application.
            Use novels you have a licence or written permission for, public-domain works, or original stories, before you invest in a big channel.</div>
        </CardContent>
      </Card>
      <div className="grid gap-6 lg:grid-cols-2">
        {SECTIONS.map(sec => (
          <Card key={sec.title}>
            <CardHeader><CardTitle className="flex items-center gap-2 [&_svg]:size-5 [&_svg]:text-primary">{sec.icon}{sec.title}</CardTitle></CardHeader>
            <CardContent className="space-y-3 text-sm">
              {sec.items.map((it, i) => Array.isArray(it)
                ? <div key={i}><div className="font-medium">{it[0]}</div><div className="text-muted-foreground">{it[1]}</div></div>
                : <p key={i}>{it}</p>)}
            </CardContent>
          </Card>
        ))}
        <Card className="lg:col-span-2"><CardContent className="flex gap-3 text-sm text-muted-foreground"><Sparkles className="size-5 shrink-0 text-primary" />
          These rules are also built into Studio: calm narration defaults, automatic retakes, the AI title/description/tag writer, thumbnails, playlists and scheduled uploads.</CardContent></Card>
      </div>
    </>
  );
}
