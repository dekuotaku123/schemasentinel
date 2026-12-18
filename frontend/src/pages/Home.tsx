import { type CSSProperties, type MouseEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowRight, ArrowUpRight, Bot, Boxes, Check, Cpu, FileCode2, FlaskConical, GitBranch, LayoutDashboard, Lock, ScanSearch,
  ShieldAlert, ShieldCheck, Sparkles, Workflow,
} from "lucide-react";
import { type AnalysisOut, type LlmStatus, type Page, get } from "../lib/api";
import { useAsync } from "../lib/hooks";
import { LogoMark, Wordmark } from "../components/Logo";
import "./home.css";

/* ------------------------------------------------------------------------------------------------------------------------
 * Demo scenarios shown in the hero. SQL is copied verbatim from demo-repository/scenarios. Severities, rules and sandbox
 * outcomes match the independent expected outcomes in tests/end_to_end/expected/scenarios.json; nothing here is invented.
 * ---------------------------------------------------------------------------------------------------------------------- */
type Tone = "crit" | "high" | "low" | "ok" | "bad" | "plan";
interface Line { tag: string; tone: Tone; text: ReactNode }
interface Scenario { id: string; label: string; file: string; sql: string; severity: string; sevTone: Tone; lines: Line[] }

const SCENARIOS: Scenario[] = [
  {
    id: "02", label: "Drop column", file: "02_drop_column/001_drop_email.sql", sql: "ALTER TABLE users DROP COLUMN email;", severity: "CRITICAL", sevTone: "crit",
    lines: [
      { tag: "SS-R001", tone: "crit", text: <>Dropped column <b>users.email</b> is still used by application code</> },
      { tag: "BREAKS", tone: "bad", text: <><span className="text-[#8fd0ff]">UserRepository.get_by_email</span> <span className="text-faint">user_repository.py:15</span></> },
      { tag: "BREAKS", tone: "bad", text: <><span className="text-[#8fd0ff]">OrderRepository.totals_with_email</span> <span className="text-faint">order_repository.py:29</span></> },
      { tag: "SANDBOX", tone: "ok", text: <>Statement <b>EXECUTED</b>. It ran, which does not make it safe.</> },
    ],
  },
  {
    id: "04", label: "Required column", file: "04_required_column/001_add_order_status.sql", sql: "ALTER TABLE orders ADD COLUMN status VARCHAR(30) NOT NULL;", severity: "HIGH", sevTone: "high",
    lines: [
      { tag: "SS-R006", tone: "high", text: <>Required column added with <b>no default</b> to a table that has rows</> },
      { tag: "SANDBOX", tone: "bad", text: <>Statement <b>FAILED</b>, SQLSTATE <span className="text-[#f78c6c]">23502</span> (not_null_violation)</> },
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

const toneCls: Record<Tone, string> = {
  crit: "text-[#ff7a8c] bg-[#f0556a]/12 ring-[#f0556a]/45", high: "text-[#ffa36e] bg-[#f08a4b]/12 ring-[#f08a4b]/45",
  low: "text-[#8fd0ff] bg-[#5aa9e6]/12 ring-[#5aa9e6]/40", ok: "text-[#6fe0a8] bg-[#4cc38a]/12 ring-[#4cc38a]/40",
  bad: "text-[#ff7a8c] bg-[#f0556a]/10 ring-[#f0556a]/35", plan: "text-[#c9a8ff] bg-[#b58cf0]/12 ring-[#b58cf0]/40",
};

const reduced = () => typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;

/* ---------------------------------------------------------------- hooks ---------------------------------------------- */
function useInView<T extends Element>(threshold = 0.18) {
  const ref = useRef<T>(null);
  const [inView, setInView] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (!("IntersectionObserver" in window)) { setInView(true); return; }
    const io = new IntersectionObserver(([e]) => { if (e.isIntersecting) { setInView(true); io.disconnect(); } }, { threshold, rootMargin: "0px 0px -8% 0px" });
    io.observe(el);
    return () => io.disconnect();
  }, [threshold]);
  return [ref, inView] as const;
}

function Reveal({ children, delay = 0, className = "", as: Tag = "div" }: { children: ReactNode; delay?: number; className?: string; as?: "div" | "li" | "section" }) {
  const [ref, inView] = useInView<HTMLDivElement>();
  return <Tag ref={ref as never} data-in={inView} className={`hp-reveal ${className}`} style={{ "--d": `${delay}ms` } as CSSProperties}>{children}</Tag>;
}

function Counter({ to, suffix = "" }: { to: number; suffix?: string }) {
  const [ref, inView] = useInView<HTMLSpanElement>(0.5);
  const [n, setN] = useState(0);
  useEffect(() => {
    if (!inView) return;
    if (reduced() || to === 0) { setN(to); return; }
    let raf = 0;
    const t0 = performance.now();
    const tick = (t: number) => {
      const p = Math.min(1, (t - t0) / 1400);
      setN(Math.round(to * (1 - Math.pow(1 - p, 4))));
      if (p < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [inView, to]);
  return <span ref={ref} className="tabular-nums">{n}{suffix}</span>;
}

/** Sets --mx / --my on the element so CSS can draw a cursor-following spotlight. */
const trackPointer = (e: MouseEvent<HTMLElement>) => {
  const r = e.currentTarget.getBoundingClientRect();
  e.currentTarget.style.setProperty("--mx", `${e.clientX - r.left}px`);
  e.currentTarget.style.setProperty("--my", `${e.clientY - r.top}px`);
};

/* ---------------------------------------------------------------- demo window --------------------------------------- */
const TYPE_MS = 32;
function timeline(s: Scenario) {
  const typed = 450 + s.sql.length * TYPE_MS;
  const scan = typed + 250;
  const firstLine = scan + 1150;
  const done = firstLine + s.lines.length * 520;
  return { typed, scan, firstLine, total: done + 3800 };
}

function highlight(sql: string) {
  return sql.split(/(\s+|;)/).map((tok, i) => {
    if (/^(ALTER|TABLE|DROP|ADD|COLUMN|NOT|NULL|RENAME|TO)$/.test(tok)) return <span key={i} className="text-[#c792ea]">{tok}</span>;
    if (/^(VARCHAR\(\d+\))$/.test(tok)) return <span key={i} className="text-[#ffcb6b]">{tok}</span>;
    if (/^(users|orders)$/.test(tok)) return <span key={i} className="text-[#82aaff]">{tok}</span>;
    if (tok === ";") return <span key={i} className="text-faint">{tok}</span>;
    return <span key={i} className="text-[#f78c6c]">{tok}</span>;
  });
}

function DemoWindow() {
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
      at(tl.scan, () => setPhase("scan"));
      at(tl.firstLine - 150, () => setPhase("result"));
      s.lines.forEach((_, j) => at(tl.firstLine + j * 520, () => setShown(j + 1)));
      at(tl.total, () => setIdx((i) => (i + 1) % SCENARIOS.length));
    }
    return () => timers.forEach(clearTimeout);
  }, [idx]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="relative">
      <div className="hp-window-glow" />
      <div className="hp-glass relative overflow-hidden rounded-[20px]">
        {/* chrome */}
        <div className="flex items-center gap-3 border-b border-white/[0.06] px-4 py-3">
          <div className="flex gap-1.5"><span className="size-3 rounded-full bg-[#ff5f57]" /><span className="size-3 rounded-full bg-[#febc2e]" /><span className="size-3 rounded-full bg-[#28c840]" /></div>
          <div className="mono min-w-0 flex-1 truncate text-center text-[11.5px] text-faint">demo-repository/scenarios/{s.file}</div>
          <span className="rounded-md bg-white/[0.05] px-2 py-0.5 text-[10px] font-medium uppercase tracking-wider text-faint ring-1 ring-white/10">demo</span>
        </div>
        {/* tabs */}
        <div className="flex gap-1 border-b border-white/[0.06] px-3 py-2">
          {SCENARIOS.map((sc, i) => (
            <button key={sc.id} onClick={() => setIdx(i)}
              className={`relative rounded-lg px-3 py-1.5 text-[12px] font-medium transition-colors ${i === idx ? "bg-white/[0.07] text-ink" : "text-faint hover:text-muted"}`}>
              <span className="mono mr-1.5 opacity-50">{sc.id}</span>{sc.label}
            </button>
          ))}
        </div>
        {/* sql */}
        <div className="relative px-5 pb-4 pt-5">
          <div className="mono mb-2 text-[10.5px] uppercase tracking-[0.18em] text-faint">migration</div>
          <pre className="mono min-h-[28px] whitespace-pre-wrap break-words text-[14px] leading-7">
            {highlight(s.sql.slice(0, typed))}{phase === "type" && <span className="hp-caret" />}
          </pre>
          {phase === "scan" && <div className="hp-scan" key={`scan-${idx}`} />}
        </div>
        {/* results */}
        <div className="relative min-h-[214px] border-t border-white/[0.06] bg-black/20 px-5 py-4">
          <div className="mb-3 flex items-center justify-between">
            <div className="mono text-[10.5px] uppercase tracking-[0.18em] text-faint">analysis</div>
            {phase === "result"
              ? <span className={`hp-pop mono rounded-md px-2 py-0.5 text-[11px] font-bold ring-1 ${toneCls[s.sevTone]}`}>{s.severity}</span>
              : <span className="mono flex items-center gap-2 text-[11px] text-faint"><span className="size-1.5 animate-pulse rounded-full bg-[#8fd0ff]" />{phase === "scan" ? "analyzing…" : "waiting for input"}</span>}
          </div>
          <ul className="space-y-2.5">
            {s.lines.slice(0, shown).map((l, j) => (
              <li key={`${idx}-${j}`} className="hp-pop flex items-start gap-3 text-[13px] leading-snug text-muted">
                <span className={`mono mt-px w-[74px] shrink-0 rounded-md py-0.5 text-center text-[10.5px] font-bold ring-1 ${toneCls[l.tone]}`}>{l.tag}</span>
                <span className="[&_b]:font-semibold [&_b]:text-ink">{l.text}</span>
              </li>
            ))}
          </ul>
        </div>
        {/* progress */}
        <div className="h-[2px] bg-white/[0.04]">
          <div key={idx} className="hp-progress h-full bg-gradient-to-r from-[#5aa9e6] to-[#b58cf0]" style={{ animationDuration: `${tl.total}ms` }} />
        </div>
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------- bento visuals ------------------------------------- */
function MiniGraph() {
  const nodes = [
    { x: 70, y: 110, label: "users.email", main: true },
    { x: 300, y: 40, label: "get_by_email", bad: true },
    { x: 300, y: 110, label: "totals_with_email", bad: true },
    { x: 300, y: 180, label: "User (ORM model)" },
  ];
  return (
    <svg viewBox="0 0 420 220" className="h-full w-full">
      <defs>
        <linearGradient id="hp-eg" x1="0" x2="1"><stop offset="0" stopColor="#5aa9e6" /><stop offset="1" stopColor="#b58cf0" /></linearGradient>
      </defs>
      {nodes.slice(1).map((n, i) => (
        <path key={i} d={`M ${nodes[0].x + 56} ${nodes[0].y} C 190 ${nodes[0].y}, 190 ${n.y}, ${n.x - 62} ${n.y}`} fill="none"
          stroke={n.bad ? "#f0556a" : "url(#hp-eg)"} strokeOpacity={n.bad ? 0.85 : 0.8} strokeWidth="1.6" className={n.bad ? "hp-edge-bad" : "hp-edge"} />
      ))}
      {nodes.map((n, i) => (
        <g key={i}>
          {n.bad && <circle cx={n.x + 70} cy={n.y} r="4" fill="#f0556a" className="hp-pulse" />}
          {n.bad && <circle cx={n.x + 70} cy={n.y} r="3.2" fill="#f0556a" />}
          <rect x={n.x - 62} y={n.y - 15} width={n.main ? 118 : 124} height="30" rx="9" fill={n.main ? "#14283a" : "#161c24"}
            stroke={n.main ? "#5aa9e6" : n.bad ? "#f0556a" : "#34404e"} strokeOpacity={n.main ? 0.9 : 0.7} />
          <text x={n.x - (n.main ? 3 : 0)} y={n.y + 4} textAnchor="middle" fontSize="11" fill={n.main ? "#8fd0ff" : "#d7dee7"} fontFamily="ui-monospace, Consolas, monospace">{n.label}</text>
        </g>
      ))}
    </svg>
  );
}

function SandboxLog() {
  const lines = [
    ["$", "create disposable cluster", "text-faint"],
    ["✓", "role: least-privilege, non-superuser", "text-[#6fe0a8]"],
    ["✓", "policy: allowlist-first", "text-[#6fe0a8]"],
    ["→", "ALTER TABLE … (lock_timeout, statement_timeout)", "text-[#8fd0ff]"],
    ["✓", "replay application queries", "text-[#6fe0a8]"],
    ["✓", "cleanup verified", "text-[#6fe0a8]"],
  ];
  return (
    <div className="mono space-y-1.5 text-[12px]">
      {lines.map(([g, t, c], i) => (
        <div key={i} className="hp-line flex gap-2.5" style={{ "--d": `${i * 0.55}s` } as CSSProperties}>
          <span className={`${c} w-3`}>{g}</span><span className="text-muted">{t}</span>
        </div>
      ))}
    </div>
  );
}

const LEVELS = [
  ["STATICALLY_DETERMINED", "ok"], ["EXECUTION_VERIFIED", "ok"], ["SYNTHETIC_DATA_VERIFIED", "low"], ["INFERRED", "high"], ["UNVERIFIED", "plan"],
] as const;

function Bento({ icon: Icon, eyebrow, title, body, children, className = "" }: { icon: typeof Boxes; eyebrow: string; title: string; body: string; children?: ReactNode; className?: string }) {
  return (
    <div onMouseMove={trackPointer} className={`hp-card flex flex-col p-6 sm:p-7 ${className}`}>
      <div className="mb-4 flex items-center gap-2.5">
        <span className="inline-flex size-8 items-center justify-center rounded-lg bg-gradient-to-br from-[#5aa9e6]/25 to-[#b58cf0]/15 ring-1 ring-[#5aa9e6]/30"><Icon className="size-4 text-[#8fd0ff]" /></span>
        <span className="text-[11.5px] font-semibold uppercase tracking-[0.16em] text-faint">{eyebrow}</span>
      </div>
      <h3 className="mb-2 text-[20px] font-semibold tracking-tight text-ink">{title}</h3>
      <p className="max-w-md text-[14px] leading-relaxed text-muted">{body}</p>
      {children && <div className="mt-6 flex-1">{children}</div>}
    </div>
  );
}

/* ---------------------------------------------------------------- page ---------------------------------------------- */
const STEPS = [
  { icon: FileCode2, title: "Parse", body: "SQLGlot and Python ast read the migration. The backend never executes it." },
  { icon: GitBranch, title: "Map", body: "Models, raw SQL and the call graph are traced to every line that touches the schema." },
  { icon: ShieldAlert, title: "Assess", body: "Twenty deterministic rules, each finding backed by evidence." },
  { icon: FlaskConical, title: "Verify", body: "Run it in a throwaway PostgreSQL and replay the app's queries." },
  { icon: Workflow, title: "Recommend", body: "Expand-and-contract plans with rollback notes." },
];

function Headline() {
  const a = ["Ship", "schema", "changes"];
  const b = ["without", "breaking", "production."];
  let k = 0;
  const word = (w: string, grad = false) => (
    <span key={w} className={`hp-word ${grad ? "hp-grad" : "hp-fade-ink"}`} style={{ animationDelay: `${120 + k++ * 90}ms` }}>{w}&nbsp;</span>
  );
  return (
    <h1 className="hp-title">
      <span className="block">{a.map((w) => word(w))}</span>
      <span className="block">{b.map((w) => word(w, true))}</span>
    </h1>
  );
}

const NAV = [["#how", "How it works"], ["#features", "Features"], ["#trust", "Trust model"]] as const;

/** Section links with a highlight that glides to whichever link is hovered. */
function NavLinks() {
  const wrap = useRef<HTMLElement>(null);
  const [pill, setPill] = useState<{ left: number; width: number } | null>(null);
  const move = (e: MouseEvent<HTMLAnchorElement>) => {
    const a = e.currentTarget, w = wrap.current!.getBoundingClientRect(), r = a.getBoundingClientRect();
    setPill({ left: r.left - w.left, width: r.width });
  };
  return (
    <nav ref={wrap} onMouseLeave={() => setPill(null)} className="relative hidden items-center text-[13.5px] md:flex">
      <span aria-hidden className="absolute inset-y-0 rounded-full bg-white/[0.07] ring-1 ring-white/[0.06] transition-all duration-300 ease-[cubic-bezier(0.2,0.8,0.2,1)]"
        style={{ left: pill?.left ?? 0, width: pill?.width ?? 0, opacity: pill ? 1 : 0 }} />
      {NAV.map(([h, t]) => (
        <a key={h} href={h} onMouseEnter={move} className="relative rounded-full px-4 py-2 text-muted no-underline transition-colors duration-200 hover:text-ink">{t}</a>
      ))}
    </nav>
  );
}

function StatusChip({ ok, label, value }: { ok: boolean | undefined; label: string; value: string }) {
  const dot = ok === undefined ? "bg-faint" : ok ? "bg-[#4cc38a]" : "bg-[#e6c14e]";
  return (
    <span className="inline-flex items-center gap-2 rounded-full bg-white/[0.035] px-3 py-1.5 text-[12px] ring-1 ring-white/[0.08] backdrop-blur">
      <span className="relative flex size-2">{ok && <span className={`absolute inset-0 animate-ping rounded-full ${dot} opacity-60`} />}<span className={`relative size-2 rounded-full ${dot}`} /></span>
      <span className="text-faint">{label}</span><span className="font-medium text-ink">{value}</span>
    </span>
  );
}

export default function Home() {
  const health = useAsync(() => get<{ status: string }>("/health"), []);
  const llm = useAsync(() => get<LlmStatus>("/llm/status"), []);
  const analyses = useAsync(() => get<Page<AnalysisOut>>("/analyses?limit=1"), []);
  const [scrolled, setScrolled] = useState(false);

  useEffect(() => {
    const on = () => setScrolled(window.scrollY > 12);
    on();
    window.addEventListener("scroll", on, { passive: true });
    return () => window.removeEventListener("scroll", on);
  }, []);

  const apiOk = health.loading ? undefined : !!health.data && !health.error;
  const llmOk = llm.loading ? undefined : llm.data?.status === "ready";

  return (
    <div className="hp relative min-h-full bg-bg text-ink">
      <div className="hp-noise" />

      {/* ============ nav ============ */}
      <header className="hp-in fixed inset-x-0 top-0 z-50 flex justify-center px-4 pt-4" style={{ animationDelay: "0ms" }}>
        <div className="hp-capsule flex w-full max-w-[1080px] items-center justify-between gap-4 rounded-full py-2 pl-3 pr-2" data-scrolled={scrolled}>
          <Link to="/" className="hp-brand group flex items-center gap-2.5 rounded-full py-1 pl-1 pr-2 no-underline" aria-label="SchemaSentinel home">
            <LogoMark size={30} className="hp-brand-mark" />
            <Wordmark />
          </Link>
          <NavLinks />
          <div className="flex items-center gap-1.5">
            <Link to="/overview" className="hidden items-center gap-1.5 rounded-full px-3.5 py-2 text-[13px] font-medium text-muted no-underline transition-colors hover:text-ink sm:inline-flex">
              <LayoutDashboard className="size-3.5" />Dashboard
            </Link>
            <Link to="/new" className="hp-btn hp-btn-primary group inline-flex items-center gap-1.5 rounded-full px-4 py-2 text-[13px] font-semibold no-underline">
              New analysis<ArrowRight className="size-3.5 transition-transform duration-300 group-hover:translate-x-0.5" />
            </Link>
          </div>
        </div>
      </header>

      {/* ============ hero ============ */}
      <section className="hp-hero relative overflow-hidden pt-16" onMouseMove={trackPointer}>
        <div className="hp-aurora"><div className="hp-blob hp-blob-1" /><div className="hp-blob hp-blob-2" /><div className="hp-blob hp-blob-3" /></div>
        <div className="hp-dots" />
        <div className="hp-spot" />

        <div className="relative z-10 mx-auto grid max-w-7xl items-center gap-14 px-6 pb-24 pt-16 sm:pt-24 lg:grid-cols-[1.08fr_1fr] lg:gap-10">
          <div>
            <div className="hp-in mb-8" style={{ animationDelay: "0ms" }}>
              <span className="hp-ring inline-flex items-center gap-2 rounded-full bg-[#0e1116]/80 px-3.5 py-1.5 text-[12.5px] text-muted backdrop-blur">
                <Sparkles className="size-3.5 text-[#8fd0ff]" />Migration risk analysis for <span className="font-medium text-ink">PostgreSQL</span>
              </span>
            </div>
            <Headline />
            <p className="hp-in mt-7 max-w-xl text-[17px] leading-relaxed text-muted" style={{ animationDelay: "700ms" }}>
              SchemaSentinel reads your migration, your schema and your code. It shows exactly what will break and how it knows.
              It also says what it could not establish.
            </p>
            <div className="hp-in mt-9 flex flex-wrap items-center gap-3" style={{ animationDelay: "820ms" }}>
              <Link to="/new" className="hp-btn hp-btn-primary group inline-flex items-center gap-2 rounded-full px-6 py-3 text-[14.5px] font-semibold no-underline">
                Start an analysis<ArrowRight className="size-4 transition-transform duration-300 group-hover:translate-x-1" />
              </Link>
              <Link to="/overview" className="hp-btn hp-btn-ghost group inline-flex items-center gap-2 rounded-full px-6 py-3 text-[14.5px] font-medium no-underline">
                Open dashboard<ArrowUpRight className="size-4 opacity-60 transition-transform duration-300 group-hover:-translate-y-0.5 group-hover:translate-x-0.5" />
              </Link>
            </div>
            <div className="hp-in mt-10 flex flex-wrap gap-2" style={{ animationDelay: "940ms" }}>
              <StatusChip ok={apiOk} label="API" value={apiOk === undefined ? "…" : apiOk ? "online" : "offline"} />
              <StatusChip ok={llmOk} label="AI" value={llm.data ? (llm.data.status === "ready" ? "online" : llm.data.status === "disabled" ? "off" : "offline") : llm.error ? "unreachable" : "…"} />
              <StatusChip ok={analyses.data ? true : undefined} label="Analyses" value={analyses.data ? String(analyses.data.total) : analyses.error ? "–" : "…"} />
            </div>
          </div>
          <div className="hp-in lg:pl-4" style={{ animationDelay: "500ms" }}>
            <div className="hp-float"><DemoWindow /></div>
          </div>
        </div>
      </section>

      {/* ============ stats ============ */}
      <section className="relative z-10 border-y border-white/[0.06] bg-white/[0.015]">
        <div className="mx-auto grid max-w-7xl grid-cols-2 divide-white/[0.06] px-6 md:grid-cols-4 md:divide-x">
          {[
            { n: 20, label: "deterministic risk rules", sub: "16 static and 4 sandbox-merge" },
            { n: 5, label: "verification levels", sub: "on every finding" },
            { n: 10, label: "demo scenarios", sub: "reproducible end to end" },
            { n: 0, label: "paid APIs", sub: "runs entirely on your machine" },
          ].map((s, i) => (
            <Reveal key={s.label} delay={i * 90} className="px-2 py-10 text-center md:px-6">
              <div className="hp-fade-ink text-[46px] font-semibold leading-none tracking-tight"><Counter to={s.n} /></div>
              <div className="mt-3 text-[14px] font-medium text-ink">{s.label}</div>
              <div className="mt-1 text-[12.5px] text-faint">{s.sub}</div>
            </Reveal>
          ))}
        </div>
      </section>

      {/* ============ how it works ============ */}
      <section id="how" className="relative z-10 mx-auto max-w-7xl scroll-mt-20 px-6 py-28">
        <Reveal className="mx-auto mb-16 max-w-2xl text-center">
          <div className="mb-4 text-[12px] font-semibold uppercase tracking-[0.22em] text-[#8fd0ff]">How it works</div>
          <h2 className="hp-h2 hp-fade-ink">From proposed SQL<br />to a safe release plan</h2>
        </Reveal>
        <div className="relative">
          <div className="absolute left-[10%] right-[10%] top-[31px] hidden h-px overflow-hidden bg-white/[0.08] md:block"><div className="hp-beam" /></div>
          <ol className="relative grid gap-10 md:grid-cols-5 md:gap-4">
            {STEPS.map((s, i) => (
              <Reveal as="li" key={s.title} delay={i * 110} className="text-center">
                <div className="hp-node relative mx-auto mb-5 flex size-16 items-center justify-center rounded-2xl bg-[#131920]" style={{ "--d": `${i * 0.62}s` } as CSSProperties}>
                  <s.icon className="size-6 text-[#8fd0ff]" />
                  <span className="mono absolute -right-2 -top-2 flex size-6 items-center justify-center rounded-full bg-bg text-[10.5px] font-semibold text-muted ring-1 ring-white/15">{String(i + 1).padStart(2, "0")}</span>
                </div>
                <h3 className="mb-2 text-[16px] font-semibold tracking-tight">{s.title}</h3>
                <p className="mx-auto max-w-[220px] text-[13px] leading-relaxed text-muted">{s.body}</p>
              </Reveal>
            ))}
          </ol>
        </div>
      </section>

      {/* ============ bento ============ */}
      <section id="features" className="relative z-10 mx-auto max-w-7xl scroll-mt-20 px-6 pb-28">
        <Reveal className="mb-14 max-w-2xl">
          <div className="mb-4 text-[12px] font-semibold uppercase tracking-[0.22em] text-[#8fd0ff]">Features</div>
          <h2 className="hp-h2 hp-fade-ink">See every line of code<br />a migration touches.</h2>
        </Reveal>
        <div className="grid gap-5 md:grid-cols-6">
          <Reveal className="md:col-span-4">
            <Bento icon={GitBranch} eyebrow="Dependency explorer" title="From column to call site" className="h-full"
              body="AST analysis links tables and columns to the queries, ORM models and functions that use them, with DIRECT, INFERRED and UNRESOLVED edges.">
              <div className="h-[200px] rounded-xl bg-black/25 p-2 ring-1 ring-white/[0.05]"><MiniGraph /></div>
            </Bento>
          </Reveal>
          <Reveal className="md:col-span-2" delay={100}>
            <Bento icon={Lock} eyebrow="Sandbox" title="Run it where it can't hurt" className="h-full"
              body="A disposable PostgreSQL with timeouts and verified cleanup.">
              <div className="rounded-xl bg-black/30 p-4 ring-1 ring-white/[0.05]"><SandboxLog /></div>
            </Bento>
          </Reveal>
          <Reveal className="md:col-span-2" delay={0}>
            <Bento icon={ScanSearch} eyebrow="Schema diff" title="Exact, not guessed" className="h-full"
              body="Changes come from the statements themselves. A possible rename is labelled as possible and never confirmed." />
          </Reveal>
          <Reveal className="md:col-span-2" delay={100}>
            <Bento icon={Bot} eyebrow="Agent" title="Bounded investigation" className="h-full"
              body="A LangGraph agent calls allowlisted tools. A local model may plan and explain, but it never changes findings.">
              <div className="flex items-center gap-3">
                <div className="relative grid h-9 flex-1 grid-cols-2 rounded-full bg-black/30 p-1 text-[11.5px] font-medium ring-1 ring-white/[0.06]">
                  <div className="hp-toggle-knob absolute inset-y-1 left-1 w-[calc(50%-4px)] rounded-full bg-gradient-to-r from-[#5aa9e6]/35 to-[#b58cf0]/35 ring-1 ring-[#8fd0ff]/40" />
                  <span className="relative z-10 flex items-center justify-center gap-1.5 text-ink"><Cpu className="size-3.5" />Deterministic</span>
                  <span className="relative z-10 flex items-center justify-center gap-1.5 text-ink"><Sparkles className="size-3.5" />Live</span>
                </div>
              </div>
            </Bento>
          </Reveal>
          <Reveal className="md:col-span-2" delay={200}>
            <Bento icon={Workflow} eyebrow="Recommendations" title="Expand, migrate, contract" className="h-full"
              body="Safer multi-step plans with deploy order and rollback notes. Never executed against your database." />
          </Reveal>
        </div>
      </section>

      {/* ============ trust ============ */}
      <section id="trust" className="relative z-10 scroll-mt-20 pb-28">
        <Reveal className="mx-auto max-w-7xl px-6">
          <div onMouseMove={trackPointer} className="hp-card px-7 py-14 sm:px-14">
            <div className="pointer-events-none absolute -right-32 -top-32 size-[420px] rounded-full bg-[#8a5be0]/20 blur-[100px]" />
            <div className="pointer-events-none absolute -bottom-40 -left-24 size-[380px] rounded-full bg-[#2f7fd0]/20 blur-[100px]" />
            <div className="relative grid items-center gap-12 lg:grid-cols-2">
              <div>
                <div className="mb-5 inline-flex items-center gap-2 text-[12px] font-semibold uppercase tracking-[0.22em] text-[#8fd0ff]"><ShieldCheck className="size-4" />Never pretend</div>
                <h2 className="hp-h2 hp-fade-ink mb-6">A migration that runs<br />is not a safe migration.</h2>
                <p className="max-w-lg text-[15px] leading-relaxed text-muted">
                  Every finding states how it is known, and every report states whether a model was involved.
                  Synthetic fixtures are never shown as production data. If the local model is unavailable, the run stops instead of quietly switching modes.
                </p>
              </div>
              <div className="space-y-5">
                {[["Migrations are parsed, never imported or executed by the backend"], ["SQL runs only in a disposable database as a non-superuser"], ["Unknown statements go to manual review, with the reason"], ["Localhost by default, and no default credentials"]].map(([t], i) => (
                  <Reveal key={t} delay={i * 90} className="flex items-start gap-3.5">
                    <span className="mt-0.5 inline-flex size-6 shrink-0 items-center justify-center rounded-full bg-[#4cc38a]/15 ring-1 ring-[#4cc38a]/40"><Check className="size-3.5 text-[#6fe0a8]" strokeWidth={3} /></span>
                    <span className="text-[15px] text-ink/90">{t}</span>
                  </Reveal>
                ))}
              </div>
            </div>
            <div className="hp-marquee relative mt-14 overflow-hidden">
              <div className="hp-marquee-track">
                {[...LEVELS, ...LEVELS, ...LEVELS, ...LEVELS].map(([l, t], i) => (
                  <span key={i} className={`mono shrink-0 rounded-full px-4 py-2 text-[12px] font-semibold ring-1 ${toneCls[t]}`}>{l}</span>
                ))}
              </div>
            </div>
          </div>
        </Reveal>
      </section>

      {/* ============ cta ============ */}
      <section className="relative z-10 overflow-hidden px-6 pb-32 pt-10 text-center">
        <div className="pointer-events-none absolute left-1/2 top-1/2 h-[380px] w-[760px] -translate-x-1/2 -translate-y-1/2 rounded-full bg-gradient-to-r from-[#2f7fd0]/30 to-[#8a5be0]/30 blur-[110px]" />
        <Reveal className="relative">
          <h2 className="hp-h2 mx-auto mb-5 max-w-3xl"><span className="hp-fade-ink">Try it on the </span><span className="hp-grad">demo repository.</span></h2>
          <p className="mx-auto mb-10 max-w-xl text-[16px] text-muted">Ten reproducible scenarios against a synthetic shop application, with no hosted inference and nothing leaving your machine.</p>
          <div className="flex flex-wrap justify-center gap-3">
            <Link to="/new" className="hp-btn hp-btn-primary group inline-flex items-center gap-2 rounded-full px-7 py-3.5 text-[15px] font-semibold no-underline">
              Start an analysis<ArrowRight className="size-4 transition-transform duration-300 group-hover:translate-x-1" />
            </Link>
            <Link to="/analyses" className="hp-btn hp-btn-ghost inline-flex items-center gap-2 rounded-full px-7 py-3.5 text-[15px] font-medium no-underline">
              Browse analyses
            </Link>
          </div>
        </Reveal>
      </section>

      <footer className="relative z-10 border-t border-white/[0.06]">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-4 px-6 py-8 text-[13px] text-faint">
          <span className="flex items-center gap-3"><LogoMark size={22} /><Wordmark className="text-[14px]" /><span className="opacity-40">·</span>MIT licensed</span>
          <span className="flex gap-6">
            {[["/overview", "Dashboard"], ["/analyses", "Analyses"], ["/new", "New analysis"], ["/settings", "Settings"]].map(([to, t]) => (
              <Link key={to} to={to} className="text-faint no-underline transition-colors hover:text-ink">{t}</Link>
            ))}
          </span>
        </div>
      </footer>
    </div>
  );
}
