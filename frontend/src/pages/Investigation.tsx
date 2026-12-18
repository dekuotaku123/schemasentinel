import { useEffect, useMemo, useRef, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { CheckCircle2, Circle, Loader2, XCircle } from "lucide-react";
import { type EventRow, type LlmStatus, type Report, get } from "../lib/api";
import { useAsync } from "../lib/hooks";
import { useJob } from "../lib/jobs";
import { fmtDuration, fmtTime } from "../lib/format";
import type { AnalysisCtx } from "../components/AnalysisLayout";
import { Button, Empty, ErrorBox, KV, Notice, PageHeader, Panel, Pill, SeverityBadge, Spinner, Stat, StatusPill, Table, Td } from "../components/ui";

const STAGES: [string, string][] = [
  ["input_validation", "Validate input and mode"], ["migration_parsing", "Parse migrations"], ["baseline_inspection", "Inspect baseline schema"],
  ["dependency_analysis", "Analyse application dependencies"], ["initial_findings", "Initial risk findings"], ["investigation_planner", "Plan diagnostics"],
  ["select_tools", "Select allowlisted tools"], ["execute_analysis", "Run diagnostics"], ["risk_assessment", "Re-assess risk"],
  ["compatibility_verification", "Verify application compatibility"], ["evidence_validation", "Validate evidence"], ["report_generation", "Build report"], ["completed", "Completed"],
];

export default function Investigation() {
  const { analysis: a, reload } = useOutletContext<AnalysisCtx>();
  const [mode, setMode] = useState<"deterministic" | "live">("deterministic");
  const [events, setEvents] = useState<EventRow[]>([]);
  const after = useRef(0);
  const llm = useAsync(() => get<LlmStatus>("/llm/status"), []);
  const job = useJob(() => { reload(); report.reload(); });
  const lastJob = job.job ?? a.jobs.find((j) => j.kind === "investigate");
  const running = !!lastJob && ["QUEUED", "RUNNING"].includes(lastJob.status);
  const report = useAsync(() => (a.stages.assessed ? get<{ report_source: string; report: Report }>(`/analyses/${a.id}/report`) : Promise.resolve(undefined)), [a.id, a.updated_at]);
  const rep = report.data?.report_source === "agent" ? report.data.report : undefined;
  const jobId = lastJob?.id;

  useEffect(() => {
    setEvents([]); after.current = 0;
  }, [jobId, a.id]);
  useEffect(() => {
    if (!jobId) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      try {
        const r = await get<{ items: EventRow[]; next_after_seq: number }>(`/analyses/${a.id}/events?job_id=${jobId}&after_seq=${after.current}&limit=500`);
        if (!alive) return;
        if (r.items.length) { after.current = r.next_after_seq; setEvents((e) => [...e, ...r.items]); }
      } catch { /* transient; next tick retries */ }
      if (alive && running) timer = setTimeout(tick, 1200);
    };
    tick();
    return () => { alive = false; clearTimeout(timer); };
  }, [jobId, running, a.id]);

  const visited = useMemo(() => new Set(events.filter((e) => e.type === "NODE").map((e) => e.node as string)), [events]);
  const tools = events.filter((e) => e.type === "TOOL");
  const plans = events.filter((e) => e.type === "PLAN");
  const modes = events.filter((e) => e.type === "MODE");
  const errors = events.filter((e) => e.type === "ERROR");
  const canRun = a.stages.baseline && a.migration_count > 0;
  const liveReady = llm.data?.status === "ready";
  const wanted = mode === "live" && !liveReady;
  const failed = lastJob?.status === "FAILED";
  const current = STAGES.find(([n]) => !visited.has(n))?.[0];

  return (
    <div>
      <PageHeader title="Agent investigation" subtitle="A bounded LangGraph workflow that calls allowlisted, typed analysis tools. It can never execute SQL itself or override deterministic findings."
        actions={<>
          <select aria-label="Mode" className="rounded border border-line2 bg-panel px-2 py-1 text-[12px]" value={mode} onChange={(e) => setMode(e.target.value as "deterministic" | "live")} disabled={running}>
            <option value="deterministic">Deterministic (no language model)</option><option value="live">Live (local Ollama model)</option>
          </select>
          <Button variant="primary" busy={running} disabled={!canRun} title={canRun ? undefined : "needs a baseline schema and at least one migration"} onClick={() => job.start(`/analyses/${a.id}/investigate`, { mode })}>Start investigation</Button>
        </>} />
      {job.error && <div className="mb-3"><ErrorBox error={job.error} /></div>}
      {mode === "live" && (llm.loading ? null : wanted ? (
        <div className="mb-3"><Notice kind="warn"><b>The local model is not ready ({llm.data?.status ?? "unknown"}).</b> {llm.data?.detail} Live mode will <b>not</b> silently fall back: the run will stop with status LLM_UNAVAILABLE. {llm.data?.model_installed === false && <>Install it yourself with <code className="mono">{llm.data?.pull_command}</code>.</>} Choose Deterministic to run without a model.</Notice></div>
      ) : <div className="mb-3"><Notice kind="info">Live mode: the model <b>{llm.data?.model}</b> plans extra checks and writes explanations. Findings still come only from deterministic analysis.</Notice></div>)}
      {failed && <div className="mb-3"><ErrorBox error={lastJob?.error ?? "The investigation failed."} /></div>}

      {!lastJob ? <Empty title="No investigation has been run" hint="Start one to run the planner, execute the migration in the sandbox, verify application compatibility and produce a full report." /> : (
        <div className="grid gap-4 xl:grid-cols-[300px_1fr]">
          <Panel title="Progress">
            <ol className="space-y-1.5">
              {STAGES.map(([n, label]) => {
                const done = visited.has(n);
                const active = running && n === current;
                return (
                  <li key={n} className={`flex items-center gap-2 ${done ? "text-ink" : "text-muted"}`}>
                    {done ? <CheckCircle2 className="size-4 text-ok" /> : active ? <Loader2 className="size-4 animate-spin text-accent" /> : failed && n === current ? <XCircle className="size-4 text-sev-critical" /> : <Circle className="size-4 text-faint" />}
                    {label}
                  </li>
                );
              })}
            </ol>
            <dl className="mt-3 border-t border-line pt-2">
              <KV k="Job"><StatusPill s={lastJob.status} /></KV><KV k="Started">{fmtTime(lastJob.started_at ?? lastJob.created_at)}</KV>
              {lastJob.overdue && <KV k="Note"><Pill t="warn">exceeded the soft time limit</Pill></KV>}
            </dl>
          </Panel>

          <div className="space-y-4">
            {(modes.length > 0 || rep) && (
              <Panel title="Mode">
                {rep ? <p className="font-medium">{rep.mode.label}</p> : <p className="text-muted">Mode will be shown when the report is built.</p>}
                {modes.length > 0 && <ul className="mt-1 list-disc space-y-0.5 pl-5 text-muted">{modes.map((m) => <li key={m.id}>{m.summary}</li>)}</ul>}
              </Panel>
            )}
            {errors.map((e) => <Notice key={e.id} kind="bad"><b>{e.status}:</b> {e.summary}</Notice>)}
            <Panel title="Tool executions" pad={false}>
              {tools.length === 0 ? <div className="p-4 text-muted">{running ? "Waiting for the first tool call…" : "No tools were executed."}</div> : (
                <Table dense head={["#", "Tool", "Requested by", "Status", "Time", "Summary"]}>
                  {tools.map((t, i) => {
                    const d = t.data as { requested_by?: string; duration_ms?: number; counted?: boolean; round?: number };
                    return (
                      <tr key={t.id}><Td mono>{i + 1}</Td><Td mono>{t.tool}</Td>
                        <Td><Pill t={d.requested_by === "llm" ? "info" : "neutral"}>{d.requested_by ?? "–"}</Pill>{d.counted === false && <span className="ml-1 text-[11px] text-faint">not counted</span>}</Td>
                        <Td><StatusPill s={t.status} /></Td><Td>{fmtDuration(d.duration_ms)}</Td><Td>{t.summary ?? "–"}</Td></tr>
                    );
                  })}
                </Table>
              )}
            </Panel>
            {plans.length > 0 && (
              <Panel title="Planner decisions (concise)">
                <ul className="space-y-2">
                  {plans.map((p) => {
                    const d = p.data as { source?: string; round?: number; tools?: string[]; reasons?: Record<string, string> | string[] };
                    const reasons = Array.isArray(d.reasons) ? d.reasons : Object.entries(d.reasons ?? {}).map(([k, v]) => `${k}: ${v}`);
                    return (
                      <li key={p.id} className="rounded border border-line p-2">
                        <div className="flex flex-wrap items-center gap-2"><Pill t={d.source === "llm" ? "info" : "neutral"}>{d.source ?? "planner"}</Pill>{d.round != null && <span className="text-muted">round {d.round}</span>}{(d.tools ?? []).map((t) => <Pill key={t}>{t}</Pill>)}</div>
                        {reasons.length > 0 && <ul className="mt-1 list-disc pl-5 text-muted">{reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>}
                      </li>
                    );
                  })}
                </ul>
              </Panel>
            )}
            {running && !rep && <Spinner label="Investigation running…" />}
            {rep && (
              <Panel title="Outcome">
                <div className="mb-3 grid grid-cols-2 gap-3 md:grid-cols-4">
                  <Stat label="Overall" value={<SeverityBadge s={rep.overall.severity} />} sub={rep.overall.score != null ? `score ${rep.overall.score}` : undefined} />
                  <Stat label="Execution" value={<StatusPill s={rep.execution_status} />} />
                  <Stat label="Rounds" value={`${rep.investigation.rounds}/${rep.investigation.max_rounds}`} sub={`stop: ${rep.investigation.stop_reason ?? "–"}`} />
                  <Stat label="Diagnostic operations" value={`${rep.investigation.diagnostic_operations_used}/${rep.investigation.max_diagnostic_operations}`} />
                </div>
                <dl>
                  <KV k="Findings">{rep.findings.length} total · {rep.verified_finding_ids.length} verified · <span className={rep.unresolved_finding_ids.length ? "text-sev-medium" : ""}>{rep.unresolved_finding_ids.length} unresolved</span></KV>
                  <KV k="Unresolved dependencies">{rep.application_dependencies ? rep.application_dependencies.unresolved : "dependencies not analysed"}</KV>
                  <KV k="Language model">{rep.mode.llm ? `${rep.mode.llm.model}: ${rep.mode.llm.calls} call(s), ${rep.mode.llm.failures} failed` : "not used"}</KV>
                </dl>
                <p className="mt-3 text-muted">The full explanation, expand-and-contract plan and evidence are on the Report page.</p>
              </Panel>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
