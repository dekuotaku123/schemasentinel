import { RefreshCw } from "lucide-react";
import { type HealthDeps, type LlmStatus, get } from "../lib/api";
import { useAsync, useLocalStorage } from "../lib/hooks";
import { fmtBytes } from "../lib/format";
import { Button, ErrorBox, KV, Notice, PageHeader, Panel, Spinner, StatusPill } from "../components/ui";

export default function Settings() {
  const q = useAsync(async () => ({ h: await get<HealthDeps>("/health/dependencies"), l: await get<LlmStatus>("/llm/status") }), []);
  const [mode, setMode] = useLocalStorage<"deterministic" | "live">("ss.defaultMode", "deterministic");
  if (q.loading) return <Spinner />;
  if (q.error) return <ErrorBox error={q.error} retry={q.reload} />;
  const { h, l } = q.data!;
  const lim = h.limits as Record<string, unknown>;
  return (
    <div>
      <PageHeader title="Settings & environment" subtitle="Live status of every dependency, as reported by the backend. Secrets are never displayed."
        actions={<Button onClick={q.reload}><RefreshCw className="size-3.5" />Refresh</Button>} />
      <div className="grid gap-4 lg:grid-cols-2">
        <Panel title="Services">
          <dl>
            <KV k="PostgreSQL (application database)"><StatusPill s={h.database.status} /> {h.database.migration_revision && <span className="mono ml-2 text-muted">revision {h.database.migration_revision}</span>}{h.database.detail && <div className="text-muted">{h.database.detail}</div>}</KV>
            <KV k="Sandbox: local PostgreSQL"><StatusPill s={h.sandbox_local_postgres.status} /><div className="text-muted">{h.sandbox_local_postgres.detail}</div></KV>
            <KV k="Sandbox: Docker"><StatusPill s={h.sandbox_docker.status} /><div className="text-muted">{h.sandbox_docker.detail}</div></KV>
            <KV k="git"><StatusPill s={h.git.status} /></KV>
            <KV k="Ollama"><StatusPill s={l.status} /><div className="text-muted">{l.detail}</div></KV>
            <KV k="Configured model"><span className="mono">{l.model}</span> <span className="text-muted">at {l.base_url}</span></KV>
          </dl>
          {l.status === "model_missing" && <div className="mt-2"><Notice kind="warn">Install the model yourself: <code className="mono">{l.pull_command}</code></Notice></div>}
        </Panel>
        <Panel title="Analysis mode">
          <dl>
            <KV k="Server default"><span className="mono">{h.configured_mode}</span> <span className="text-muted">(AGENT_MODE)</span></KV>
            <KV k="Default for new analyses (this browser)">
              <select aria-label="Default mode" value={mode} onChange={(e) => setMode(e.target.value as "deterministic" | "live")} className="rounded border border-line2 bg-panel px-2 py-1">
                <option value="deterministic">deterministic (no model)</option><option value="live">live (local model)</option>
              </select>
            </KV>
          </dl>
          <div className="mt-2 space-y-2">
            <Notice kind="info"><b>Deterministic</b> mode needs no model: parsing, schema diff, dependency analysis, risk rules and sandbox tests all run without an LLM.</Notice>
            <Notice kind={l.status === "ready" ? "ok" : "warn"}><b>Live</b> mode lets the local model plan and explain. It never changes deterministic findings, and the mode is never switched silently
              {l.status !== "ready" ? " — while the model is unavailable, a live run stops with an explicit error." : "."}</Notice>
          </div>
        </Panel>
        <Panel title="Limits">
          <dl>
            <KV k="Max file size">{fmtBytes(lim.max_upload_bytes as number)}</KV><KV k="Max files / request">{String(lim.max_files_per_request)}</KV>
            <KV k="Investigation rounds (max)">{String(lim.max_investigation_rounds)}</KV><KV k="Diagnostic operations (max)">{String(lim.max_diagnostic_operations)}</KV>
            <KV k="Sandbox">{lim.sandbox_enabled ? `enabled (${lim.sandbox_backend})` : "disabled"}</KV><KV k="Job soft timeout">{String(lim.job_timeout_seconds)} s</KV>
            <KV k="Supported migrations">{(lim.supported_migration_files as string[]).join(", ")}</KV><KV k="Application code">{(lim.repository_languages as string[]).join(", ")} (static analysis only)</KV>
          </dl>
        </Panel>
        <Panel title="Repository roots">
          <p className="mb-2 text-muted">Only directories below these roots can be analysed (<code className="mono">SS_REPO_ROOTS</code>).</p>
          <ul className="mono space-y-1 text-[12px]">{h.repository_roots.map((r) => <li key={r}>{r}</li>)}</ul>
        </Panel>
      </div>
    </div>
  );
}
