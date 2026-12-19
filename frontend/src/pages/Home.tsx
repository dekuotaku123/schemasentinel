import { type CSSProperties, type ReactNode, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, ArrowUpRight, Check, FileCode2, FlaskConical, GitBranch, ShieldAlert, Workflow } from "lucide-react";
import { type AnalysisOut, type LlmStatus, type Page, get } from "../lib/api";
import { useAsync } from "../lib/hooks";
import { LogoMark } from "../components/Logo";
import { AgentBlueprint, ImpactMap, PinTitle, RULES, TerminalChrome, ToolsGrid } from "../components/board";
import "./home.css";

/* ------------------------------------------------------------------------------------------------------------------------
 * Demo scenarios shown in the terminal pin. SQL is copied verbatim from demo-repository/scenarios. Severities, rules and
 * sandbox outcomes match tests/end_to_end/expected/scenarios.json; nothing here is invented.
 * ---------------------------------------------------------------------------------------------------------------------- */
type Tone = "crit" | "high" | "low" | "ok" | "bad" | "plan";
interface Line { tag: string; tone: Tone; text: ReactNode }
interface Scenario { id: string; label: string; file: string; sql: string; severity: string; sevTone: Tone; lines: Line[] }

const SCENARIOS: Scenario[] = [
  {
    id: "02", label: "Drop column", file: "02_drop_column/001_drop_email.sql", sql: "ALTER TABLE users DROP COLUMN email;", severity: "CRITICAL", sevTone: "crit",
    lines: [
      { tag: "SS-R001", tone: "crit", text: <>Dropped column <b>users.email</b> is still used by application code</> },
      { tag: "BREAKS", tone: "bad", text: <>UserRepository.get_by_email <span className="opacity-60">user_repository.py:15</span></> },
      { tag: "BREAKS", tone: "bad", text: <>OrderRepository.totals_with_email <span className="opacity-60">order_repository.py:29</span></> },
      { tag: "SANDBOX", tone: "ok", text: <>Statement <b>EXECUTED</b>. It ran, which does not make it safe.</> },
    ],
  },
  {
    id: "04", label: "Required column", file: "04_required_column/001_add_order_status.sql", sql: "ALTER TABLE orders ADD COLUMN status VARCHAR(30) NOT NULL;", severity: "HIGH", sevTone: "high",
    lines: [
      { tag: "SS-R006", tone: "high", text: <>Required column added with <b>no default</b> to a table that has rows</> },
      { tag: "SANDBOX", tone: "bad", text: <>Statement <b>FAILED</b>, SQLSTATE 23502 (not_null_violation)</> },
      { tag: "PLAN", tone: "plan", text: <>Add it nullable, backfill, then <b>SET NOT NULL</b></> },
    ],
  },
  {
    id: "01", label: "Safe addition", file: "01_safe_addition/001_add_nickname.sql", sql: "ALTER TABLE users ADD COLUMN nickname VARCHAR(100);", severity: "LOW", sevTone: "low",
    lines: [
      { tag: "RULES", tone: "ok", text: <>No breaking rule fired. Nullable column, no default rewrite.</> },
      { tag: "CODE", tone: "ok", text: <>No application code reads <b>users.nickname</b> yet</> },
      { tag: "SANDBOX", tone: "ok", text: <>Statement <b>EXECUTED</b> and the sandbox was cleaned up</> },
    ],
  },
];

const toneTxt: Record<Tone, string> = {
  crit: "text-[#ff7a6e]", high: "text-[#ffa36e]", low: "text-[#8fc4ff]", ok: "text-[#7fdca6]", bad: "text-[#ff7a6e]", plan: "text-[#c9a8ff]",
};

const reduced = () => typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

