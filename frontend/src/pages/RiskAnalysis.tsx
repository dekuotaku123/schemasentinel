import { useMemo, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { type Finding, type Page, SEVERITIES, get, post } from "../lib/api";
import { useAsync } from "../lib/hooks";
import type { AnalysisCtx } from "../components/AnalysisLayout";
import { Button, Code, Empty, ErrorBox, KV, Notice, PageHeader, Panel, Pill, SeverityBadge, Spinner, StatusPill, Table, Td } from "../components/ui";

const sel = "rounded border border-line2 bg-panel px-2 py-1 text-[12px]";

export function FindingDetail({ f }: { f: Finding }) {
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2"><SeverityBadge s={f.severity} /><span className="mono text-[12px]">{f.rule_id}</span><span className="font-semibold">{f.rule_name}</span></div>
      <p>{f.description}</p>
      <dl>
        <KV k="Schema object"><span className="mono">{f.schema_object}</span></KV>
        <KV k="Category">{f.risk_category}</KV>
        <KV k="Verification"><StatusPill s={f.verification_status} /></KV>
        <KV k="Compatibility"><StatusPill s={f.compatibility_status} /></KV>
        <KV k="Why this severity">{f.severity_reason || "–"}</KV>
        <KV k="Score">{f.score} {f.score_factors.length > 0 && <span className="text-muted">({f.score_factors.map((x) => `${x.name} +${x.points}`).join(", ")})</span>}</KV>
        {f.migration_file && <KV k="Migration"><span className="mono">{f.migration_file}{f.line ? `:${f.line}` : ""}</span></KV>}
      </dl>
      {f.unverified_conditions.length > 0 && <Notice kind="warn"><b>Not established:</b><ul className="list-disc pl-4">{f.unverified_conditions.map((u, i) => <li key={i}>{u}</li>)}</ul></Notice>}
      <div>
        <h3 className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-muted">Evidence ({f.evidence.length})</h3>
        <div className="space-y-2">
          {f.evidence.map((e) => (
            <div key={e.evidence_id} className="rounded border border-line p-2">
              <div className="mb-1 flex flex-wrap items-center gap-2 text-[12px]"><Pill t="info">{e.type}</Pill><span className="mono">{e.reference}{e.line ? `:${e.line}` : ""}</span><StatusPill s={e.verification_result} /><span className="mono text-faint">{e.evidence_id}</span></div>
              {e.detail && <div className="mb-1 text-muted">{e.detail}</div>}
              {e.statement && <Code code={e.statement} language={e.type === "CODE_REFERENCE" ? "python" : "sql"} maxHeight={160} />}
            </div>
          ))}
        </div>
      </div>
      {f.affected_code.length > 0 && (
        <div>
          <h3 className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-muted">Affected application code ({f.affected_code.length})</h3>
          <Table head={["Location", "Function", "Confidence", "Snippet"]} dense>
            {f.affected_code.slice(0, 40).map((c, i) => <tr key={i}><Td mono>{c.file}:{c.line}</Td><Td mono>{c.function ?? "–"}</Td><Td><StatusPill s={c.confidence} /></Td><Td mono className="max-w-[320px] truncate text-muted" >{c.snippet}</Td></tr>)}
          </Table>
        </div>
      )}
      {f.recommendation && (
        <div>
          <h3 className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-muted">Recommended change</h3>
          <p className="mb-2">{f.recommendation.summary}</p>
          <ol className="space-y-1.5">
            {f.recommendation.steps.map((s, i) => (
              <li key={i} className="rounded border border-line p-2"><div className="flex items-center gap-2"><Pill t={s.deferred ? "warn" : "info"}>{s.phase}</Pill><b>{s.title}</b>{s.deferred && <span className="text-muted">deferred — not run automatically</span>}</div>
                <div className="mt-1 text-muted">{s.detail}</div>{s.sql && <div className="mt-1"><Code code={s.sql} maxHeight={120} /></div>}</li>
            ))}
          </ol>
          {f.recommendation.rollback_notes.length > 0 && <div className="mt-2 text-muted">Rollback: {f.recommendation.rollback_notes.join(" ")}</div>}
        </div>
      )}
    </div>
  );
}

