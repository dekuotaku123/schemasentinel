import { Link } from "react-router-dom";
import { Bar, BarChart, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { type AnalysisOut, type Finding, type LlmStatus, type Page, SEVERITIES, get } from "../lib/api";
import { useAsync } from "../lib/hooks";
import { fmtDuration, isHighRisk, relTime, sevColor } from "../lib/format";
import { Empty, ErrorBox, Notice, PageHeader, Panel, SeverityBadge, Spinner, Stat, StatusPill, Table, Td } from "../components/ui";

interface CompatRow { id: string; status: string; backend?: string; data_provenance?: string; finished_at?: string; summary: { executed?: number; failed?: number; not_executed?: number; duration_ms?: number } }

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
      <PageHeader title="Overview" subtitle="Every number below is read from the backend." actions={<Link to="/new" className="rounded border border-accent/60 bg-accent/15 px-2.5 py-1 text-[12px] font-medium text-accent no-underline">New analysis</Link>} />
      {items.length === 0 ? (
        <Empty title="No analyses yet" hint="Create an analysis to parse migrations, map application dependencies and test the migration in an isolated PostgreSQL." action={<Link to="/new">Create the first analysis</Link>} />
      ) : (
        <>
          <div className="mb-4 grid grid-cols-2 gap-3 lg:grid-cols-5">
            <Stat label="Analyses" value={list.total} />
            <Stat label="High-risk migrations" value={highRisk} sub="overall CRITICAL or HIGH" tone={highRisk ? "bad" : undefined} />
            <Stat label="Critical findings" value={critical} tone={critical ? "bad" : undefined} />
            <Stat label="Compatibility tested" value={`${tested} / ${list.total}`} sub="ran in a sandbox" />
            <Stat label="Local AI" value={<span className="text-[16px]">{llm.status}</span>} sub={`${llm.model} · default mode ${llm.configured_mode}`} tone={llm.status === "ready" ? "ok" : "warn"} />
          </div>
          <div className="grid gap-4 lg:grid-cols-3">
            <Panel title="Findings by severity" className="lg:col-span-1">
              {totalFindings === 0 ? <div className="p-4 text-muted">No findings have been recorded yet.</div> : (
                <div className="h-56">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={counts} layout="vertical" margin={{ left: 20, right: 12 }}>
                      <XAxis type="number" allowDecimals={false} stroke="#5d6a7a" fontSize={11} />
                      <YAxis type="category" dataKey="severity" stroke="#8b98a8" fontSize={11} width={96} />
                      <Tooltip cursor={{ fill: "#1b222b" }} contentStyle={{ background: "#151a21", border: "1px solid #28313c", fontSize: 12 }} />
                      <Bar dataKey="count" radius={[0, 3, 3, 0]}>{counts.map((c) => <Cell key={c.severity} fill={sevColor[c.severity]} />)}</Bar>
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              )}
            </Panel>
            <Panel title="Recent analyses" className="lg:col-span-2" pad={false}>
              <Table head={["Name", "Status", "Severity", "Findings", "Created"]} dense>
                {items.slice(0, 8).map((a) => (
                  <tr key={a.id} className="hover:bg-panel2/50">
                    <Td><Link to={`/analyses/${a.id}/risk`}>{a.name}</Link></Td><Td><StatusPill s={a.status} /></Td><Td><SeverityBadge s={a.overall_severity} /></Td>
                    <Td>{Object.values(a.finding_counts).reduce((n, c) => n + (c ?? 0), 0)}</Td><Td className="text-muted">{relTime(a.created_at)}</Td>
                  </tr>
                ))}
              </Table>
            </Panel>
            <Panel title="Recent findings" className="lg:col-span-2" pad={false}>
              {findings.length === 0 ? <div className="p-4 text-muted">No findings yet. Run a risk assessment on an analysis.</div> : (
                <Table head={["Severity", "Rule", "Object", "Analysis", "Verification"]} dense>
                  {findings.map(({ f, a }) => (
                    <tr key={a.id + f.finding_id} className="hover:bg-panel2/50">
                      <Td><SeverityBadge s={f.severity} /></Td><Td mono>{f.rule_id}</Td><Td mono>{f.schema_object}</Td>
                      <Td><Link to={`/analyses/${a.id}/risk`}>{a.name}</Link></Td><Td><StatusPill s={f.verification_status} /></Td>
                    </tr>
                  ))}
                </Table>
              )}
            </Panel>
            <Panel title="Compatibility test results" pad={false}>
              {compat.length === 0 ? <div className="p-4 text-muted">No migration has been executed in the sandbox yet.</div> : (
                <Table head={["Analysis", "Result", "Stmts", "Time"]} dense>
                  {compat.map(({ a, t }) => (
                    <tr key={t.id}>
                      <Td><Link to={`/analyses/${a.id}/compatibility`}>{a.name.slice(0, 24)}</Link></Td><Td><StatusPill s={t.status} /></Td>
                      <Td className="text-[12px]">{t.summary.executed ?? 0} ok / {t.summary.failed ?? 0} failed</Td><Td className="text-muted">{fmtDuration(t.summary.duration_ms)}</Td>
                    </tr>
                  ))}
                </Table>
              )}
            </Panel>
          </div>
          {llm.status !== "ready" && <div className="mt-4"><Notice kind="warn">Live (model-assisted) mode is unavailable: {llm.detail} Deterministic mode is unaffected.</Notice></div>}
        </>
      )}
    </div>
  );
}
