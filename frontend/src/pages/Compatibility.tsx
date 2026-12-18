import { useState } from "react";
import { useOutletContext } from "react-router-dom";
import { type Page, get } from "../lib/api";
import { useAsync } from "../lib/hooks";
import { useJob } from "../lib/jobs";
import { fmtDuration, fmtTime } from "../lib/format";
import type { AnalysisCtx } from "../components/AnalysisLayout";
import { Button, Empty, ErrorBox, KV, Notice, PageHeader, Panel, Pill, Spinner, Stat, StatusPill, Table, Tabs, Td } from "../components/ui";

interface TestRow { id: string; status: string; backend: string; server_version?: string | null; data_provenance: string; started_at?: string | null; finished_at?: string | null; summary: Summary; notes: string[] }
interface Summary { status: string; duration_ms?: number; statement_count?: number; executed?: number; failed?: number; not_executed?: number; cleanup?: Record<string, unknown> | null; queries_introduced?: number; orm_introduced?: number; structural_introduced?: number; crosscheck?: string; notes?: string[] }
interface ResultRow { seq: number; kind: string; reference?: string | null; status: string; sqlstate?: string | null; message?: string | null; detail: Record<string, unknown> }
interface TestDetail extends TestRow { results: Page<ResultRow> }
interface Col { name: string; data_type: string; nullable: boolean }
interface SchemaModelLite { tables: Record<string, { name: string; columns: Col[] }> }
type Kind = "STATEMENT" | "QUERY" | "ORM" | "STRUCTURAL" | "CROSSCHECK";

const KIND_LABEL: Record<Kind, string> = { STATEMENT: "Migration statements", QUERY: "Application SQL (PREPARE)", ORM: "ORM mappings", STRUCTURAL: "Structural checks", CROSSCHECK: "Static vs database" };
const PROV: Record<string, string> = { NONE: "no data", SYNTHETIC: "synthetic data (not production)", SYNTHETIC_DATA: "synthetic data (not production)", EMPTY: "empty tables" };

function schemaDiff(before?: SchemaModelLite | null, after?: SchemaModelLite | null) {
  if (!before || !after) return [];
  const rows: { table: string; column: string; state: "added" | "removed" | "changed"; before?: string; after?: string }[] = [];
  const names = new Set([...Object.keys(before.tables), ...Object.keys(after.tables)]);
  for (const t of [...names].sort()) {
    const b = before.tables[t], a = after.tables[t];
    if (!b) { rows.push({ table: t, column: "(table)", state: "added" }); continue; }
    if (!a) { rows.push({ table: t, column: "(table)", state: "removed" }); continue; }
    const bc = Object.fromEntries(b.columns.map((c) => [c.name, c])), ac = Object.fromEntries(a.columns.map((c) => [c.name, c]));
    for (const n of new Set([...Object.keys(bc), ...Object.keys(ac)])) {
      const x = bc[n], y = ac[n];
      const d = (c: Col) => `${c.data_type}${c.nullable ? "" : " NOT NULL"}`;
      if (!x) rows.push({ table: t, column: n, state: "added", after: d(y) });
      else if (!y) rows.push({ table: t, column: n, state: "removed", before: d(x) });
      else if (d(x) !== d(y)) rows.push({ table: t, column: n, state: "changed", before: d(x), after: d(y) });
    }
  }
  return rows;
}

