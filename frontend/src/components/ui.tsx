import { type ReactNode, useState } from "react";
import { AlertTriangle, CheckCircle2, Loader2, Info, XCircle } from "lucide-react";
import { Highlight, themes } from "prism-react-renderer";
import { ApiFailure, type Severity } from "../lib/api";
import { sevClass } from "../lib/format";

export function SeverityBadge({ s, className = "" }: { s?: Severity | string | null; className?: string }) {
  if (!s) return <span className="text-faint">–</span>;
  return <span className={`inline-block rounded border px-1.5 py-px text-[11px] font-semibold tracking-wide ${sevClass[s as Severity] ?? "text-muted border-line"} ${className}`}>{s}</span>;
}

const tone: Record<string, string> = {
  ok: "text-ok border-ok/40 bg-ok/10", warn: "text-sev-medium border-sev-medium/40 bg-sev-medium/10", bad: "text-sev-critical border-sev-critical/40 bg-sev-critical/10",
  info: "text-accent border-accent/40 bg-accent/10", neutral: "text-muted border-line2 bg-panel2", unv: "text-sev-unverified border-sev-unverified/40 bg-sev-unverified/10",
};
export function Pill({ children, t = "neutral", title }: { children: ReactNode; t?: keyof typeof tone; title?: string }) {
  return <span title={title} className={`inline-block rounded border px-1.5 py-px text-[11px] ${tone[t]}`}>{children}</span>;
}
export function statusTone(s: string): keyof typeof tone {
  if (["EXECUTED", "OK", "SUCCEEDED", "COMPLETED", "COMPATIBLE", "CLEAN", "ready", "ok", "DIRECT", "EXECUTION_VERIFIED", "DATA_VERIFIED", "SYNTHETIC_DATA_VERIFIED", "STATICALLY_DETERMINED", "VERIFIED", "MATCH"].includes(s)) return "ok";
  if (["FAILED", "INCOMPATIBLE", "ERROR", "BASELINE_FAILED", "REJECTED", "LLM_UNAVAILABLE", "unreachable", "unavailable", "DIFFERENCE"].includes(s)) return "bad";
  if (["INCOMPLETE", "PARTIAL", "BLOCKED", "MANUAL_REVIEW", "SKIPPED", "SKIPPED_UNRESOLVED", "model_missing", "disabled", "NOT_TESTED", "NOT_RUN", "INFERRED", "RUNNING", "QUEUED", "COMPLETED_WITH_LIMITATIONS", "ROLLED_BACK", "TIMED_OUT"].includes(s) || s.startsWith("SKIPPED")) return "warn";
  if (s === "UNVERIFIED" || s === "UNRESOLVED") return "unv";
  return "neutral";
}
export const StatusPill = ({ s }: { s?: string | null }) => (s ? <Pill t={statusTone(s)}>{s}</Pill> : <span className="text-faint">–</span>);

export function Panel({ title, actions, children, className = "", pad = true }: { title?: ReactNode; actions?: ReactNode; children: ReactNode; className?: string; pad?: boolean }) {
  return (
    <section className={`rounded-md border border-line bg-panel ${className}`}>
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 border-b border-line px-3 py-2">
          <h2 className="text-[12px] font-semibold uppercase tracking-wider text-muted">{title}</h2>
          <div className="flex items-center gap-2">{actions}</div>
        </header>
      )}
      <div className={pad ? "p-3" : ""}>{children}</div>
    </section>
  );
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-4 flex items-start justify-between gap-4">
      <div>
        <h1 className="text-[17px] font-semibold text-ink">{title}</h1>
        {subtitle && <p className="mt-0.5 max-w-3xl text-muted">{subtitle}</p>}
      </div>
      <div className="flex shrink-0 items-center gap-2">{actions}</div>
    </div>
  );
}

export function Button({ children, onClick, variant = "default", disabled, type = "button", title, busy }: {
  children: ReactNode; onClick?: () => void; variant?: "default" | "primary" | "danger" | "ghost"; disabled?: boolean; type?: "button" | "submit"; title?: string; busy?: boolean;
}) {
  const v = {
    default: "border-line2 bg-panel2 text-ink hover:bg-line", primary: "border-accent/60 bg-accent/15 text-accent hover:bg-accent/25",
    danger: "border-sev-critical/50 bg-sev-critical/10 text-sev-critical hover:bg-sev-critical/20", ghost: "border-transparent text-muted hover:bg-panel2 hover:text-ink",
  }[variant];
  return (
    <button type={type} title={title} disabled={disabled || busy} onClick={onClick}
      className={`inline-flex items-center gap-1.5 rounded border px-2.5 py-1 text-[12px] font-medium transition-colors ${v}`}>
      {busy && <Loader2 className="size-3.5 animate-spin" />}
      {children}
    </button>
  );
}

export function Spinner({ label = "Loading…" }: { label?: string }) {
  return <div className="flex items-center gap-2 p-6 text-muted"><Loader2 className="size-4 animate-spin" />{label}</div>;
}

export function ErrorBox({ error, retry }: { error: ApiFailure | Error | string; retry?: () => void }) {
  const msg = typeof error === "string" ? error : error.message;
  const code = error instanceof ApiFailure ? error.code : undefined;
  return (
    <div className="flex items-start gap-2 rounded border border-sev-critical/40 bg-sev-critical/10 p-3 text-sev-critical" role="alert">
      <XCircle className="mt-0.5 size-4 shrink-0" />
      <div className="flex-1"><div>{msg}</div>{code && <div className="mono text-[11px] opacity-70">{code}</div>}</div>
      {retry && <Button onClick={retry}>Retry</Button>}
    </div>
  );
}