export default function RiskAnalysis() {
  const { analysis: a, reload } = useOutletContext<AnalysisCtx>();
  const [severity, setSeverity] = useState("");
  const [table, setTable] = useState("");
  const [migration, setMigration] = useState("");
  const [category, setCategory] = useState("");
  const [rule, setRule] = useState("");
  const [selected, setSelected] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string>();
  const q = useAsync(async () => {
    const qs = new URLSearchParams({ limit: "200" });
    if (severity) qs.set("severity", severity);
    if (rule) qs.set("rule_id", rule);
    if (table) qs.set("schema_object", table);
    return get<Page<Finding>>(`/analyses/${a.id}/findings?${qs}`);
  }, [a.id, a.updated_at, severity, table, rule]);
  const all = useAsync(() => get<Page<Finding>>(`/analyses/${a.id}/findings?limit=200`), [a.id, a.updated_at]);
  const cats = useMemo(() => [...new Set((all.data?.items ?? []).map((f) => f.risk_category))].sort(), [all.data]);
  const migs = useMemo(() => [...new Set((all.data?.items ?? []).map((f) => f.migration_file).filter(Boolean) as string[])].sort(), [all.data]);
  const rules = useMemo(() => [...new Set((all.data?.items ?? []).map((f) => f.rule_id))].sort(), [all.data]);

  const run = async () => { setBusy(true); setErr(undefined); try { await post(`/analyses/${a.id}/risk-assessment`); reload(); q.reload(); all.reload(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); } };
  const items = (q.data?.items ?? []).filter((f) => (!migration || f.migration_file === migration) && (!category || f.risk_category === category));
  const cur = items.find((f) => f.finding_id === selected) ?? items[0];
  const counts = a.finding_counts;

  return (
    <div>
      <PageHeader title="Risk analysis" subtitle="Deterministic rules with validated evidence. A finding without verifiable evidence is never shown."
        actions={<Button variant="primary" onClick={run} busy={busy}>{a.stages.assessed ? "Re-run static assessment" : "Run static assessment"}</Button>} />
      {err && <div className="mb-3"><ErrorBox error={err} /></div>}
      {a.report_source === "static" && <div className="mb-3"><Notice kind="warn">This is a static assessment: the migration was <b>not executed</b> in a database, so application compatibility is untested. Use the Compatibility page or a full investigation.</Notice></div>}
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <select aria-label="Severity" className={sel} value={severity} onChange={(e) => setSeverity(e.target.value)}><option value="">All severities</option>{SEVERITIES.map((s) => <option key={s} value={s}>{s}{counts[s] ? ` (${counts[s]})` : ""}</option>)}</select>
        <input aria-label="Table or object" className={`${sel} w-48`} placeholder="table / object contains…" value={table} onChange={(e) => setTable(e.target.value)} />
        <select aria-label="Migration" className={sel} value={migration} onChange={(e) => setMigration(e.target.value)}><option value="">All migrations</option>{migs.map((m) => <option key={m}>{m}</option>)}</select>
        <select aria-label="Category" className={sel} value={category} onChange={(e) => setCategory(e.target.value)}><option value="">All categories</option>{cats.map((m) => <option key={m}>{m}</option>)}</select>
        <select aria-label="Rule" className={sel} value={rule} onChange={(e) => setRule(e.target.value)}><option value="">All rules</option>{rules.map((m) => <option key={m}>{m}</option>)}</select>
        {(severity || table || migration || category || rule) && <Button variant="ghost" onClick={() => { setSeverity(""); setTable(""); setMigration(""); setCategory(""); setRule(""); }}>Clear filters</Button>}
      </div>
      {q.loading ? <Spinner /> : q.error ? <ErrorBox error={q.error} retry={q.reload} /> : (all.data?.total ?? 0) === 0 ? (
        <Empty title="No findings recorded" hint={a.stages.assessed ? "The assessment produced no findings. That does not prove the migration is safe; see the report’s limitations." : "Run the static assessment (or a full investigation) to analyse the migrations."} />
      ) : items.length === 0 ? <Empty title="No findings match the filters" /> : (
        <div className="grid gap-4 xl:grid-cols-[minmax(420px,5fr)_7fr]">
          <Panel title={`Findings (${items.length})`} pad={false}>
            <div className="max-h-[75vh] overflow-auto">
              <Table head={["Severity", "Rule", "Object", "Status"]} dense>
                {items.map((f) => (
                  <tr key={f.finding_id} onClick={() => setSelected(f.finding_id)} className={`cursor-pointer hover:bg-panel2/60 ${cur?.finding_id === f.finding_id ? "bg-panel2" : ""}`}>
                    <Td><SeverityBadge s={f.severity} /></Td><Td mono>{f.rule_id}</Td><Td mono className="max-w-[220px] truncate">{f.schema_object}</Td>
                    <Td><div className="flex flex-col gap-1"><StatusPill s={f.verification_status} />{f.compatibility_status !== "NOT_TESTED" && <StatusPill s={f.compatibility_status} />}</div></Td>
                  </tr>
                ))}
              </Table>
            </div>
          </Panel>
          {cur && <Panel title="Finding detail"><FindingDetail f={cur} /></Panel>}
        </div>
      )}
    </div>
  );
}