/** Animates its card into the frame when it scrolls into view (already-visible cards animate at once). */
function Pinned({ children, className = "", delay = 0, id }: { children: ReactNode; className?: string; delay?: number; id?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [inView, setInView] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (!("IntersectionObserver" in window) || el.getBoundingClientRect().top < window.innerHeight * 0.92) { setInView(true); return; }
    const io = new IntersectionObserver(([e]) => { if (e.isIntersecting) { setInView(true); io.disconnect(); } }, { threshold: 0.12 });
    io.observe(el);
    return () => io.disconnect();
  }, []);
  return <div ref={ref} id={id} data-in={inView} className={`hp-drop ${className}`} style={{ "--d": `${delay}ms` } as CSSProperties}>{children}</div>;
}

/* ---------------------------------------------------------------- terminal demo ------------------------------------- */
const TYPE_MS = 32;
function timeline(s: Scenario) {
  const typed = 450 + s.sql.length * TYPE_MS;
  const firstLine = typed + 900;
  const done = firstLine + s.lines.length * 520;
  return { typed, firstLine, total: done + 3800 };
}

function TerminalDemo() {
  const [idx, setIdx] = useState(0);
  const [typed, setTyped] = useState(0);
  const [phase, setPhase] = useState<"type" | "scan" | "result">("type");
  const [shown, setShown] = useState(0);
  const s = SCENARIOS[idx];
  const tl = timeline(s);

  useEffect(() => {
    const timers: number[] = [];
    const at = (ms: number, fn: () => void) => timers.push(window.setTimeout(fn, ms));
    if (reduced()) {
      setTyped(s.sql.length); setPhase("result"); setShown(s.lines.length);
      at(9000, () => setIdx((i) => (i + 1) % SCENARIOS.length));
    } else {
      setTyped(0); setPhase("type"); setShown(0);
      for (let i = 1; i <= s.sql.length; i++) at(450 + i * TYPE_MS, () => setTyped(i));
      at(tl.typed + 200, () => setPhase("scan"));
      at(tl.firstLine - 100, () => setPhase("result"));
      s.lines.forEach((_, j) => at(tl.firstLine + j * 520, () => setShown(j + 1)));
      at(tl.total, () => setIdx((i) => (i + 1) % SCENARIOS.length));
    }
    return () => timers.forEach(clearTimeout);
  }, [idx]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <TerminalChrome title={`demo-repository/scenarios/${s.file}`}>
      <div className="flex gap-1 border-b border-white/[0.07] px-3 py-2">
        {SCENARIOS.map((sc, i) => (
          <button key={sc.id} onClick={() => setIdx(i)}
            className={`rounded-md px-2.5 py-1 text-[11.5px] font-medium ${i === idx ? "bg-white/10 text-white" : "text-[#9a948a] hover:text-[#e6e3dc]"}`}>
            <span className="mono mr-1 opacity-50">{sc.id}</span>{sc.label}
          </button>
        ))}
      </div>
      <div className="mono min-h-[236px] px-4 py-4 text-[12.5px] leading-relaxed">
        <div className="break-words"><span className="text-[#9a948a]">$ </span><span className="text-[#f2d49b]">{s.sql.slice(0, typed)}</span>{phase === "type" && <span className="hp-caret" />}</div>
        {phase !== "type" && <div className="mt-2 text-[#9a948a]">[16-rule engine] analyzing statement, AST and dependency graph…</div>}
        <ul className="mt-2 space-y-1">
          {s.lines.slice(0, shown).map((l, j) => (
            <li key={`${idx}-${j}`} className="hp-pop flex gap-2 text-[#d8d3ca] [&_b]:text-white">
              <span className={`w-[70px] shrink-0 font-bold ${toneTxt[l.tone]}`}>[{l.tag}]</span><span>{l.text}</span>
            </li>
          ))}
        </ul>
        {phase === "result" && shown === s.lines.length && (
          <div className="hp-pop mt-3">Overall: <span className={`font-bold ${toneTxt[s.sevTone]}`}>{s.severity}</span></div>
        )}
      </div>
      <div className="h-[2px] bg-white/[0.05]"><div key={idx} className="hp-progress h-full bg-accent" style={{ animationDuration: `${tl.total}ms` }} /></div>
    </TerminalChrome>
  );
}