export function Empty({ title, hint, action }: { title: string; hint?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-center gap-2 rounded border border-dashed border-line2 p-8 text-center">
      <Info className="size-5 text-faint" />
      <div className="text-ink">{title}</div>
      {hint && <div className="max-w-xl text-muted">{hint}</div>}
      {action}
    </div>
  );
}

export function Notice({ kind = "info", children }: { kind?: "info" | "warn" | "ok" | "bad"; children: ReactNode }) {
  const c = { info: "border-accent/40 bg-accent/10 text-ink", warn: "border-sev-medium/40 bg-sev-medium/10 text-ink", ok: "border-ok/40 bg-ok/10 text-ink", bad: "border-sev-critical/40 bg-sev-critical/10 text-ink" }[kind];
  const I = { info: Info, warn: AlertTriangle, ok: CheckCircle2, bad: XCircle }[kind];
  const ic = { info: "text-accent", warn: "text-sev-medium", ok: "text-ok", bad: "text-sev-critical" }[kind];
  return <div className={`flex items-start gap-2 rounded border p-2.5 ${c}`}><I className={`mt-0.5 size-4 shrink-0 ${ic}`} /><div className="flex-1">{children}</div></div>;
}

export function Tabs<T extends string>({ tabs, value, onChange }: { tabs: { id: T; label: ReactNode }[]; value: T; onChange: (t: T) => void }) {
  return (
    <div className="mb-3 flex gap-1 border-b border-line" role="tablist">
      {tabs.map((t) => (
        <button key={t.id} role="tab" aria-selected={value === t.id} onClick={() => onChange(t.id)}
          className={`-mb-px border-b-2 px-3 py-1.5 text-[12px] font-medium ${value === t.id ? "border-accent text-ink" : "border-transparent text-muted hover:text-ink"}`}>
          {t.label}
        </button>
      ))}
    </div>
  );
}

export function KV({ k, children }: { k: string; children: ReactNode }) {
  return <div className="flex gap-3 py-0.5"><dt className="w-40 shrink-0 text-muted">{k}</dt><dd className="min-w-0 flex-1 break-words">{children}</dd></div>;
}

export function Table({ head, children, dense }: { head: ReactNode[]; children: ReactNode; dense?: boolean }) {
  return (
    <div className="overflow-x-auto">
      <table className={`w-full border-collapse text-left ${dense ? "text-[12px]" : ""}`}>
        <thead><tr className="border-b border-line text-[11px] uppercase tracking-wider text-muted">{head.map((h, i) => <th key={i} className="px-2 py-1.5 font-semibold">{h}</th>)}</tr></thead>
        <tbody className="divide-y divide-line/70">{children}</tbody>
      </table>
    </div>
  );
}
export const Td = ({ children, className = "", mono }: { children?: ReactNode; className?: string; mono?: boolean }) => <td className={`px-2 py-1.5 align-top ${mono ? "mono text-[12px]" : ""} ${className}`}>{children}</td>;

export function Stat({ label, value, sub, tone: t }: { label: string; value: ReactNode; sub?: ReactNode; tone?: "bad" | "ok" | "warn" }) {
  const c = t === "bad" ? "text-sev-critical" : t === "ok" ? "text-ok" : t === "warn" ? "text-sev-medium" : "text-ink";
  return (
    <div className="rounded-md border border-line bg-panel px-3 py-2.5">
      <div className="text-[11px] uppercase tracking-wider text-muted">{label}</div>
      <div className={`mt-0.5 text-2xl font-semibold tabular-nums ${c}`}>{value}</div>
      {sub && <div className="mt-0.5 text-[12px] text-muted">{sub}</div>}
    </div>
  );
}

/** Syntax-highlighted code. `highlight` marks 1-based inclusive line ranges. */
export function Code({ code, language = "sql", startLine = 1, highlight, maxHeight, onLineClick }: {
  code: string; language?: string; startLine?: number; highlight?: [number, number][]; maxHeight?: number; onLineClick?: (line: number) => void;
}) {
  const hl = (n: number) => highlight?.some(([a, b]) => n >= a && n <= b);
  return (
    <Highlight theme={themes.vsDark} code={code.replace(/\n$/, "")} language={language}>
      {({ tokens, getLineProps, getTokenProps }) => (
        <pre className="overflow-auto rounded border border-line bg-[#0b0e13] py-2 text-[12px] leading-5" style={maxHeight ? { maxHeight } : undefined}>
          {tokens.map((line, i) => {
            const n = i + startLine;
            const { style: _s, ...lp } = getLineProps({ line });
            void _s;
            return (
              <div key={i} {...lp} data-line={n} onClick={onLineClick ? () => onLineClick(n) : undefined}
                className={`flex ${hl(n) ? "bg-accent/15" : ""} ${onLineClick ? "cursor-pointer hover:bg-panel2" : ""}`}>
                <span className="w-10 shrink-0 select-none pr-3 text-right text-faint">{n}</span>
                <span className="whitespace-pre pr-3">{line.map((t, k) => { const { style, ...tp } = getTokenProps({ token: t }); return <span key={k} {...tp} style={style} />; })}</span>
              </div>
            );
          })}
        </pre>
      )}
    </Highlight>
  );
}

export function useToggle(initial = false): [boolean, () => void] {
  const [v, s] = useState(initial);
  return [v, () => s((x) => !x)];
}