export default function Compatibility() {
  const { analysis: a, reload } = useOutletContext<AnalysisCtx>();
  const [kind, setKind] = useState<Kind>("STATEMENT");
  const [sel, setSel] = useState<string>();
  const tests = useAsync(() => get<{ items: TestRow[] }>(`/analyses/${a.id}/compatibility-tests`), [a.id, a.updated_at]);
  const job = useJob(() => { reload(); tests.reload(); });
  const cur = tests.data?.items.find((t) => t.id === sel) ?? tests.data?.items[0];
  const detail = useAsync(() => (cur ? get<TestDetail>(`/analyses/${a.id}/compatibility-tests/${cur.id}?kind=${kind}&limit=500`) : Promise.resolve(undefined)), [cur?.id, kind]);
  const schemas = useAsync(() => (cur ? get<{ sandbox_before: { model: SchemaModelLite } | null; sandbox_after: { model: SchemaModelLite } | null }>(`/analyses/${a.id}/schema`) : Promise.resolve(undefined)), [cur?.id]);
  const diff = schemaDiff(schemas.data?.sandbox_before?.model, schemas.data?.sandbox_after?.model);
  const canRun = a.stages.baseline && a.migration_count > 0;
  const s = cur?.summary;
  const cleanup = s?.cleanup as { ok?: boolean; status?: string; detail?: string; actions?: string[] } | null | undefined;

  return (
    <div>
      <PageHeader title="Compatibility testing" subtitle="Migrations run in a throw-away PostgreSQL instance, never against your database."
        actions={<Button variant="primary" busy={job.running} disabled={!canRun} title={canRun ? undefined : "needs a baseline schema and at least one migration"} onClick={() => job.start(`/analyses/${a.id}/compatibility-tests`)}>Run in isolated PostgreSQL</Button>} />
      {job.error && <div className="mb-3"><ErrorBox error={job.error} /></div>}
      {job.job?.status === "FAILED" && <div className="mb-3"><ErrorBox error={job.job.error ?? "compatibility test failed"} /></div>}
      {tests.loading ? <Spinner /> : tests.error ? <ErrorBox error={tests.error} retry={tests.reload} /> : !cur ? (
        <>
          <div className="mb-3"><Notice kind="warn"><b>NOT TESTED against a database.</b> Any assessment shown for this analysis is static only: the migration SQL was analysed but not executed, so application compatibility is unverified.</Notice></div>
          <Empty title="No compatibility test has been run" hint={canRun ? "Run the migrations in an isolated PostgreSQL sandbox to see which statements execute and which application queries break." : "Set a baseline schema and add migrations first."} />
        </>
      ) : (
        <div className="space-y-4">
          {cur.status === "COMPLETED" || cur.status === "COMPLETED_WITH_LIMITATIONS" || cur.status === "FAILED" || cur.status === "BASELINE_FAILED" ? (
            <Notice kind="ok">Executed in a <b>real, isolated PostgreSQL {cur.server_version ?? ""}</b> instance (backend: <b>{cur.backend}</b>) with <b>{PROV[cur.data_provenance] ?? cur.data_provenance}</b>. Passing here does not prove production safety: locks, data volume and traffic are not reproduced.</Notice>
          ) : <Notice kind="warn"><b>The sandbox did not complete ({cur.status}).</b> Results below are partial; treat compatibility as unverified.</Notice>}
          {(tests.data?.items.length ?? 0) > 1 && (
            <div className="flex items-center gap-2 text-[12px] text-muted">Run:
              <select aria-label="Test run" className="rounded border border-line2 bg-panel px-2 py-1" value={cur.id} onChange={(e) => setSel(e.target.value)}>
                {tests.data!.items.map((t) => <option key={t.id} value={t.id}>{fmtTime(t.started_at)} · {t.status}</option>)}
              </select></div>
          )}
          <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
            <Stat label="Status" value={<StatusPill s={cur.status} />} sub={fmtDuration(s?.duration_ms)} />
            <Stat label="Executed" value={s?.executed ?? 0} tone="ok" sub={`of ${s?.statement_count ?? 0} statements`} />
            <Stat label="Failed" value={s?.failed ?? 0} tone={(s?.failed ?? 0) > 0 ? "bad" : undefined} />
            <Stat label="Not executed" value={s?.not_executed ?? 0} tone={(s?.not_executed ?? 0) > 0 ? "warn" : undefined} sub="blocked / manual review" />
            <Stat label="Broken app code" value={(s?.queries_introduced ?? 0) + (s?.orm_introduced ?? 0) + (s?.structural_introduced ?? 0)} tone={(s?.queries_introduced ?? 0) + (s?.orm_introduced ?? 0) + (s?.structural_introduced ?? 0) > 0 ? "bad" : "ok"} sub="introduced by the migration" />
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Panel title="Run details"><dl>
              <KV k="Backend">{cur.backend}</KV><KV k="Server version">{cur.server_version ?? "–"}</KV><KV k="Data">{PROV[cur.data_provenance] ?? cur.data_provenance}</KV>
              <KV k="Started">{fmtTime(cur.started_at)}</KV><KV k="Finished">{fmtTime(cur.finished_at)}</KV><KV k="Static cross-check">{s?.crosscheck ? <StatusPill s={s.crosscheck} /> : "–"}</KV>
            </dl>{cur.notes.length > 0 && <ul className="mt-2 list-disc space-y-0.5 pl-5 text-muted">{cur.notes.map((n, i) => <li key={i}>{n}</li>)}</ul>}</Panel>
            <Panel title="Cleanup">
              {!cleanup ? <p className="text-muted">The run did not report cleanup information.</p> : (
                <dl>{Object.entries(cleanup).map(([k, v]) => <KV key={k} k={k.replace(/_/g, " ")}>{typeof v === "boolean" ? <Pill t={v ? "ok" : "bad"}>{v ? "yes" : "no"}</Pill> : Array.isArray(v) ? v.join(", ") || "–" : String(v ?? "–")}</KV>)}</dl>
              )}
            </Panel>
          </div>
          <Panel title="Results" pad={false} actions={<Tabs<Kind> tabs={(Object.keys(KIND_LABEL) as Kind[]).map((k) => ({ id: k, label: KIND_LABEL[k] }))} value={kind} onChange={setKind} />}>
            {detail.loading ? <div className="p-3"><Spinner /></div> : detail.error ? <div className="p-3"><ErrorBox error={detail.error} /></div> : detail.data!.results.items.length === 0 ? (
              <div className="p-4 text-muted">{kind === "STATEMENT" ? "No statements were recorded." : `No ${KIND_LABEL[kind].toLowerCase()} problems were recorded. This is not proof that nothing breaks; see the limitations in the report.`}</div>
            ) : (
              <Table dense head={["#", "Location", "Status", "SQLSTATE", "Message / reason"]}>
                {detail.data!.results.items.map((r) => {
                  const policy = (r.detail?.policy ?? null) as { reason?: string; decision?: string } | null;
                  return (
                    <tr key={r.seq}>
                      <Td mono>{r.seq}</Td><Td mono>{r.reference ?? "–"}{typeof r.detail?.sql === "string" && <div className="mono max-w-[420px] truncate text-faint" title={r.detail.sql as string}>{r.detail.sql as string}</div>}</Td>
                      <Td><StatusPill s={r.status} /></Td><Td mono>{r.sqlstate ?? "–"}</Td>
                      <Td>{r.message ?? "–"}{policy?.reason && r.kind === "STATEMENT" && r.status !== "EXECUTED" && !(r.message ?? "").includes(policy.reason) && <div className="text-sev-medium">Policy: {policy.reason}</div>}</Td>
                    </tr>
                  );
                })}
              </Table>
            )}
          </Panel>
          <Panel title="Resulting schema: sandbox before vs after" pad={false}>
            {schemas.loading ? <div className="p-3"><Spinner /></div> : diff.length === 0 ? <div className="p-4 text-muted">No schema differences were recorded between the sandbox snapshots, or the snapshots were not captured.</div> : (
              <Table dense head={["Table", "Column", "Change", "Before", "After"]}>
                {diff.map((d, i) => <tr key={i}><Td mono>{d.table}</Td><Td mono>{d.column}</Td><Td><Pill t={d.state === "removed" ? "bad" : d.state === "added" ? "ok" : "warn"}>{d.state}</Pill></Td><Td mono>{d.before ?? "–"}</Td><Td mono>{d.after ?? "–"}</Td></tr>)}
              </Table>
            )}
          </Panel>
        </div>
      )}
    </div>
  );
}
