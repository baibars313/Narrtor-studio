import { useState } from "react";
import { Lock } from "lucide-react";
import { api } from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";

export default function LoginPage() {
  const [pw, setPw] = useState(""); const [err, setErr] = useState("");
  return (
    <div className="grid h-full place-items-center p-6">
      <Card className="w-full max-w-sm"><CardContent className="space-y-4 pt-6">
        <div className="flex items-center gap-2 text-lg font-semibold"><Lock className="size-5" />Narrator Studio</div>
        <form className="space-y-3" onSubmit={async e => { e.preventDefault(); try { await api("/api/auth/login", { method: "POST", json: { password: pw } }); location.href = "/"; } catch (x: any) { setErr(x.message); } }}>
          <Input type="password" autoFocus placeholder="Password" value={pw} onChange={e => setPw(e.target.value)} />
          {err && <div className="text-sm text-destructive">{err}</div>}
          <Button className="w-full" type="submit">Sign in</Button>
        </form>
      </CardContent></Card>
    </div>
  );
}
