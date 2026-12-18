import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { LogoMark, Wordmark } from "./Logo";
import { Activity, Database, FileText, KeyRound, FlaskConical, GitBranch, LayoutDashboard, Plus, Settings as SettingsIcon, ShieldAlert, Bot, List } from "lucide-react";
import { type AnalysisOut, type LlmStatus, type Page, get } from "../lib/api";
import { useAsync, useLocalStorage } from "../lib/hooks";
import { Pill, statusTone } from "./ui";

const link = ({ isActive }: { isActive: boolean }) =>
  `flex items-center gap-2 rounded px-2.5 py-1.5 text-[13px] ${isActive ? "bg-panel2 text-ink" : "text-muted hover:bg-panel hover:text-ink"}`;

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
  const items = [
    { to: scoped("migrations"), label: "Migration explorer", icon: Database },
    { to: scoped("dependencies"), label: "Dependency explorer", icon: GitBranch },
    { to: scoped("risk"), label: "Risk analysis", icon: ShieldAlert },
    { to: scoped("compatibility"), label: "Compatibility testing", icon: FlaskConical },
    { to: scoped("investigation"), label: "Agent investigation", icon: Bot },
    { to: scoped("report"), label: "Migration report", icon: FileText },
  ];
  const apiOk = !!health.data && !health.error;
  return (
    <div className="flex h-full">
      <aside className="flex w-60 shrink-0 flex-col border-r border-line bg-[#0b0e13]">
        <NavLink to="/" className="flex items-center gap-2.5 border-b border-line px-3 py-3 no-underline hover:bg-panel">
          <LogoMark size={28} />
          <div><Wordmark className="text-[15px]" /><div className="mt-1 text-[11px] text-faint">migration risk analysis</div></div>
        </NavLink>
        <nav className="flex-1 space-y-0.5 overflow-y-auto p-2">
          <NavLink to="/overview" end className={link}><LayoutDashboard className="size-4" />Overview</NavLink>
          <NavLink to="/new" className={link}><Plus className="size-4" />New analysis</NavLink>
          <NavLink to="/analyses" end className={link}><List className="size-4" />All analyses</NavLink>
          <div className="px-2.5 pb-1 pt-4 text-[11px] uppercase tracking-wider text-faint">Selected analysis</div>
          <select aria-label="Select analysis" value={current} onChange={(e) => e.target.value && nav(`/analyses/${e.target.value}/${loc.pathname.split("/")[3] || "risk"}`)}
            className="mb-1 w-full rounded border border-line2 bg-panel px-2 py-1.5 text-[12px] text-ink">
            <option value="">{list.loading ? "Loading…" : list.data?.items.length ? "Choose an analysis…" : "No analyses yet"}</option>
            {list.data?.items.map((a) => <option key={a.id} value={a.id}>{a.name.slice(0, 34)}</option>)}
          </select>
          {items.map((i) => <NavLink key={i.label} to={i.to} className={link}><i.icon className="size-4" />{i.label}</NavLink>)}
          <div className="pt-4"><NavLink to="/settings" className={link}><SettingsIcon className="size-4" />Settings</NavLink></div>
          <NavLink to="/admin" className={link}><KeyRound className="size-4" />Admin</NavLink>
        </nav>
        <div className="space-y-1 border-t border-line p-3 text-[12px]">
          <div className="flex items-center justify-between"><span className="text-muted">API</span>{health.loading ? <span className="text-faint">…</span> : <Pill t={apiOk ? "ok" : "bad"}>{apiOk ? "online" : "offline"}</Pill>}</div>
          <div className="flex items-center justify-between"><span className="text-muted">Local model</span>{llm.data ? <Pill t={statusTone(llm.data.status)}>{llm.data.status}</Pill> : <span className="text-faint">…</span>}</div>
          <div className="flex items-center justify-between"><span className="text-muted">Default mode</span><span>{llm.data?.configured_mode ?? "–"}</span></div>
        </div>
      </aside>
      <main className="min-w-0 flex-1 overflow-y-auto">
        {!health.loading && !apiOk && (
          <div className="flex items-center gap-2 border-b border-sev-critical/40 bg-sev-critical/10 px-4 py-2 text-sev-critical"><Activity className="size-4" />Cannot reach the API. Start the backend (see README) and reload.</div>
        )}
        <div className="mx-auto max-w-[1500px] p-5"><Outlet /></div>
      </main>
    </div>
  );
}