/* ---------------------------------------------------------------- page ---------------------------------------------- */
const STEPS = [
  { icon: FileCode2, title: "Parse", body: "SQLGlot + Python ast" },
  { icon: GitBranch, title: "Map", body: "code that touches the schema" },
  { icon: ShieldAlert, title: "Assess", body: "deterministic rules" },
  { icon: FlaskConical, title: "Verify", body: "disposable PostgreSQL" },
  { icon: Workflow, title: "Recommend", body: "expand and contract" },
];
const TAGS = [["#13-Node LangGraph", "agent"], ["#16-Rule Engine", "rules"], ["#Python AST", "impact"], ["#SQLGlot", "pipeline"], ["#Alembic", "pipeline"], ["#Postgres Sandbox", "terminal"], ["#Local Ollama", "tools"]] as const;
const LEVELS = ["STATICALLY_DETERMINED", "EXECUTION_VERIFIED", "SYNTHETIC_DATA_VERIFIED", "INFERRED", "UNVERIFIED"];

/* ---------------------------------------------------------------- hero ---------------------------------------------- */
/* The migration tape: every block is a real file from demo-repository/scenarios with the rules
 * tests/end_to_end/expected/scenarios.json requires for it. */
const TAPE: { file: string; sql: string; rules: string; sev: string }[] = [
  { file: "02_drop_column/001_drop_email.sql", sql: "ALTER TABLE users DROP COLUMN email;", rules: "SS-R001 SS-R010", sev: "CRITICAL" },
  { file: "04_required_column/001_add_order_status.sql", sql: "ALTER TABLE orders ADD COLUMN status VARCHAR(30) NOT NULL;", rules: "SS-R006", sev: "HIGH+" },
  { file: "01_safe_addition/001_add_nickname.sql", sql: "ALTER TABLE users ADD COLUMN nickname VARCHAR(100);", rules: "no breaking rule", sev: "LOW" },
  { file: "06_drop_table/001_drop_payments.sql", sql: "DROP TABLE payments;", rules: "SS-R002 SS-R010", sev: "CRITICAL" },
  { file: "03_rename_column/001_rename_email.sql", sql: "ALTER TABLE users RENAME COLUMN email TO email_address;", rules: "SS-R003", sev: "HIGH+" },
  { file: "09_index_large_table/001_index_orders.sql", sql: "CREATE INDEX ix_orders_user_created ON orders (user_id, created_at);", rules: "SS-R008", sev: "LOW–MEDIUM" },
  { file: "05_type_narrowing/001_narrow_order_notes.sql", sql: "ALTER TABLE orders ALTER COLUMN notes TYPE VARCHAR(40);", rules: "SS-R004", sev: "HIGH+" },
  { file: "08_unique_constraint/001_unique_email.sql", sql: "ALTER TABLE users ADD CONSTRAINT uq_users_email UNIQUE (email);", rules: "SS-R007", sev: "HIGH+" },
];
const tapeDot = (s: string) => (s.startsWith("CRIT") ? "bg-[#ff5a4e]" : s.startsWith("HIGH") ? "bg-[#ff8a3d]" : "bg-[#5aa2ff]");

function TapeBlocks() {
  return (
    <>
      {TAPE.map((t) => (
        <div key={t.file} className="border-b border-dashed border-[#c9c4b8] px-3.5 pb-3 pt-3">
          <div className="flex items-center justify-between gap-2"><span className="truncate text-[8.5px] font-bold uppercase text-[#3b3833]">{t.file.split("/")[0].slice(3).replace(/_/g, " ")}</span><span className={`size-1.5 shrink-0 rounded-full ${tapeDot(t.sev)}`} /></div>
          <div className="text-[7.5px] text-[#8d877c]">{t.file.split("/")[1]}</div>
          <div className="mt-1.5 text-[8.5px] leading-[1.45] text-[#45413a]">{t.sql}</div>
          <div className="mt-1.5 flex justify-between text-[8px] text-[#6d685f]"><span>rules</span><span>{t.rules}</span></div>
          <div className="flex justify-between text-[8.5px] font-bold text-[#2a2723]"><span>expected</span><span>{t.sev}</span></div>
          <div className="hp-barcode mt-2 h-3.5" />
        </div>
      ))}
    </>
  );
}

