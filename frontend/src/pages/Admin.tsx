import { type FormEvent, useEffect, useState } from "react";
import { Cpu, KeyRound, Loader2, LogOut, Power, ShieldCheck, Sparkles } from "lucide-react";
import { type AdminLlm, ApiFailure, adminGet, adminPut } from "../lib/api";
import { relTime } from "../lib/format";
import { ErrorBox, Notice, PageHeader, Panel, StatusPill } from "../components/ui";

const TOKEN_KEY = "ss.adminToken"; // sessionStorage: forgotten when the browser tab/session closes

function SignIn({ onSignedIn }: { onSignedIn: (token: string) => void }) {
  const [pw, setPw] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<ApiFailure | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true); setErr(null);
    try {
      await adminGet("/session", pw);
      sessionStorage.setItem(TOKEN_KEY, pw);
      onSignedIn(pw);
    } catch (ex) {
      setErr(ex as ApiFailure);
    } finally { setBusy(false); }
  };
  return (
    <div className="mx-auto mt-10 max-w-sm">
      <div className="rounded-xl border border-line bg-panel p-6">
        <div className="mb-5 flex items-center gap-3">
          <span className="inline-flex size-10 items-center justify-center rounded-lg border border-accent/40 bg-accent/10"><KeyRound className="size-5 text-accent" /></span>
          <div><div className="text-[15px] font-semibold">Administrator sign-in</div><div className="text-[12px] text-muted">Enter the admin password (SS_ADMIN_TOKEN).</div></div>
        </div>
        <form onSubmit={submit} className="space-y-3">
          <input type="password" autoFocus autoComplete="current-password" value={pw} onChange={(e) => setPw(e.target.value)} placeholder="Admin password"
            aria-label="Admin password" className="w-full rounded-md border border-line2 bg-bg px-3 py-2 text-[13px] text-ink outline-none focus:border-accent" />
          {err && <ErrorBox error={err} />}
          <button type="submit" disabled={!pw || busy}
            className="flex w-full items-center justify-center gap-2 rounded-md border border-accent/60 bg-accent/15 px-3 py-2 text-[13px] font-semibold text-accent hover:bg-accent/25">
            {busy && <Loader2 className="size-4 animate-spin" />}Sign in
          </button>
        </form>
      </div>
    </div>
  );
}

function Switch({ on, busy, onToggle }: { on: boolean; busy: boolean; onToggle: () => void }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label="LLM requests" disabled={busy} onClick={onToggle}
      className={`relative inline-flex h-12 w-24 shrink-0 items-center rounded-full border transition-colors duration-300 ${on ? "border-ok/60 bg-ok/25" : "border-line2 bg-panel2"}`}>
      <span className={`inline-flex size-10 items-center justify-center rounded-full shadow-lg transition-all duration-300 ${on ? "translate-x-[50px] bg-ok text-[#05140c]" : "translate-x-[3px] bg-line2 text-muted"}`}>
        {busy ? <Loader2 className="size-5 animate-spin" /> : <Power className="size-5" strokeWidth={2.5} />}
      </span>
    </button>
  );
}

