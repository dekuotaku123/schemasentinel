import { useEffect, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { type MigrationRow, type Page, type SchemaChange, type StatementRow, get, post } from "../lib/api";
import { useAsync } from "../lib/hooks";
import type { AnalysisCtx } from "../components/AnalysisLayout";
import { Button, Code, Empty, ErrorBox, Notice, PageHeader, Panel, Pill, Spinner, StatusPill, Table, Tabs, Td } from "../components/ui";

interface Diff { changes: SchemaChange[]; simulation_issues: { code: string; level: string; message: string; migration_file?: string; line_start?: number }[]; sequence?: { ok: boolean; issues: { code: string; severity: string; message: string }[]; provided_order: string[]; suggested_order?: string[] | null } | null; notes: string[] }
interface MigDetail { id: string; filename: string; kind: string; content: string }

export default function MigrationExplorer() {
  const { analysis: a, reload } = useOutletContext<AnalysisCtx>();
  const [sel, setSel] = useState<string>();
  const [tab, setTab] = useState<"statements" | "changes" | "issues">("statements");
  const [hl, setHl] = useState<[number, number][]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string>();
  const migs = useAsync(() => get<{ items: MigrationRow[] }>(`/analyses/${a.id}/migrations`), [a.id, a.updated_at]);
  const parsed = a.stages.parsed;
  const cur = migs.data?.items.find((m) => m.id === sel) ?? migs.data?.items[0];
  useEffect(() => { if (!sel && cur) setSel(cur.id); }, [cur, sel]);
  const detail = useAsync(() => (cur ? get<MigDetail>(`/analyses/${a.id}/migrations/${cur.id}`) : Promise.resolve(undefined)), [cur?.id]);
  const stmts = useAsync(() => (parsed && cur ? get<Page<StatementRow>>(`/analyses/${a.id}/statements?migration=${encodeURIComponent(cur.filename)}&limit=200`) : Promise.resolve(undefined)), [cur?.filename, parsed, a.updated_at]);
  const diff = useAsync(() => (parsed ? get<Diff>(`/analyses/${a.id}/schema/diff`) : Promise.resolve(undefined)), [parsed, a.updated_at]);

  const runParse = async () => {
    setBusy(true); setErr(undefined);
    try { await post(`/analyses/${a.id}/parse`); reload(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };
  if (migs.loading) return <Spinner />;
  if (migs.error) return <ErrorBox error={migs.error} retry={migs.reload} />;
  const items = migs.data!.items;
  if (items.length === 0) return <Empty title="No migration files in this analysis" hint="Add migrations from the New analysis page, or call POST /migrations." />;
  const byLine = (line: number) => stmts.data?.items.find((s) => line >= s.line_start && line <= s.line_end);
  const changes = (diff.data?.changes ?? []).filter((c) => !cur || !c.migration_file || c.migration_file === cur.filename);

  return (
    <div>
      <PageHeader title="Migration explorer" subtitle="Migrations are parsed statically; nothing here has been executed."
        actions={<Button variant="primary" onClick={runParse} busy={busy}>{parsed ? "Re-parse" : "Parse migrations"}</Button>} />
      {err && <div className="mb-3"><ErrorBox error={err} /></div>}
      {!parsed && <div className="mb-3"><Notice kind="info">Migrations have not been parsed yet. Parse them to see statements, locations, affected objects and schema changes.</Notice></div>}
      <div className="grid gap-4 lg:grid-cols-[280px_1fr]">
        <Panel title="Migration order" pad={false}>
          <ol>
            {items.map((m) => (
              <li key={m.id}>
                <button onClick={() => { setSel(m.id); setHl([]); }} className={`block w-full border-b border-line px-3 py-2 text-left hover:bg-panel2 ${cur?.id === m.id ? "bg-panel2" : ""}`}>
                  <div className="flex items-center gap-2"><span className="text-faint">{m.ordinal}.</span><span className="mono truncate text-[12px]">{m.filename}</span></div>
                  <div className="mt-1 flex flex-wrap gap-1 text-[11px]">
                    {m.kind && <Pill>{m.kind}</Pill>}{m.statement_count != null && <Pill>{m.statement_count} stmt</Pill>}
                    {m.errors.length > 0 && <Pill t="bad">{m.errors.length} error(s)</Pill>}{m.unsupported.length > 0 && <Pill t="warn">{m.unsupported.length} unsupported</Pill>}
                  </div>
                  {m.identifier && <div className="mono mt-1 truncate text-[11px] text-faint">id {m.identifier}{m.parent_identifier ? ` ← ${m.parent_identifier}` : ""}</div>}
                  {m.affected_tables.length > 0 && <div className="mt-1 text-[11px] text-muted">tables: {m.affected_tables.join(", ")}</div>}
                </button>
              </li>
            ))}
          </ol>
        </Panel>
        <div className="min-w-0 space-y-4">
          <Panel title={cur ? `${cur.filename}` : "Source"} actions={cur && <span className="text-muted">click a line to select its statement</span>}>
            {detail.loading ? <Spinner /> : detail.error ? <ErrorBox error={detail.error} /> : detail.data ? (
              <Code code={detail.data.content} language={detail.data.filename.endsWith(".py") ? "python" : "sql"} highlight={hl} maxHeight={320}
                onLineClick={(n) => { const s = byLine(n); if (s) setHl([[s.line_start, s.line_end]]); }} />
            ) : null}
          </Panel>
          <Tabs value={tab} onChange={setTab} tabs={[{ id: "statements", label: `Statements${stmts.data ? ` (${stmts.data.total})` : ""}` }, { id: "changes", label: `Schema changes${parsed ? ` (${changes.length})` : ""}` }, { id: "issues", label: "Sequence & parser issues" }]} />
          {!parsed ? <Empty title="Nothing parsed yet" /> : tab === "statements" ? (
            stmts.loading ? <Spinner /> : stmts.error ? <ErrorBox error={stmts.error} /> : (
              <Panel pad={false}>
                <Table head={["#", "Lines", "Kind", "Support", "Tables", "Columns", "Operations"]} dense>
                  {stmts.data!.items.map((s) => (
                    <tr key={s.index} className="cursor-pointer hover:bg-panel2/60" onClick={() => setHl([[s.line_start, s.line_end]])}>
                      <Td mono>{s.index}</Td><Td mono>{s.line_start}{s.line_end !== s.line_start ? `–${s.line_end}` : ""}</Td><Td mono>{s.kind}</Td>
                      <Td><StatusPill s={s.support === "SUPPORTED" ? "OK" : s.support} /> {s.support !== "SUPPORTED" && <span className="text-muted">{s.support}</span>}{s.error && <div className="text-sev-critical">{s.error}</div>}</Td>
                      <Td mono>{(s.tables ?? []).join(", ") || "–"}</Td><Td mono>{(s.columns ?? []).join(", ") || "–"}</Td><Td mono className="text-muted">{(s.operations ?? []).join(", ")}</Td>
                    </tr>
                  ))}
                </Table>
                {stmts.data!.total > stmts.data!.items.length && <div className="p-2 text-muted">Showing the first {stmts.data!.items.length} of {stmts.data!.total} statements.</div>}
              </Panel>
            )
          ) : tab === "changes" ? (
            diff.loading ? <Spinner /> : diff.error ? <ErrorBox error={diff.error} /> : changes.length === 0 ? <Empty title="No schema changes were derived for this migration" /> : (
              <Panel pad={false}>
                <Table head={["Change", "Object", "Confidence", "Source", "Location"]} dense>
                  {changes.map((c) => (
                    <tr key={c.change_id}><Td mono>{c.change_type}</Td><Td mono>{c.object_id}</Td>
                      <Td>{c.confidence === "POSSIBLE" ? <Pill t="warn" title="inferred from comparing schema snapshots; the migration SQL does not state it">POSSIBLE</Pill> : <Pill t="ok">EXACT</Pill>}</Td>
                      <Td className="text-muted">{c.source === "STATEMENT" ? "statement" : "snapshot diff"}</Td><Td mono>{c.migration_file}{c.line_start ? `:${c.line_start}` : ""}</Td></tr>
                  ))}
                </Table>
              </Panel>
            )
          ) : (
            <div className="space-y-3">
              {diff.data?.sequence && (diff.data.sequence.issues.length === 0 ? <Notice kind="ok">Migration sequence is consistent: {diff.data.sequence.provided_order.join(" → ")}</Notice> : (
                <Panel title="Migration sequence problems (the order is never changed automatically)" pad={false}>
                  <Table head={["Code", "Severity", "Message"]} dense>{diff.data.sequence.issues.map((i, k) => <tr key={k}><Td mono>{i.code}</Td><Td><StatusPill s={i.severity === "ERROR" ? "FAILED" : "SKIPPED"} /></Td><Td>{i.message}</Td></tr>)}</Table>
                  {diff.data.sequence.suggested_order && <div className="border-t border-line p-2 text-muted">Suggested order (advisory only): {diff.data.sequence.suggested_order.join(" → ")}</div>}
                </Panel>
              ))}
              {cur && cur.errors.length > 0 && <Panel title="Parser errors"><ul className="list-disc pl-4 text-sev-critical">{cur.errors.map((e, i) => <li key={i}>{e}</li>)}</ul></Panel>}
              {cur && cur.unsupported.length > 0 && <Panel title="Unsupported or unresolved operations (reported, never ignored)"><ul className="list-disc pl-4">{cur.unsupported.map((u, i) => <li key={i}>{u.line ? `line ${u.line}: ` : ""}{u.reason}</li>)}</ul></Panel>}
              {(diff.data?.simulation_issues.length ?? 0) > 0 && (
                <Panel title="Schema simulation issues" pad={false}><Table head={["Level", "Code", "Message", "Location"]} dense>{diff.data!.simulation_issues.map((i, k) => <tr key={k}><Td><StatusPill s={i.level === "ERROR" ? "FAILED" : "SKIPPED"} /></Td><Td mono>{i.code}</Td><Td>{i.message}</Td><Td mono>{i.migration_file}{i.line_start ? `:${i.line_start}` : ""}</Td></tr>)}</Table></Panel>
              )}
              {diff.data?.notes?.map((n, i) => <Notice key={i} kind="warn">{n}</Notice>)}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
