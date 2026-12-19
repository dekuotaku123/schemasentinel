import { type KeyboardEvent, useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { LogoMark, Wordmark } from "./Logo";
import { Activity, KeyRound, Plus, Search, Settings as SettingsIcon } from "lucide-react";
import { type AnalysisOut, type LlmStatus, type Page, get } from "../lib/api";
import { useAsync, useLocalStorage } from "../lib/hooks";
import { relTime } from "../lib/format";
import { SeverityBadge } from "./ui";

const tag = ({ isActive }: { isActive: boolean }) => `chip text-[12.5px] ${isActive ? "active" : ""}`;

function Dot({ ok, label, value, title }: { ok: boolean | undefined; label: string; value: string; title?: string }) {
  const c = ok === undefined ? "bg-faint" : ok ? "bg-ok" : "bg-sev-medium";
  return (
    <span title={title} className="hidden items-center gap-1.5 rounded-md border border-line2 bg-panel px-2 py-1 text-[11.5px] lg:inline-flex">
      <span className={`size-1.5 rounded-full ${c}`} /><span className="text-faint">{label}</span><span className="font-medium text-ink">{value}</span>
    </span>
  );
}

/** Search box over the analyses: type to filter, arrows + Enter to open, Ctrl/Cmd+K to focus. */
function AnalysisSearch({ items }: { items: AnalysisOut[] }) {
  const nav = useNavigate();
  const ref = useRef<HTMLInputElement>(null);
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [hi, setHi] = useState(0);
  useEffect(() => {
    const on = (e: globalThis.KeyboardEvent) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); ref.current?.focus(); } };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, []);
  const hits = useMemo(() => {
    const t = q.trim().toLowerCase();
    return (t ? items.filter((a) => [a.name, a.status, a.overall_severity ?? "", a.repository_path ?? ""].some((s) => s.toLowerCase().includes(t))) : items).slice(0, 8);
  }, [q, items]);
  const go = (a: AnalysisOut) => { setOpen(false); setQ(""); ref.current?.blur(); nav(`/analyses/${a.id}/risk`); };
  const key = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "ArrowDown") { e.preventDefault(); setHi((h) => Math.min(h + 1, hits.length - 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setHi((h) => Math.max(h - 1, 0)); }
    else if (e.key === "Enter" && hits[hi]) go(hits[hi]);
    else if (e.key === "Escape") { setOpen(false); ref.current?.blur(); }
  };
  return (
    <div className="relative min-w-0 flex-1">
      <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-faint" />
      <input ref={ref} value={q} onChange={(e) => { setQ(e.target.value); setHi(0); setOpen(true); }} onFocus={() => setOpen(true)} onBlur={() => setTimeout(() => setOpen(false), 120)} onKeyDown={key}
        placeholder="Search analyses by name, status, severity or repository… (Ctrl K)" aria-label="Search analyses"
        className="w-full rounded-lg border border-line2 bg-panel py-2 pl-9 pr-3 text-[13.5px] text-ink placeholder:text-faint focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/15" />
      {open && (
        <div className="paper absolute inset-x-0 top-[calc(100%+6px)] z-40 max-h-[380px] overflow-y-auto p-1.5">
          {hits.length === 0 ? <div className="px-3 py-2 text-muted">{items.length ? "No analysis matches." : "No analyses yet."}</div> : hits.map((a, i) => (
            <button key={a.id} onMouseDown={(e) => e.preventDefault()} onClick={() => go(a)} onMouseEnter={() => setHi(i)}
              className={`flex w-full items-center gap-3 rounded-md px-2.5 py-1.5 text-left ${i === hi ? "bg-panel2" : ""}`}>
              <SeverityBadge s={a.overall_severity} />
              <span className="min-w-0 flex-1 truncate text-ink">{a.name}</span>
              <span className="text-[11.5px] text-faint">{relTime(a.created_at)}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export default function Layout() {
  const loc = useLocation();
  const nav = useNavigate();
  const m = loc.pathname.match(/^\/analyses\/([0-9a-f-]{36})/);
  const [last, setLast] = useLocalStorage<string>("ss.lastAnalysis", "");
  const current = m?.[1] ?? last;
  if (m && m[1] !== last) setLast(m[1]);
  const list = useAsync(() => get<Page<AnalysisOut>>("/analyses?limit=50"), [loc.pathname.startsWith("/analyses/") ? "in" : loc.pathname]);
  const llm = useAsync(() => get<LlmStatus>("/llm/status"), [], { poll: () => 30_000 });
  const health = useAsync(() => get<{ status: string }>("/health"), [], { poll: () => 15_000 });
  const scoped = (p: string) => (current ? `/analyses/${current}/${p}` : "/analyses");
  const tags = [
    { to: scoped("migrations"), label: "#Migrations" },
    { to: scoped("dependencies"), label: "#Dependencies" },
    { to: scoped("risk"), label: "#Risk" },
    { to: scoped("compatibility"), label: "#Compatibility" },
    { to: scoped("investigation"), label: "#Agent" },
    { to: scoped("report"), label: "#Report" },
  ];
  const apiOk = health.loading ? undefined : !!health.data && !health.error;
  return (
    <div className="flex min-h-full flex-col">
      <header className="mx-auto w-full max-w-[1500px] px-5 pt-5">
        <div className="flex items-center justify-between gap-4 border-b border-line2 pb-3">
          <Link to="/" className="flex items-center gap-2 no-underline" aria-label="SchemaSentinel home">
            <LogoMark size={34} /><Wordmark className="text-[26px]" />
          </Link>
          <div className="flex items-center gap-2">
            <Dot ok={apiOk} label="API" value={apiOk === undefined ? "…" : apiOk ? "online" : "offline"} />
            <Dot ok={llm.data ? llm.data.status === "ready" : undefined} label="Model" value={llm.data?.status ?? "…"} title={llm.data ? `${llm.data.model}` : undefined} />
            <Dot ok={true} label="Mode" value={llm.data?.configured_mode ?? "–"} />
            <NavLink to="/settings" title="Settings" className={({ isActive }) => `rounded-md p-2 ${isActive ? "bg-ink text-panel" : "text-muted hover:bg-panel2 hover:text-ink"}`}><SettingsIcon className="size-4" /></NavLink>
            <NavLink to="/admin" title="Admin" className={({ isActive }) => `rounded-md p-2 ${isActive ? "bg-ink text-panel" : "text-muted hover:bg-panel2 hover:text-ink"}`}><KeyRound className="size-4" /></NavLink>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2.5 py-3.5">
          <AnalysisSearch items={list.data?.items ?? []} />
          <select aria-label="Select analysis" value={current} onChange={(e) => e.target.value && nav(`/analyses/${e.target.value}/${loc.pathname.split("/")[3] || "risk"}`)}
            className="max-w-[260px] rounded-lg border border-line2 bg-panel px-2.5 py-2 text-[13px] text-ink focus:border-accent focus:outline-none">
            <option value="">{list.loading ? "Loading…" : list.data?.items.length ? "Pin an analysis…" : "No analyses yet"}</option>
            {list.data?.items.map((a) => <option key={a.id} value={a.id}>{a.name.slice(0, 40)}</option>)}
          </select>
          <Link to="/new" className="btn-orange px-4 py-2 text-[13.5px]"><Plus className="size-4" />New analysis</Link>
        </div>
        <nav className="flex flex-wrap items-center gap-2 border-b border-line2 pb-3.5">
          <NavLink to="/overview" end className={tag}>All pins</NavLink>
          <NavLink to="/analyses" end className={tag}>#Analyses</NavLink>
          <span className="mx-1 h-5 w-px bg-line2" />
          {tags.map((t) => <NavLink key={t.label} to={t.to} className={tag}>{t.label}</NavLink>)}
        </nav>
      </header>
      <main className="min-w-0 flex-1">
        {!health.loading && apiOk === false && (
          <div className="mx-auto mt-4 flex max-w-[1500px] items-center gap-2 px-5 text-sev-critical"><Activity className="size-4" />Cannot reach the API. Start the backend (see README) and reload.</div>
        )}
        <div className="mx-auto max-w-[1500px] p-5"><Outlet /></div>
      </main>
      <footer className="mx-auto w-full max-w-[1500px] px-5 pb-6">
        <div className="border-t border-line2 pt-3 text-center text-[12px] text-faint">
          Board: Schema Sentinel · deterministic by default · local model only · nothing leaves your machine
        </div>
      </footer>
    </div>
  );
}