function LlmPanel({ token, onSignOut }: { token: string; onSignOut: () => void }) {
  const [data, setData] = useState<AdminLlm | null>(null);
  const [err, setErr] = useState<ApiFailure | null>(null);
  const [busy, setBusy] = useState(false);

  const load = async () => {
    try { setData(await adminGet<AdminLlm>("/llm", token)); setErr(null); }
    catch (ex) { const f = ex as ApiFailure; if (f.status === 401) onSignOut(); else setErr(f); }
  };
  useEffect(() => { load(); const t = window.setInterval(load, 10_000); return () => clearInterval(t); }, [token]); // eslint-disable-line react-hooks/exhaustive-deps

  const toggle = async () => {
    if (!data) return;
    setBusy(true);
    try { setData(await adminPut<AdminLlm>("/llm", token, { enabled: !data.enabled })); setErr(null); }
    catch (ex) { const f = ex as ApiFailure; if (f.status === 401) onSignOut(); else setErr(f); }
    finally { setBusy(false); }
  };

  if (!data) return err ? <ErrorBox error={err} retry={load} /> : <div className="flex items-center gap-2 p-6 text-muted"><Loader2 className="size-4 animate-spin" />Loading…</div>;
  const on = data.enabled;
  return (
    <div className="space-y-4">
      {err && <ErrorBox error={err} retry={load} />}
      <section className={`relative overflow-hidden rounded-xl border p-6 transition-colors duration-500 ${on ? "border-ok/40 bg-gradient-to-br from-ok/10 via-panel to-panel" : "border-line bg-panel"}`}>
        <div className="flex flex-wrap items-center justify-between gap-6">
          <div className="flex items-start gap-4">
            <span className={`mt-0.5 inline-flex size-12 items-center justify-center rounded-xl border ${on ? "border-ok/50 bg-ok/15 text-ok" : "border-line2 bg-panel2 text-faint"}`}>
              <Sparkles className="size-6" />
            </span>
            <div>
              <div className="text-[12px] font-semibold uppercase tracking-wider text-muted">LLM requests</div>
              <div className={`mt-0.5 text-[26px] font-semibold leading-tight ${on ? "text-ok" : "text-ink"}`}>{on ? "On" : "Off"}</div>
              <p className="mt-1 max-w-xl text-[13px] text-muted">
                {on
                  ? <>Live-mode runs send requests to <span className="mono text-ink">{data.model}</span>. Turn this off before you shut your laptop down.</>
                  : <>No request of any kind is sent to the model, not even a status check. Live runs stop with <span className="mono text-ink">LLM_UNAVAILABLE</span>; deterministic analysis works normally.</>}
              </p>
            </div>
          </div>
          <Switch on={on} busy={busy} onToggle={toggle} />
        </div>
      </section>

      <div className="grid gap-4 md:grid-cols-2">
        <Panel title="Model connection">
          <dl className="space-y-1.5 text-[13px]">
            <div className="flex gap-3"><dt className="w-28 text-muted">Status</dt><dd><StatusPill s={data.status} /></dd></div>
            <div className="flex gap-3"><dt className="w-28 text-muted">Model</dt><dd className="mono">{data.model}</dd></div>
            <div className="flex gap-3"><dt className="w-28 text-muted">Detail</dt><dd className="flex-1 text-muted">{data.detail}</dd></div>
          </dl>
          {on && data.status !== "ready" && <div className="mt-3"><Notice kind="warn">The switch is on but the model is not usable: is your laptop awake with Ollama running? Live runs will stop with LLM_UNAVAILABLE until it is.</Notice></div>}
        </Panel>
        <Panel title="Switch">
          <dl className="space-y-1.5 text-[13px]">
            <div className="flex gap-3"><dt className="w-28 text-muted">Last changed</dt><dd>{data.changed_at ? <span title={data.changed_at}>{relTime(data.changed_at)}</span> : <span className="text-faint">never (configured default)</span>}</dd></div>
            <div className="flex gap-3"><dt className="w-28 text-muted">Source</dt><dd>{data.source === "stored" ? "set by an administrator (kept across restarts)" : "SS_LLM_ENABLED default"}</dd></div>
            <div className="flex gap-3"><dt className="w-28 text-muted">Applies to</dt><dd className="flex items-center gap-1.5"><Cpu className="size-3.5 text-faint" />live mode only</dd></div>
          </dl>
        </Panel>
      </div>
    </div>
  );
}

export default function Admin() {
  const [token, setToken] = useState<string>(() => sessionStorage.getItem(TOKEN_KEY) ?? "");
  const signOut = () => { sessionStorage.removeItem(TOKEN_KEY); setToken(""); };
  return (
    <div>
      <PageHeader title="Admin" subtitle="Controls that only the administrator can change."
        actions={token ? <button onClick={signOut} className="inline-flex items-center gap-1.5 rounded border border-line2 bg-panel2 px-2.5 py-1 text-[12px] text-ink hover:bg-line"><LogOut className="size-3.5" />Sign out</button> : <ShieldCheck className="size-5 text-faint" />} />
      {token ? <LlmPanel token={token} onSignOut={signOut} /> : <SignIn onSignedIn={setToken} />}
    </div>
  );
}
