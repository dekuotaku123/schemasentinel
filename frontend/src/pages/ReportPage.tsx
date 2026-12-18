import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import { type Report, SEVERITIES, get, request } from "../lib/api";
import { useAsync } from "../lib/hooks";
import { download, isHighRisk, safeFileName } from "../lib/format";
import type { AnalysisCtx } from "../components/AnalysisLayout";
import { Button, Empty, ErrorBox, KV, Notice, PageHeader, Panel, Pill, SeverityBadge, Spinner, Stat, StatusPill, Table, Td } from "../components/ui";
import { FindingDetail } from "./RiskAnalysis";

const SOURCE_LABEL: Record<string, string> = { static: "Static analysis only (nothing was executed)", compatibility: "Static analysis plus isolated PostgreSQL execution", agent: "Full agent investigation" };

export default function ReportPage() {
  const { analysis: a } = useOutletContext<AnalysisCtx>();
  const [open, setOpen] = useState<string>();
  const [err, setErr] = useState<string>();
  const r = useAsync(() => (a.stages.assessed ? get<{ report_source: string; report: Report }>(`/analyses/${a.id}/report`) : Promise.resolve(undefined)), [a.id, a.updated_at]);

  if (!a.stages.assessed) return <Empty title="No report yet" hint="Run the static assessment, a compatibility test or a full investigation. The report is built from their results." />;
  if (r.loading) return <Spinner />;
  if (r.error) return <ErrorBox error={r.error} retry={r.reload} />;
  const src = r.data!.report_source;
  const rep = r.data!.report;
  const base = safeFileName(`${a.name}_report`);
  const dlJson = () => download(`${base}.json`, JSON.stringify(rep, null, 2), "application/json");
  const dlMd = async () => {
    setErr(undefined);
    try { download(`${base}.md`, await request<string>(`/analyses/${a.id}/report?format=markdown`, { raw: true }), "text/markdown"); } catch (e) { setErr((e as Error).message); }
  };
  const byId = Object.fromEntries(rep.findings.map((f) => [f.finding_id, f]));
  const top = rep.findings.filter((f) => isHighRisk(f.severity));
  const files = [...new Set(rep.findings.flatMap((f) => f.affected_files))].sort();
  const sb = rep.sandbox;
  const unresolved = rep.unresolved_finding_ids.map((id) => byId[id]).filter(Boolean);
  const notRun = sb?.not_executed ?? [];
  const compat = rep.compatibility as { status?: string; reason?: string; incompatible_findings?: string[]; [k: string]: unknown };
  const evidence = rep.findings.flatMap((f) => f.evidence.map((e) => ({ ...e, finding_id: f.finding_id })));

  return (
    <div className="space-y-4">
      <PageHeader title="Migration report" subtitle={SOURCE_LABEL[src] ?? src}
        actions={<><Button onClick={dlMd}>Download Markdown</Button><Button onClick={dlJson}>Download JSON</Button></>} />
      {err && <ErrorBox error={err} />}
      <Notice kind={rep.mode.degraded ? "warn" : "info"}><b>{rep.mode.label}</b></Notice>
      {src === "static" && <Notice kind="warn">The migration was <b>not executed</b> in a database. Application compatibility is <b>untested</b>.</Notice>}

      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        <Stat label="Overall assessment" value={<SeverityBadge s={rep.overall.severity} />} sub={rep.overall.score != null ? `risk score ${rep.overall.score}` : undefined} />
        {SEVERITIES.filter((s) => ["CRITICAL", "HIGH", "MEDIUM", "UNVERIFIED"].includes(s)).map((s) => <Stat key={s} label={s} value={rep.overall.counts?.[s] ?? 0} tone={s === "CRITICAL" && (rep.overall.counts?.[s] ?? 0) > 0 ? "bad" : undefined} />)}
      </div>

      <Panel title="Summary">
        <p className="whitespace-pre-wrap">{rep.narrative.executive_summary}</p>
        <p className="mt-2 text-[11px] text-faint">Text source: {rep.narrative.source}{rep.narrative.model ? ` (${rep.narrative.model})` : ""}. The severity, evidence and findings are produced by deterministic rules in every mode.</p>
        {rep.narrative.rejected?.length > 0 && <p className="mt-1 text-[11px] text-sev-medium">{rep.narrative.rejected.length} model-written passage(s) were rejected by validation and replaced with deterministic text.</p>}
      </Panel>

      <Panel title={`Critical and high-risk findings (${top.length})`} pad={false}>
        {top.length === 0 ? <div className="p-4 text-muted">No CRITICAL or HIGH findings. This is not a statement that the migration is safe; see the unresolved items and limitations below.</div> : (
          <div className="divide-y divide-line">
            {top.map((f) => (
              <div key={f.finding_id} className="p-3">
                <button className="flex w-full items-center gap-2 text-left" onClick={() => setOpen(open === f.finding_id ? undefined : f.finding_id)} aria-expanded={open === f.finding_id}>
                  <SeverityBadge s={f.severity} /><span className="font-medium">{f.rule_name}</span><span className="mono text-[12px] text-muted">{f.schema_object}</span><span className="ml-auto"><StatusPill s={f.verification_status} /></span>
                </button>
                {rep.narrative.finding_explanations?.[f.finding_id] && <p className="mt-1 text-muted">{rep.narrative.finding_explanations[f.finding_id]}</p>}
                {open === f.finding_id && <div className="mt-3 border-t border-line pt-3"><FindingDetail f={f} /></div>}
              </div>
            ))}
          </div>
        )}
      </Panel>

      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title={`Affected files (${files.length})`}>
          {files.length === 0 ? <p className="text-muted">No application files were linked to a finding{rep.application_dependencies ? "" : " (the repository was not analysed)"}.</p> : <ul className="mono space-y-0.5 text-[12px]">{files.map((f) => <li key={f}>{f}</li>)}</ul>}
        </Panel>
        <Panel title="Compatibility">
          <dl>
            <KV k="Status"><StatusPill s={compat?.status ?? "NOT_TESTED"} /></KV>
            {compat?.reason && <KV k="Reason">{compat.reason}</KV>}
            {compat?.incompatible_findings && <KV k="Incompatible findings">{compat.incompatible_findings.length ? compat.incompatible_findings.map((id) => <span key={id} className="mr-1"><Pill t="bad">{byId[id]?.rule_id ?? id}</Pill></span>) : "none established"}</KV>}
            <KV k="Application dependencies">{rep.application_dependencies ? `${rep.application_dependencies.dependencies} found, ${rep.application_dependencies.unresolved} unresolved` : "not analysed"}</KV>
          </dl>
        </Panel>
      </div>

      <Panel title="Database execution results" pad={false}>
        {!sb ? <div className="p-4 text-muted">The migration was not executed in a database. The findings are static and unverified against a real PostgreSQL instance.</div> : (
          <>
            <div className="border-b border-line p-3"><dl>
              <KV k="Status"><StatusPill s={sb.status} /></KV><KV k="Backend">{sb.backend} · PostgreSQL {sb.server_version ?? "?"}</KV>
              <KV k="Data">{sb.data_provenance === "SYNTHETIC" ? "synthetic fixture (not production data)" : "no data loaded"}</KV>
              <KV k="Statements">{sb.executed} executed · {sb.failed} failed · {sb.not_executed.length} not executed</KV>
            </dl></div>
            <Table dense head={["Location", "Status", "Error / note"]}>
              {sb.statements.map((s) => <tr key={s.index}><Td mono>{s.migration_file}:{s.line_start}</Td><Td><StatusPill s={s.status} /></Td><Td>{s.error ? `${s.error.sqlstate ?? ""} ${s.error.message ?? ""}` : s.note ?? "–"}</Td></tr>)}
            </Table>
          </>
        )}
      </Panel>

      <Panel title="Migration strategy and expand-and-contract plan">
        {rep.narrative.migration_strategy && <p className="mb-3 whitespace-pre-wrap">{rep.narrative.migration_strategy}</p>}
        {rep.recommendations.length === 0 ? <p className="text-muted">No recommendations were generated for this report.</p> : (
          <div className="space-y-4">
            {rep.recommendations.map((rc) => (
              <div key={rc.finding_id} className="rounded border border-line p-3">
                <div className="flex items-center gap-2"><SeverityBadge s={rc.severity} /><span className="mono text-[12px]">{rc.schema_object}</span></div>
                <p className="mt-1">{rc.summary}</p>
                <ol className="mt-2 space-y-2">
                  {[...rc.steps].sort((x, y) => (x.deploy_order ?? 0) - (y.deploy_order ?? 0)).map((s, i) => (
                    <li key={i} className="border-l-2 border-line2 pl-3">
                      <div className="flex items-center gap-2"><Pill t="info">{s.phase}</Pill><b>{s.title}</b>{s.deferred && <Pill t="warn">deferred</Pill>}</div>
                      <p className="text-muted">{s.detail}</p>
                      {s.sql && <pre className="mono mt-1 overflow-x-auto rounded bg-bg p-2 text-[12px]">{s.sql}</pre>}
                    </li>
                  ))}
                </ol>
                {rc.rollback_notes.length > 0 && <div className="mt-2"><div className="text-[11px] font-semibold uppercase tracking-wider text-muted">Rollback notes</div><ul className="list-disc pl-5 text-muted">{rc.rollback_notes.map((n, i) => <li key={i}>{n}</li>)}</ul></div>}
              </div>
            ))}
          </div>
        )}
        <p className="mt-3 text-[11px] text-faint">Recommended SQL is generated text. SchemaSentinel does not execute it against your database; review and test it yourself.</p>
      </Panel>

      <Panel title="Unresolved uncertainties">
        <ul className="list-disc space-y-1 pl-5">
          {unresolved.map((f) => <li key={f.finding_id}><SeverityBadge s={f.severity} /> <b>{f.rule_name}</b> on <span className="mono">{f.schema_object}</span>{f.unverified_conditions.length > 0 && <>: {f.unverified_conditions.join("; ")}</>}</li>)}
          {notRun.map((s, i) => <li key={`n${i}`}><span className="mono">{s.migration_file}:{s.line}</span> was <b>not executed</b> ({s.status}){s.reason ? `: ${s.reason}` : ""}</li>)}
          {rep.migration_sequence && !rep.migration_sequence.ok && rep.migration_sequence.issues.map((i, k) => <li key={`s${k}`}>Migration sequence: {i.message}</li>)}
          {rep.application_dependencies && rep.application_dependencies.unresolved > 0 && <li>{rep.application_dependencies.unresolved} application reference(s) could not be resolved statically (for example dynamic SQL).</li>}
          {rep.notes.map((n, i) => <li key={`m${i}`}>{n}</li>)}
          {rep.errors.map((n, i) => <li key={`e${i}`} className="text-sev-critical">{n}</li>)}
        </ul>
        {unresolved.length + notRun.length + rep.notes.length + rep.errors.length === 0 && <p className="text-muted">None recorded. See the standing limitations below.</p>}
        <div className="mt-3 border-t border-line pt-2"><div className="text-[11px] font-semibold uppercase tracking-wider text-muted">Standing limitations</div><ul className="mt-1 list-disc space-y-0.5 pl-5 text-muted">{rep.limitations.map((l, i) => <li key={i}>{l}</li>)}</ul></div>
      </Panel>

      <Panel title={`Evidence references (${evidence.length})`} pad={false}>
        {evidence.length === 0 ? <div className="p-4 text-muted">No evidence records.</div> : (
          <Table dense head={["Finding", "Type", "Reference", "Result", "Detail"]}>
            {evidence.map((e) => <tr key={`${e.finding_id}-${e.evidence_id}`}><Td mono>{byId[e.finding_id!]?.rule_id}</Td><Td>{e.type}</Td><Td mono>{e.reference}{e.line ? `:${e.line}` : ""}</Td><Td><StatusPill s={e.verification_result} /></Td><Td>{e.detail}</Td></tr>)}
          </Table>
        )}
      </Panel>
    </div>
  );
}