function Roller({ tone, className = "", style }: { tone: "steel" | "orange" | "dark"; className?: string; style?: CSSProperties }) {
  return (
    <div className={`hp-roller hp-roller-${tone} ${className}`} style={style}>
      <span className="hp-roller-cap"><span className="hp-roller-axle" /></span>
    </div>
  );
}

function useCountUp(to: number, delay = 0, ms = 1400) {
  const [n, setN] = useState(0);
  useEffect(() => {
    if (reduced() || to === 0) { setN(to); return; }
    let raf = 0;
    const t = window.setTimeout(() => {
      const t0 = performance.now();
      const tick = (now: number) => {
        const p = Math.min(1, (now - t0) / ms);
        setN(to * (1 - Math.pow(1 - p, 4)));
        if (p < 1) raf = requestAnimationFrame(tick);
      };
      raf = requestAnimationFrame(tick);
    }, delay);
    return () => { clearTimeout(t); cancelAnimationFrame(raf); };
  }, [to, delay, ms]);
  return n;
}

const SEV_BAR: [string, string][] = [["CRITICAL", "#ff5a4e"], ["HIGH", "#ff8a3d"], ["MEDIUM", "#f2c14e"], ["LOW", "#5aa2ff"], ["INFORMATIONAL", "#8a8f98"], ["UNVERIFIED", "#a77bff"]];

