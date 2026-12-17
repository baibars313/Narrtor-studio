import { Youtube } from "@/components/icons";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { CheckCircle2, Copy, ExternalLink, LogOut, Sparkles, Unplug } from "lucide-react";
import { Switch } from "@/components/ui/misc";
import { fmtNum } from "@/lib/utils";
import { toast } from "sonner";
import { useQueryClient } from "@tanstack/react-query";
import { api, useAction, useSettings, useStatus, useYT } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input, Label, Textarea } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { PageHeader } from "@/components/common";

export default function SettingsPage() {
  const { data: yt } = useYT();
  const { data: st } = useSettings();
  const { data: status } = useStatus();
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [client, setClient] = useState({ client_id: "", client_secret: "", json_blob: "" });
  const [gen, setGen] = useState<any>({ stream_threshold: 60, loudness_target: -16, voice_tone: 1, narration_speed: 1.25, video_encoder: "libx264", auto_cleanup: true });
  const setAuto = useAction((on: boolean) => api("/api/settings", { method: "PATCH", json: { auto_cleanup: on } }), (r: any) => r.auto_cleanup ? "AI cleanup on" : "AI cleanup off");
  useEffect(() => { if (st) setGen(st as any); }, [st]);
  useEffect(() => {
    if (params.get("yt") === "connected") { toast.success("YouTube connected"); setParams({}); }
    if (params.get("yt_error")) { toast.error(`YouTube connection failed: ${params.get("yt_error")}`); setParams({}); }
  }, [params]);
  const saveClient = useAction(() => api("/api/youtube/client", { method: "POST", json: client }), "OAuth client saved");
  const disconnect = useAction(() => api("/api/youtube/disconnect", { method: "POST" }), "Disconnected");
  const remasterAll = useAction(() => api("/api/remaster", { method: "POST" }), r => `Remastering ${r.queued} chapter(s) in the background`);
  const saveGen = useAction(() => api("/api/settings", { method: "PATCH", json: gen }), "Settings saved");
  const logout = useAction(() => api("/api/auth/logout", { method: "POST" }));

  return (
    <>
      <PageHeader title="Settings" subtitle="YouTube connection, audio and video defaults.">
        {status?.password_required && <Button variant="outline" onClick={() => logout.mutate(undefined, { onSuccess: () => location.href = "/login" })}><LogOut />Log out</Button>}
      </PageHeader>
      <div className="grid gap-6 lg:grid-cols-2">
        <ChannelCard />
        <Card>
          <CardHeader><CardTitle className="flex items-center gap-2"><Youtube className="size-5 text-red-500" />YouTube channel</CardTitle>
            <CardDescription>Connect once; Studio then renders and uploads videos to your channel and keeps a playlist per book.</CardDescription></CardHeader>
          <CardContent className="space-y-5">
            {yt?.connected ? (
              <div className="flex items-center gap-3 rounded-lg border p-3">
                {yt.channel?.thumbnail && <img src={yt.channel.thumbnail} className="size-10 rounded-full" alt="" />}
                <div className="flex-1"><div className="flex items-center gap-1.5 font-medium"><CheckCircle2 className="size-4 text-success" />{yt.channel?.title || "Connected"}</div>
                  <div className="text-xs text-muted-foreground">{yt.channel ? `${yt.channel.subscribers ?? "?"} subscribers · ${yt.channel.videos ?? "?"} videos` : "No channel found on this account"}</div></div>
                <Button variant="outline" size="sm" onClick={() => disconnect.mutate()}><Unplug />Disconnect</Button>
              </div>
            ) : (
              <>
                <ol className="list-decimal space-y-1.5 pl-5 text-sm text-muted-foreground">
                  <li>Open <a className="text-primary underline" href="https://console.cloud.google.com/apis/library/youtube.googleapis.com" target="_blank" rel="noreferrer">Google Cloud console <ExternalLink className="inline size-3" /></a>, create a project and <b>enable YouTube Data API v3</b>.</li>
                  <li>Configure the <b>OAuth consent screen</b> (External) and add your Google account as a <b>test user</b>.</li>
                  <li>Credentials → Create <b>OAuth client ID</b> → type <b>Web application</b> → add this <b>Authorized redirect URI</b>:</li>
                </ol>
                <div className="flex items-center gap-2"><code className="flex-1 truncate rounded bg-secondary px-2 py-1.5 text-xs">{yt?.redirect_uri}</code>
                  <Button size="sm" variant="ghost" onClick={() => { navigator.clipboard.writeText(yt?.redirect_uri || ""); toast.success("Copied"); }}><Copy /></Button></div>
                <p className="text-xs text-muted-foreground">Open Studio at the same address you register (e.g. <code>http://localhost:8010</code> vs <code>127.0.0.1</code> are different to Google).</p>
                <div className="grid gap-3">
                  <Label>Client ID<Input value={client.client_id} placeholder={yt?.client_id || "xxxx.apps.googleusercontent.com"} onChange={e => setClient({ ...client, client_id: e.target.value })} /></Label>
                  <Label>Client secret<Input type="password" value={client.client_secret} onChange={e => setClient({ ...client, client_secret: e.target.value })} /></Label>
                  <Label>…or paste the downloaded client_secret.json<Textarea rows={2} value={client.json_blob} onChange={e => setClient({ ...client, json_blob: e.target.value })} /></Label>
                  <div className="flex gap-2">
                    <Button variant="outline" onClick={() => saveClient.mutate()}>Save client</Button>
                    <Button asChild disabled={!yt?.configured}><a href={yt?.configured ? "/api/youtube/connect" : undefined}><Youtube />Connect YouTube</a></Button>
                  </div>
                </div>
              </>
            )}
            <p className="text-xs text-muted-foreground">Unverified Google projects can only upload <b>private</b> videos and get ~6 uploads/day of quota. Request the YouTube API audit for public uploads.</p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader><CardTitle>Audio & video</CardTitle><CardDescription>Applies to new masters and renders.</CardDescription></CardHeader>
          <CardContent className="space-y-4">
            <Label>Live listening threshold (seconds of audio before “Listen live” is offered)<Input type="number" min={0} max={600} value={gen.stream_threshold} onChange={e => setGen({ ...gen, stream_threshold: +e.target.value })} /></Label>
            <Label>Loudness target (LUFS)<Select value={String(gen.loudness_target)} onValueChange={v => setGen({ ...gen, loudness_target: +v })}
              options={[{ value: "-14", label: "-14 LUFS (YouTube/streaming loud)" }, { value: "-16", label: "-16 LUFS (podcast/spoken word, recommended)" }, { value: "-18", label: "-18 LUFS (audiobook, quieter)" }, { value: "-19", label: "-19 LUFS (ACX-style)" }]} /></Label>
            <Label>Voice tone (takes the sharp, hissy edge off S/T sounds)<Select value={String(gen.voice_tone ?? 1)} onValueChange={v => setGen({ ...gen, voice_tone: +v })}
              options={[{ value: "0", label: "Raw model output" }, { value: "1", label: "Soft (recommended)" }, { value: "1.5", label: "Extra soft / warm" }]} /></Label>
            <Label>Narration speed (pitch kept; applied when mastering, no regeneration)<Select value={String(gen.narration_speed ?? 1.25)} onValueChange={v => setGen({ ...gen, narration_speed: +v })}
              options={[{ value: "1", label: "1.0× (model pace, ~143 words/min)" }, { value: "1.1", label: "1.1× (~157 words/min)" }, { value: "1.15", label: "1.15× (~164 words/min)" }, { value: "1.2", label: "1.2× (~172 words/min)" }, { value: "1.25", label: "1.25× (~179 words/min, recommended)" }, { value: "1.3", label: "1.3× (~186 words/min)" }]} /></Label>
            <p className="-mt-2 text-xs text-muted-foreground">Changing it updates every chapter still on the old speed that isn’t on YouTube yet, and remasters the finished ones.</p>
            <Label>Video encoder<Select value={gen.video_encoder} onValueChange={v => setGen({ ...gen, video_encoder: v as any })}
              options={[{ value: "libx264", label: "CPU x264 (best compatibility)" }, { value: "h264_nvenc", label: "NVIDIA NVENC (faster waveform videos)" }]} /></Label>
            <div className="flex flex-wrap gap-2">
              <Button onClick={() => saveGen.mutate()}>Save</Button>
              <Button variant="outline" onClick={() => saveGen.mutate(undefined, { onSuccess: () => remasterAll.mutate() })}>Save &amp; remaster every chapter</Button>
            </div>
          </CardContent>
        </Card>

        <Card className="lg:col-span-2">
          <CardHeader><CardTitle className="flex items-center gap-2"><Sparkles className="size-5 text-primary" />AI text cleanup</CardTitle>
            <CardDescription>Before narration, pasted chapters are cleaned by DeepSeek: translation English, stutters, symbols, site notes and names are fixed for the ear. The original text is always kept.</CardDescription></CardHeader>
          <CardContent className="space-y-4 text-sm">
            <label className="flex cursor-pointer items-center justify-between gap-4 rounded-lg border p-3">
              <div><div className="font-medium">Clean new chapters automatically</div>
                <div className="text-xs text-muted-foreground">{status?.cleanup.available ? "On by default. You can still switch it off per paste." : "DEEPSEEK_API_KEY is missing in studio/.env, so only the basic (rule-based) cleanup runs."}</div></div>
              <Switch checked={!!st?.auto_cleanup && !!status?.cleanup.available} disabled={!status?.cleanup.available} onCheckedChange={on => setAuto.mutate(on)} />
            </label>
            <label className="flex cursor-pointer items-center justify-between gap-4 rounded-lg border p-3">
              <div><div className="font-medium">Write YouTube title, description &amp; tags with AI</div>
                <div className="text-xs text-muted-foreground">When a chapter is uploaded with empty details. Uses niche research from your YouTube API key ({status?.youtube_api_key ? "found" : "missing: YOUTUBE_API_KEY"}), adds chapter timestamps for merged chapters.</div></div>
              <Switch checked={!!st?.yt_auto_meta} disabled={!status?.cleanup.available} onCheckedChange={on => api("/api/settings", { method: "PATCH", json: { yt_auto_meta: on } }).then(() => { qc.invalidateQueries(); toast.success(on ? "AI metadata on" : "AI metadata off"); })} />
            </label>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <Info k="Provider" v={status?.cleanup.available ? "DeepSeek · connected" : "not configured"} />
              <Info k="Model" v={`${status?.cleanup.model ?? "–"} · thinking ${status?.cleanup.reasoning === "off" ? "off (cheapest)" : status?.cleanup.reasoning}`} />
              <Info k="Requests this session" v={status?.cleanup.calls ?? 0} />
              <Info k="Tokens this session" v={status ? `${fmtNum(status.cleanup.prompt_tokens)} in · ${fmtNum(status.cleanup.completion_tokens)} out` : "–"} />
            </div>
            <p className="text-xs text-muted-foreground">Change the model or effort in <code>studio/.env</code>: <code>DEEPSEEK_MODEL</code>, <code>DEEPSEEK_REASONING</code> (off, low, high), then restart.</p>
          </CardContent>
        </Card>

        <Card className="lg:col-span-2">
          <CardHeader><CardTitle>System</CardTitle></CardHeader>
          <CardContent className="grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
            <Info k="Model" v={status?.engine === "ready" ? "Qwen3-TTS 1.7B CustomVoice" : status?.engine} />
            <Info k="Fast engine" v={status?.fast ? "on (CUDA graphs + static KV cache)" : "off"} />
            <Info k={status?.stream ? "GPU slots (sentences at once)" : "Batch size"} v={status?.batch_size} />
            <Info k="GPU" v={status?.gpu ? `${status.gpu.name} · ${status.gpu.used_gb}/${status.gpu.total_gb} GB` : "–"} />
          </CardContent>
        </Card>
      </div>
    </>
  );
}
const Info = ({ k, v }: { k: string; v: any }) => <div className="rounded-lg bg-secondary/50 p-3"><div className="text-xs text-muted-foreground">{k}</div><div className="mt-0.5 font-medium">{v ?? "–"}</div></div>;

function ChannelCard() {
  const [c, setC] = useState<Record<string, string>>({});
  useEffect(() => { api<Record<string, string>>("/api/channel").then(setC); }, []);
  const save = useAction(() => api("/api/channel", { method: "PUT", json: c }), "Channel profile saved");
  const f = (k: string) => ({ value: c[k] || "", onChange: (e: any) => setC({ ...c, [k]: e.target.value }) });
  const copy = (k: string) => { navigator.clipboard.writeText(c[k] || ""); toast.success("Copied"); };
  return (
    <Card className="lg:col-span-2">
      <CardHeader><CardTitle className="flex items-center gap-2"><Sparkles className="size-5 text-primary" />Channel profile</CardTitle>
        <CardDescription>The AI uses this in every title, description and pinned comment so the channel reads as one brand.</CardDescription></CardHeader>
      <CardContent className="grid gap-4 md:grid-cols-[1fr_280px]">
        <div className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <Label>Channel name<Input {...f("name")} /></Label>
            <Label>Tagline<Input {...f("tagline")} /></Label>
          </div>
          <Label>Upload schedule line<Input {...f("schedule")} placeholder="New chapters every day" /></Label>
          <Label><span className="flex justify-between">About text (paste into YouTube → Customization → Basic info)<button type="button" className="text-xs text-primary" onClick={() => copy("about")}><Copy className="inline size-3" /> copy</button></span><Textarea rows={6} {...f("about")} /></Label>
          <Label><span className="flex justify-between">Channel keywords (YouTube → Settings → Channel)<button type="button" className="text-xs text-primary" onClick={() => copy("keywords")}><Copy className="inline size-3" /> copy</button></span><Textarea rows={3} {...f("keywords")} /></Label>
          <Label>Links added to every description (Discord, Patreon…)<Textarea rows={2} {...f("links")} /></Label>
          <Button onClick={() => save.mutate()}>Save profile</Button>
        </div>
        <div className="space-y-3 text-xs text-muted-foreground">
          <a href="/api/channel/avatar.png" target="_blank" rel="noreferrer"><img src="/api/channel/avatar.png" className="w-32 rounded-full border" alt="Channel picture" /></a>
          <div>Profile picture 800×800 (click to open, then save)</div>
          <a href="/api/channel/banner.png" target="_blank" rel="noreferrer"><img src="/api/channel/banner.png" className="w-full rounded-lg border" alt="Channel banner" /></a>
          <div>Banner 2560×1440, text inside the mobile safe area</div>
        </div>
      </CardContent>
    </Card>
  );
}
