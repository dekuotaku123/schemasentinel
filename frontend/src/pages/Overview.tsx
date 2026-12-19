import { Link } from "react-router-dom";
import { Bar, BarChart, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { ArrowRight, Check, Plus } from "lucide-react";
import { type AnalysisOut, type Finding, type LlmStatus, type Page, SEVERITIES, get } from "../lib/api";
import { useAsync } from "../lib/hooks";
import { fmtDuration, isHighRisk, relTime, sevColor } from "../lib/format";
import { Empty, ErrorBox, SeverityBadge, Spinner, StatusPill, statusTone } from "../components/ui";
import { AgentBlueprint, PinTitle, TerminalChrome } from "../components/board";

interface CompatRow { id: string; status: string; backend?: string; data_provenance?: string; finished_at?: string; summary: { executed?: number; failed?: number; not_executed?: number; duration_ms?: number } }

const sevText: Record<string, string> = { CRITICAL: "text-[#ff7a6e]", HIGH: "text-[#ffa36e]", MEDIUM: "text-[#ffd36e]", LOW: "text-[#8fc4ff]", INFORMATIONAL: "text-[#bdb6aa]", UNVERIFIED: "text-[#c9a8ff]" };

function LatestTerminal({ a }: { a: AnalysisOut }) {
  const counts = SEVERITIES.filter((s) => (a.finding_counts[s] ?? 0) > 0).map((s) => `${a.finding_counts[s]} ${s}`);
  const done = Object.entries(a.stages).filter(([, v]) => v).map(([k]) => k.replace(/_/g, " "));
  return (
    <TerminalChrome title={`latest analysis · ${relTime(a.updated_at)}`}>
      <div className="mono space-y-1 px-4 py-4 text-[12.5px] leading-relaxed">
        <div><span className="text-[#9a948a]">$</span> analyze <span className="text-[#f2d49b]">"{a.name}"</span></div>
        <div className="pt-1 text-[#9a948a]">[status]   <span className={statusTone(a.status) === "bad" ? "text-[#ff7a6e]" : statusTone(a.status) === "ok" ? "text-[#7fdca6]" : "text-[#ffd36e]"}>{a.status}</span>{a.mode ? ` · ${a.mode}` : ""}</div>
        <div className="text-[#9a948a]">[stages]   <span className="text-[#e6e3dc]">{done.length ? done.join(", ") : "none yet"}</span></div>
        <div className="text-[#9a948a]">[findings] <span className="text-[#e6e3dc]">{counts.length ? counts.join(" · ") : "none recorded"}</span></div>
        <div className="pt-2">
          Overall: {a.overall_severity ? <span className={`font-bold ${sevText[a.overall_severity]}`}>{a.overall_severity}</span> : <span className="text-[#9a948a]">not assessed</span>}
          {a.overall_score != null && <span className="text-[#9a948a]"> (score {a.overall_score})</span>}
        </div>
        {a.error && <div className="truncate text-[#ff7a6e]" title={a.error}>! {a.error}</div>}
      </div>
      <div className="flex justify-end border-t border-white/[0.07] px-4 py-2">
        <Link to={`/analyses/${a.id}/risk`} className="inline-flex items-center gap-1 text-[12px] font-medium text-[#ffb89a] no-underline hover:text-white">Open analysis<ArrowRight className="size-3.5" /></Link>
      </div>
    </TerminalChrome>
  );
}

export default function Overview() {
  const q = useAsync(async () => {
    const [list, llm] = await Promise.all([get<Page<AnalysisOut>>("/analyses?limit=200"), get<LlmStatus>("/llm/status")]);
    const withFindings = list.items.filter((a) => Object.values(a.finding_counts).some((n) => (n ?? 0) > 0)).slice(0, 4);
    const tested = list.items.filter((a) => a.stages.compatibility_tested).slice(0, 5);
    const [findings, compat] = await Promise.all([
      Promise.all(withFindings.map((a) => get<Page<Finding>>(`/analyses/${a.id}/findings?limit=4`).then((p) => p.items.map((f) => ({ f, a }))))),
      Promise.all(tested.map((a) => get<{ items: CompatRow[] }>(`/analyses/${a.id}/compatibility-tests`).then((r) => ({ a, t: r.items[0] })))),
    ]);
    return { list, llm, findings: findings.flat(), compat: compat.filter((c) => c.t) };
  }, []);

  if (q.loading) return <Spinner />;
  if (q.error) return <ErrorBox error={q.error} retry={q.reload} />;
  const { list, llm, findings, compat } = q.data!;
  const items = list.items;
  const counts = SEVERITIES.map((s) => ({ severity: s, count: items.reduce((n, a) => n + (a.finding_counts[s] ?? 0), 0) }));
  const totalFindings = counts.reduce((n, c) => n + c.count, 0);
  const critical = counts.find((c) => c.severity === "CRITICAL")!.count;
  const highRisk = items.filter((a) => isHighRisk(a.overall_severity)).length;
  const tested = items.filter((a) => a.stages.compatibility_tested).length;

  return (
    <div>
      <div className="mb-4 flex items-end justify-between gap-4">
        <h1 className="display text-[22px] text-ink">Your workspace <span className="text-muted">(pin board)</span></h1>
        <span className="hand hidden text-[13px] text-muted sm:inline">every number on this board is read from the backend ↘</span>
      </div>
      {items.length === 0 ? (
        <Empty title="No analyses pinned yet" hint="Create an analysis to parse migrations, map application dependencies and test the migration in an isolated PostgreSQL." action={<Link to="/new" className="btn-orange px-4 py-2"><Plus className="size-4" />Create the first analysis</Link>} />
      ) : (
        <div className="masonry columns-1 md:columns-2 2xl:columns-3">
          {/* hero note */}
          <section className="paper dogear tape tape-r px-6 pb-7 pt-6">
            <h2 className="display text-[38px] leading-[0.95] text-ink">Pre-flight radar<br />for your migrations.</h2>
            <p className="mt-3 max-w-md text-[14px] text-muted">
              {list.total} {list.total === 1 ? "analysis is" : "analyses are"} pinned here. {highRisk} {highRisk === 1 ? "is" : "are"} rated CRITICAL or HIGH; {tested} ran in a disposable sandbox.
            </p>
            <div className="mt-5 flex flex-wrap gap-2.5">
              <Link to="/new" className="btn-orange px-4 py-2 text-[13.5px]"><Plus className="size-4" />New analysis</Link>
              <Link to="/analyses" className="btn-paper px-4 py-2 text-[13.5px]">Browse all<ArrowRight className="size-4" /></Link>
            </div>
          </section>

          {/* stats */}
          <section className="paper tape tape-c grid grid-cols-2 divide-x divide-y divide-dashed divide-line2 overflow-hidden">
            {[
              { v: list.total, l: "Analyses" },
              { v: highRisk, l: "High-risk migrations", bad: highRisk > 0 },
              { v: critical, l: "Critical findings", bad: critical > 0 },
              { v: `${tested}/${list.total}`, l: "Sandbox tested" },
            ].map((s) => (
              <div key={s.l} className="px-5 py-4">
                <div className={`display text-[34px] leading-none tabular-nums ${s.bad ? "text-sev-critical" : "text-ink"}`}>{s.v}</div>
                <div className="mt-1 text-[12.5px] text-muted">{s.l}</div>
              </div>
            ))}
          </section>

          {/* latest */}
          <LatestTerminal a={items[0]} />

          {/* agent blueprint */}
          <section className="blueprint p-5">
            <PinTitle light>13-node agent graph</PinTitle>
            <div className="mt-3"><AgentBlueprint /></div>
            <div className="mt-2 flex flex-wrap items-center gap-2 text-[12px]">
              <span className="rounded border border-white/40 bg-white/10 px-2 py-0.5">model: <b>{llm.model}</b></span>
              <span className={`rounded border px-2 py-0.5 ${llm.status === "ready" ? "border-[#9ff0c0]/60 text-[#c8f7da]" : "border-[#ffd36e]/60 text-[#ffe6a8]"}`}>{llm.status}</span>
              <span className="rounded border border-white/40 bg-white/10 px-2 py-0.5">default mode: {llm.configured_mode}</span>
            </div>
            {llm.status !== "ready" && <p className="mt-2 text-[12px] text-[#d9e6f5]">Live mode is unavailable: {llm.detail} Deterministic mode is unaffected.</p>}
          </section>

          {/* severity chart */}
          <section className="paper p-5">
            <PinTitle>Findings by severity</PinTitle>
            {totalFindings === 0 ? <p className="mt-3 text-muted">No findings have been recorded yet.</p> : (
              <div className="mt-3 h-52">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={counts} layout="vertical" margin={{ left: 8, right: 12 }}>
                    <XAxis type="number" allowDecimals={false} stroke="#958b7b" fontSize={11} tickLine={false} />
                    <YAxis type="category" dataKey="severity" stroke="#5f584d" fontSize={11} width={96} tickLine={false} />
                    <Tooltip cursor={{ fill: "#f2ede1" }} contentStyle={{ background: "#fcfaf4", border: "1px solid #cfc5b1", borderRadius: 8, fontSize: 12 }} />
                    <Bar dataKey="count" radius={[0, 4, 4, 0]} isAnimationActive={false}>{counts.map((c) => <Cell key={c.severity} fill={sevColor[c.severity]} />)}</Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
            )}
          </section>

          {/* recent findings as a checklist */}
          <section className="paper tape tape-l p-5">
            <PinTitle>Recent findings</PinTitle>
            {findings.length === 0 ? <p className="mt-3 text-muted">No findings yet. Run a risk assessment on an analysis.</p> : (
              <ul className="mt-3 space-y-2.5">
                {findings.slice(0, 8).map(({ f, a }) => (
                  <li key={a.id + f.finding_id} className="flex items-start gap-2.5">
                    <Check className="mt-0.5 size-4 shrink-0 text-ok" strokeWidth={3} />
                    <div className="min-w-0 flex-1">
                      <div className="text-[13px] text-ink"><span className="mono text-[12px] text-muted">[{f.rule_id}]</span> {f.rule_name}</div>
                      <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[12px]">
                        <SeverityBadge s={f.severity} /><span className="mono truncate text-muted">{f.schema_object}</span>
                        <span className="text-faint">·</span><Link to={`/analyses/${a.id}/risk`} className="truncate">{a.name}</Link>
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>

          {/* recent analyses */}
          <section className="paper p-5">
            <PinTitle>Recent analyses</PinTitle>
            <ul className="mt-3 divide-y divide-dashed divide-line2">
              {items.slice(0, 8).map((a) => (
                <li key={a.id} className="flex items-center gap-2.5 py-2">
                  <SeverityBadge s={a.overall_severity} />
                  <Link to={`/analyses/${a.id}/risk`} className="min-w-0 flex-1 truncate font-medium text-ink no-underline hover:text-accent-ink">{a.name}</Link>
                  <StatusPill s={a.status} />
                  <span className="w-16 text-right text-[11.5px] text-faint">{relTime(a.created_at)}</span>
                </li>
              ))}
            </ul>
          </section>

          {/* compatibility */}
          <section className="paper p-5">
            <PinTitle>Sandbox test results</PinTitle>
            {compat.length === 0 ? <p className="mt-3 text-muted">No migration has been executed in the sandbox yet.</p> : (
              <ul className="mt-3 space-y-2">
                {compat.map(({ a, t }) => (
                  <li key={t.id} className="rounded-md border border-line bg-white/60 px-3 py-2">
                    <div className="flex items-center gap-2"><Link to={`/analyses/${a.id}/compatibility`} className="min-w-0 flex-1 truncate">{a.name}</Link><StatusPill s={t.status} /></div>
                    <div className="mt-0.5 text-[12px] text-muted">{t.summary.executed ?? 0} executed · {t.summary.failed ?? 0} failed · {fmtDuration(t.summary.duration_ms)}</div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