function LiveCard({ analyses }: { analyses?: Page<AnalysisOut> }) {
  const items = analyses?.items ?? [];
  const counts = SEV_BAR.map(([s, c]) => ({ s, c, n: items.reduce((k, a) => k + (a.finding_counts[s as keyof typeof a.finding_counts] ?? 0), 0) }));
  const total = counts.reduce((k, c) => k + c.n, 0);
  const shown = useCountUp(total, 900);
  const legend = counts.filter((c) => c.n > 0).slice(0, 4);
  return (
    <div className="hp-rise hp-glass-card w-full max-w-[330px] rounded-xl px-4 pb-4 pt-3.5" style={{ "--d": "650ms" } as CSSProperties}>
      <div className="mono flex justify-between text-[10.5px] uppercase tracking-[0.12em] text-[#8a8f98]">
        <span>All analyses, live</span><span>{analyses ? `${analyses.total} ${analyses.total === 1 ? "analysis" : "analyses"}` : "…"}</span>
      </div>
      <div className="mt-2 flex items-baseline gap-2">
        <span className="text-[40px] font-medium leading-none tracking-[-0.03em] text-white tabular-nums">{Math.round(shown)}</span>
        <span className="text-[13px] text-[#8a8f98]">findings</span>
      </div>
      <div className="mt-3.5 flex h-[5px] gap-1">
        {total === 0 ? <span className="hp-grow h-full flex-1 rounded-full bg-[#2a2e35]" style={{ "--d": "1000ms" } as CSSProperties} /> :
          counts.filter((c) => c.n > 0).map((c, i) => (
            <span key={c.s} className="hp-grow h-full rounded-full" style={{ flexGrow: c.n, background: c.c, "--d": `${1000 + i * 120}ms` } as CSSProperties} />
          ))}
      </div>
      <div className="mt-3 grid grid-cols-2 gap-x-6 gap-y-1 text-[12px]">
        {legend.length === 0 ? <span className="col-span-2 text-[#8a8f98]">No findings recorded yet.</span> : legend.map((c) => (
          <div key={c.s} className="flex items-center justify-between text-[#c9ccd1]">
            <span className="flex items-center gap-1.5"><span className="size-1.5 rounded-full" style={{ background: c.c }} />{c.s.charAt(0) + c.s.slice(1).toLowerCase()}</span>
            <span className="mono text-[11px] text-[#8a8f98]">{Math.round((c.n / total) * 100)}%</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function HeroStat({ to, label, d }: { to: number; label: string; d: number }) {
  const n = useCountUp(to, d + 200, 1100);
  return (
    <div className="hp-rise" style={{ "--d": `${d}ms` } as CSSProperties}>
      <div className="text-[34px] font-medium leading-none tracking-[-0.03em] text-white tabular-nums">{Math.round(n)}</div>
      <div className="mono mt-2.5 text-[10.5px] uppercase tracking-[0.14em] text-[#8a8f98]">{label}</div>
    </div>
  );
}

function Tag({ dot, sev, text, className, d }: { dot: string; sev: string; text: string; className: string; d: number }) {
  return (
    <div className={`hp-pop-in absolute z-30 flex items-center ${className}`} style={{ "--d": `${d}ms` } as CSSProperties}>
      <div className="hp-tag mono flex items-center gap-2 whitespace-nowrap rounded-md px-3 py-2 text-[11px] uppercase tracking-[0.06em]">
        <span className="size-2 rounded-full" style={{ background: dot }} /><b className="font-semibold text-white">{sev}</b><span className="text-[#9aa0a8]">{text}</span>
      </div>
      <span className="h-px w-10 bg-[#3a4049]" /><span className="size-1.5 rounded-full" style={{ background: dot }} />
    </div>
  );
}

/** Landing hero: dark stage, staggered entrances, and a migration tape feeding through rollers while findings pop out. */
function Hero({ analyses, apiOk, llm }: { analyses?: Page<AnalysisOut>; apiOk?: boolean; llm?: LlmStatus }) {
  return (
    <section className="hp-dark relative overflow-hidden rounded-[22px]">
      <div className="hp-dark-grid" />
      <div className="hp-dark-glow" />

      {/* nav */}
      <nav className="hp-rise relative z-50 flex items-center justify-between gap-4 px-6 py-5 sm:px-10" style={{ "--d": "0ms" } as CSSProperties}>
        <Link to="/" className="flex items-center gap-2 text-[17px] font-semibold tracking-[-0.02em] text-white no-underline" aria-label="SchemaSentinel home">
          <LogoMark size={26} className="hp-pin-logo" />SchemaSentinel
        </Link>
        <div className="hidden items-center gap-8 text-[13.5px] md:flex">
          {[["#features", "Features"], ["#pipeline", "How it works"], ["#trust", "Trust model"]].map(([h, t]) => <a key={h} href={h} className="text-[#a4a9b1] no-underline hover:text-white">{t}</a>)}
          <Link to="/overview" className="text-[#a4a9b1] no-underline hover:text-white">Workspace</Link>
        </div>
        <Link to="/new" className="rounded-full bg-white px-4 py-2 text-[13.5px] font-semibold text-[#0d0f12] no-underline hover:bg-[#e9e9e9]">New analysis</Link>
      </nav>

      <div className="relative lg:min-h-[860px]">
        {/* machine */}
        <div className="pointer-events-none absolute inset-y-0 right-0 z-0 hidden w-[56%] lg:block" aria-hidden="true">
          <div className="hp-feed-in absolute left-[34%] top-[-40px] h-[1200px] w-[190px] origin-top -rotate-[16deg]" style={{ "--d": "250ms" } as CSSProperties}>
            <div className="hp-paper mono absolute inset-x-0 top-0 bottom-0 z-20 overflow-hidden">
              <div className="hp-tape"><TapeBlocks /><TapeBlocks /></div>
            </div>
            <Roller tone="steel" className="absolute left-[-70px] top-[470px] z-10" style={{ "--d": "700ms" } as CSSProperties} />
            <Roller tone="dark" className="absolute left-[-50px] top-[520px] z-30" style={{ "--d": "800ms" } as CSSProperties} />
            <Roller tone="steel" className="absolute left-[-40px] top-[800px] z-10" style={{ "--d": "900ms" } as CSSProperties} />
            <Roller tone="orange" className="absolute left-[-20px] top-[850px] z-30" style={{ "--d": "1000ms" } as CSSProperties} />
          </div>
          <Tag dot="#ff5a4e" sev="Critical" text="SS-R001 · users.email" className="right-[6%] top-[33%]" d={1300} />
          <Tag dot="#ff8a3d" sev="High" text="SS-R006 · orders.status" className="left-[2%] top-[52%]" d={1600} />
          <Tag dot="#5aa2ff" sev="Low" text="nickname · no breaking rule" className="left-[-4%] top-[71%]" d={1900} />
        </div>

        {/* copy */}
        <div className="relative z-30 flex max-w-[720px] flex-col px-6 pb-10 pt-10 sm:px-10 sm:pt-14">
          <div className="hp-rise mono flex items-center gap-2.5 text-[11.5px] uppercase tracking-[0.16em] text-[#a4a9b1]" style={{ "--d": "80ms" } as CSSProperties}>
            <span className="relative flex size-2"><span className="absolute inset-0 animate-ping rounded-full bg-accent opacity-60" /><span className="relative size-2 rounded-full bg-accent" /></span>
            Migration risk analysis for PostgreSQL
          </div>
          <h1 className="mt-7 text-[46px] font-medium leading-[1] tracking-[-0.045em] sm:text-[60px] xl:text-[68px]">
            <span className="hp-rise block text-white" style={{ "--d": "160ms" } as CSSProperties}>Every migration,</span>
            <span className="hp-rise block text-[#6f747c] xl:whitespace-nowrap" style={{ "--d": "280ms" } as CSSProperties}>checked before it ships.</span>
          </h1>
          <p className="hp-rise mt-8 max-w-[440px] text-[16px] leading-relaxed text-[#b7bbc2]" style={{ "--d": "400ms" } as CSSProperties}>
            SchemaSentinel reads each statement the moment a migration lands, traces it to the code it breaks, and tells you how it knows. No guessing, no surprise outages.
          </p>
          <div className="hp-rise mt-8 flex flex-wrap gap-2.5" style={{ "--d": "520ms" } as CSSProperties}>
            <Link to="/new" className="group inline-flex items-center gap-2 rounded-lg bg-accent px-5 py-3 text-[14.5px] font-semibold text-white no-underline shadow-[0_8px_24px_-10px_rgba(224,89,42,0.9)] transition-transform hover:-translate-y-0.5">
              Start an analysis<ArrowUpRight className="size-4 transition-transform group-hover:-translate-y-0.5 group-hover:translate-x-0.5" />
            </Link>
            <Link to="/overview" className="inline-flex items-center rounded-lg border border-[#2c3138] bg-[#16191d] px-5 py-3 text-[14.5px] font-semibold text-white no-underline transition-colors hover:border-[#4a515b]">Open workspace</Link>
          </div>
          <div className="hp-rise mono mt-5 flex gap-4 text-[11px] uppercase tracking-[0.1em] text-[#7d828a]" style={{ "--d": "600ms" } as CSSProperties}>
            <span className="flex items-center gap-1.5"><span className={`size-1.5 rounded-full ${apiOk === undefined ? "bg-[#555]" : apiOk ? "bg-[#3ccf8e]" : "bg-[#ff5a4e]"}`} />API {apiOk === undefined ? "…" : apiOk ? "online" : "offline"}</span>
            <span className="flex items-center gap-1.5"><span className={`size-1.5 rounded-full ${llm?.status === "ready" ? "bg-[#3ccf8e]" : llm ? "bg-[#f2c14e]" : "bg-[#555]"}`} />Model {llm?.status ?? "…"}</span>
          </div>

        </div>

        <div className="relative z-30 flex flex-wrap items-end gap-x-14 gap-y-8 px-6 pb-10 pt-4 sm:px-10 lg:absolute lg:px-0 lg:pb-0 lg:bottom-10 lg:left-10 lg:right-24 lg:z-30 lg:pt-0">
          <LiveCard analyses={analyses} />
          <div className="flex gap-12 pb-1">
            <HeroStat to={20} label="Risk rules" d={760} />
            <HeroStat to={13} label="Agent nodes" d={860} />
            <HeroStat to={0} label="Paid APIs" d={960} />
          </div>
        </div>

        {/* section indicator */}
        <div className="absolute right-5 top-1/2 z-40 hidden -translate-y-1/2 flex-col gap-3 lg:flex">
          {["#top", "#features", "#pipeline", "#trust"].map((h, i) => (
            <a key={h} href={h} aria-label={h.slice(1)} className="hp-rise block" style={{ "--d": `${900 + i * 80}ms` } as CSSProperties}>
              <span className={`block w-[3px] rounded-full ${i === 0 ? "h-6 bg-accent" : "h-4 bg-[#3a4049] hover:bg-[#6f747c]"}`} />
            </a>
          ))}
        </div>
      </div>
    </section>
  );
}

export default function Home() {
  const health = useAsync(() => get<{ status: string }>("/health"), []);
  const llm = useAsync(() => get<LlmStatus>("/llm/status"), []);
  const analyses = useAsync(() => get<Page<AnalysisOut>>("/analyses?limit=200"), []);
  const [filter, setFilter] = useState<string | null>(null);
  const apiOk = health.loading ? undefined : !!health.data && !health.error;
  const dim = (k: string) => (filter && filter !== k ? "opacity-35 saturate-50" : "");

  return (
    <div id="top" className="hp mx-auto min-h-full max-w-[1400px] px-3 pb-8 pt-3 sm:px-6 sm:pt-5">
      <Hero analyses={analyses.data} apiOk={apiOk} llm={llm.data} />

      <Pinned id="features" className="mt-16 scroll-mt-6 text-center">
        <div className="text-[12px] font-semibold uppercase tracking-[0.2em] text-accent-ink">Features</div>
        <h2 className="mt-2 text-[34px] font-medium tracking-[-0.03em] text-ink sm:text-[42px]">Everything pinned in one place</h2>
      </Pinned>

      <div className="mb-6 mt-6 flex flex-wrap justify-center gap-2">
        <button onClick={() => setFilter(null)} className={`chip text-[13px] ${filter === null ? "active" : ""}`}>All pins</button>
        {TAGS.map(([t, k]) => (
          <button key={t} onClick={() => setFilter(filter === k ? null : k)} className={`chip text-[13px] ${filter === k ? "active" : ""}`}>{t}</button>
        ))}
      </div>

      {/* ============ masonry ============ */}
      <div className="masonry columns-1 lg:columns-2">
        <Pinned className={dim("impact")} delay={80} id="impact">
          <section className="paper tape tape-r p-6">
            <PinTitle>Python AST impact map: where code breaks</PinTitle>
            <div className="mt-3"><ImpactMap /></div>
            <div className="mt-2 flex flex-wrap items-center justify-center gap-2 text-[12.5px]">
              <span className="stamp text-sev-critical">CRITICAL · SS-R001</span>
              <span className="text-muted">demo scenario 02, 2 query breaks + 1 stale ORM mapping</span>
            </div>
          </section>
        </Pinned>

        <Pinned className={dim("agent")} delay={120} id="agent">
          <section className="blueprint p-6">
            <PinTitle light>13-node LangGraph agent graph</PinTitle>
            <div className="mt-3"><AgentBlueprint /></div>
          </section>
        </Pinned>

        <Pinned className={dim("rules")} delay={160} id="rules">
          <section className="paper p-6">
            <PinTitle>16-rule deterministic risk engine</PinTitle>
            <ul className="mt-4 space-y-2">
              {RULES.slice(0, 6).map(([id, name]) => (
                <li key={id} className="flex items-start gap-2.5 text-[14px]"><Check className="mt-0.5 size-4 shrink-0 text-ok" strokeWidth={3} /><span><span className="mono text-[12.5px] text-muted">[{id}]</span> {name}</span></li>
              ))}
              <li className="pl-6 text-[13px] text-muted">… and {RULES.length - 6} more, plus 4 sandbox-merge rules (SS-R017 to SS-R020)</li>
            </ul>
            <div className="mt-4"><span className="stamp text-[12.5px] text-accent-ink">100% REPRODUCIBLE · EVERY FINDING EVIDENCE-BACKED</span></div>
          </section>
        </Pinned>

        <Pinned className={dim("pipeline")} delay={80} id="pipeline">
          <section className="paper p-6">
            <PinTitle>How it works: pipeline breakdown</PinTitle>
            <ol className="mt-5 flex flex-wrap items-start justify-between gap-y-4">
              {STEPS.map((s, i) => (
                <li key={s.title} className="flex items-start">
                  <div className="w-[92px] text-center">
                    <div className="mx-auto flex size-14 items-center justify-center rounded-lg border-[1.5px] border-ink/70 bg-white/70 shadow-[3px_3px_0_rgba(31,28,24,0.12)]"><s.icon className="size-6 text-ink" strokeWidth={1.6} /></div>
                    <div className="mt-2 text-[13px] font-semibold text-ink">{s.title}</div>
                    <div className="text-[11.5px] leading-tight text-muted">{s.body}</div>
                  </div>
                  {i < STEPS.length - 1 && <ArrowRight className="mt-5 size-4 shrink-0 text-muted" />}
                </li>
              ))}
            </ol>
          </section>
        </Pinned>

        <Pinned className={dim("terminal")} delay={120} id="terminal"><TerminalDemo /></Pinned>

        <Pinned className={dim("tools")} delay={80} id="tools">
          <section className="paper tape tape-c p-6">
            <PinTitle>9 allowlisted agent tools</PinTitle>
            <div className="mt-4"><ToolsGrid /></div>
            <div className="mt-4"><span className="stamp text-[12.5px] text-accent-ink">0 paid APIs · local model only · never changes findings</span></div>
          </section>
        </Pinned>

        <Pinned className={dim("stats")} delay={120}>
          <section className="paper tape tape-l grid grid-cols-2 divide-x divide-y divide-dashed divide-line2 overflow-hidden">
            {[["20", "risk rules (16 + 4)"], ["13", "agent graph nodes"], ["5", "verification levels"], [analyses.data ? String(analyses.data.total) : "–", "analyses on this machine"]].map(([n, l]) => (
              <div key={l} className="px-6 py-5"><div className="display text-[40px] leading-none text-ink">{n}</div><div className="mt-1 text-[13px] text-muted">{l}</div></div>
            ))}
          </section>
        </Pinned>

        <Pinned className={dim("trust")} delay={80} id="trust">
          <section className="paper p-6">
            <PinTitle>Never pretend</PinTitle>
            <p className="mt-2 text-[14px] text-ink/85">A migration that runs is not a safe migration. Every finding states how it is known:</p>
            <div className="mt-3 flex flex-wrap gap-1.5">{LEVELS.map((l) => <span key={l} className="mono rounded border border-line2 bg-white/60 px-2 py-0.5 text-[11px] text-muted">{l}</span>)}</div>
          </section>
        </Pinned>

        <Pinned delay={120}>
          <section className="paper dogear p-6">
            <PinTitle>Pin it to your workflow: stop breaking production.</PinTitle>
            <p className="mt-2 text-[14.5px] text-ink/85">Try it on the demo repository: ten reproducible scenarios against a synthetic shop application.</p>
            <div className="mt-4 flex flex-wrap gap-2.5">
              <Link to="/new" className="btn-ink px-4 py-2.5 text-[14px]">Start an analysis<ArrowRight className="size-4" /></Link>
              <Link to="/analyses" className="btn-paper px-4 py-2.5 text-[14px]">Browse analyses</Link>
            </div>
          </section>
        </Pinned>
      </div>

      <footer className="mt-4 border-t border-line2 pt-4 text-center text-[12.5px] text-muted">
        Board: Schema Sentinel · deterministic by default · local model only · MIT licensed ·{" "}
        <Link to="/settings" className="text-muted">settings</Link>
      </footer>
    </div>
  );
}
