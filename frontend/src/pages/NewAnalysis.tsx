import { type ChangeEvent, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { ArrowDown, ArrowUp, Upload, X } from "lucide-react";
import { type AnalysisOut, type HealthDeps, type JobOut, type LlmStatus, ApiFailure, get, post, upload } from "../lib/api";
import { useAsync, useLocalStorage } from "../lib/hooks";
import { fmtBytes } from "../lib/format";
import { Button, ErrorBox, Notice, PageHeader, Panel, Spinner, Tabs } from "../components/ui";

type Method = "upload" | "repository" | "git";
interface Roots { roots: { root: string; exists: boolean; subdirectories: string[] }[] }
interface Candidates { repository: string; files: string[]; truncated: boolean }

const field = "w-full rounded border border-line2 bg-[#0b0e13] px-2 py-1.5 text-ink placeholder:text-faint focus:border-accent focus:outline-none";

function Order({ names, setNames }: { names: string[]; setNames: (n: string[]) => void }) {
  const mv = (i: number, d: number) => { const a = [...names]; const j = i + d; if (j < 0 || j >= a.length) return; [a[i], a[j]] = [a[j], a[i]]; setNames(a); };
  return (
    <ol className="mt-2 space-y-1">
      {names.map((n, i) => (
        <li key={n + i} className="flex items-center gap-2 rounded border border-line bg-panel2 px-2 py-1">
          <span className="w-6 text-right text-faint">{i + 1}.</span><span className="mono flex-1 truncate text-[12px]">{n}</span>
          <button aria-label={`Move ${n} up`} className="text-muted hover:text-ink" onClick={() => mv(i, -1)}><ArrowUp className="size-3.5" /></button>
          <button aria-label={`Move ${n} down`} className="text-muted hover:text-ink" onClick={() => mv(i, 1)}><ArrowDown className="size-3.5" /></button>
          <button aria-label={`Remove ${n}`} className="text-muted hover:text-sev-critical" onClick={() => setNames(names.filter((_, k) => k !== i))}><X className="size-3.5" /></button>
        </li>
      ))}
    </ol>
  );
}

export default function NewAnalysis() {
  const nav = useNavigate();
  const env = useAsync(async () => ({ h: await get<HealthDeps>("/health/dependencies"), roots: await get<Roots>("/repositories/roots"), llm: await get<LlmStatus>("/llm/status") }), []);
  const [defMode] = useLocalStorage<"deterministic" | "live">("ss.defaultMode", "deterministic");
  const [name, setName] = useState("");
  const [repoPath, setRepoPath] = useState("");
  const [baselineText, setBaselineText] = useState("");
  const [baselineName, setBaselineName] = useState("");
  const [synthText, setSynthText] = useState("");
  const [method, setMethod] = useState<Method>("upload");
  const [files, setFiles] = useState<File[]>([]);
  const [repoFiles, setRepoFiles] = useState<string[]>([]);
  const [cands, setCands] = useState<Candidates>();
  const [candErr, setCandErr] = useState<string>();
  const [base, setBase] = useState("HEAD~1");
  const [head, setHead] = useState("HEAD");
  const [pg, setPg] = useState("");
  const [mode, setMode] = useState<"deterministic" | "live">(defMode);
  const [flow, setFlow] = useState<"agent" | "static" | "create">("agent");
  const [steps, setSteps] = useState<{ label: string; state: "run" | "ok" | "err" }[]>([]);
  const [error, setError] = useState<string>();
  const [created, setCreated] = useState<string>();
  const [busy, setBusy] = useState(false);

  if (env.loading) return <Spinner />;
  if (env.error) return <ErrorBox error={env.error} retry={env.reload} />;
  const { h, roots, llm } = env.data!;
  const lim = h.limits as Record<string, number>;

  const loadCands = async () => {
    setCandErr(undefined);
    try { setCands(await get<Candidates>(`/repositories/migration-candidates?path=${encodeURIComponent(repoPath)}`)); } catch (e) { setCands(undefined); setCandErr((e as Error).message); }
  };
  const onFiles = (e: ChangeEvent<HTMLInputElement>) => {
    const added = Array.from(e.target.files ?? []);
    setFiles((f) => [...f, ...added.filter((x) => !f.some((y) => y.name === x.name))]);
    e.target.value = "";
  };
  const onBaseline = async (e: ChangeEvent<HTMLInputElement>) => {
    const f = e.target.files?.[0]; if (!f) return;
    if (f.size > lim.max_upload_bytes * 2) { setError(`Baseline file is larger than ${fmtBytes(lim.max_upload_bytes * 2)}.`); return; }
    setBaselineText(await f.text()); setBaselineName(f.name); e.target.value = "";
  };
  const ordered = files; // upload order is the migration order; it is never re-sorted
  const migrationsReady = method === "upload" ? ordered.length > 0 : method === "repository" ? repoFiles.length > 0 : !!base && !!head && !!repoPath;
  const canSubmit = !!name.trim() && !!baselineText.trim() && migrationsReady && (method === "upload" || !!repoPath) && !busy;

  const step = (label: string) => { setSteps((s) => [...s, { label, state: "run" }]); };
  const done = (ok: boolean) => setSteps((s) => s.map((x, i) => (i === s.length - 1 ? { ...x, state: ok ? "ok" : "err" } : x)));
  const waitJob = async (j: JobOut): Promise<JobOut> => {
    let cur = j;
    while (["QUEUED", "RUNNING"].includes(cur.status)) { await new Promise((r) => setTimeout(r, 900)); cur = await get<JobOut>(`/jobs/${j.id}`); }
    if (cur.status !== "SUCCEEDED") throw new Error(cur.error ?? `job ${cur.status}`);
    return cur;
  };

  const submit = async () => {
    setBusy(true); setError(undefined); setSteps([]); setCreated(undefined);
    let id = "";
    try {
      step("Creating analysis");
      const a = await post<AnalysisOut>("/analyses", {
        name: name.trim(), repository_path: repoPath || null, baseline_sql: baselineText, synthetic_sql: synthText.trim() ? synthText : null,
        pg_major: pg ? Number(pg) : null, mode,
      });
      id = a.id; setCreated(id); done(true);
      step("Adding migration files (order preserved)");
      if (method === "upload") {
        const fd = new FormData();
        for (const f of ordered) fd.append("files", f, f.name);
        await upload(`/analyses/${id}/migrations`, fd);
      } else if (method === "repository") await post(`/analyses/${id}/migrations`, { repository_files: repoFiles });
      else await post(`/analyses/${id}/migrations`, { git_diff: { base_ref: base, head_ref: head } });
      done(true);
      if (flow === "agent") {
        step(`Starting ${mode} investigation`);
        await post<JobOut>(`/analyses/${id}/investigate`, { mode });
        done(true); nav(`/analyses/${id}/investigation`); return;
      }
      if (flow === "static") {
        step("Parsing migrations"); await post(`/analyses/${id}/parse`); done(true);
        if (repoPath) { step("Mapping application dependencies"); await waitJob(await post<JobOut>(`/analyses/${id}/dependencies`)); done(true); }
        step("Running risk assessment"); await post(`/analyses/${id}/risk-assessment`); done(true);
        nav(`/analyses/${id}/risk`); return;
      }
      nav(`/analyses/${id}/migrations`);
    } catch (e) {
      done(false);
      setError(e instanceof ApiFailure ? `${e.message} (${e.code})` : (e as Error).message);
    } finally { setBusy(false); }
  };

  const repoOptions = roots.roots.flatMap((r) => [r.root, ...r.subdirectories.map((s) => `${r.root.replace(/\/$/, "")}/${s}`)]);
  return (
    <div>
      <PageHeader title="New analysis" subtitle="Provide the current schema, the migration(s) in the order they will be applied, and optionally the application repository." />
      <div className="grid gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <Panel title="1 · Analysis">
            <label className="mb-1 block text-muted" htmlFor="nm">Name</label>
            <input id="nm" className={field} value={name} maxLength={200} onChange={(e) => setName(e.target.value)} placeholder="e.g. 2026-12 drop users.email" />
          </Panel>
          <Panel title="2 · Baseline schema (required)">
            <p className="mb-2 text-muted">Schema-only SQL of the current database, e.g. <code className="mono">pg_dump --schema-only</code>. It is parsed statically and used to build the sandbox database.</p>
            <label className="inline-flex cursor-pointer items-center gap-1.5 rounded border border-line2 bg-panel2 px-2.5 py-1 text-[12px] hover:bg-line"><Upload className="size-3.5" />Choose .sql file
              <input type="file" accept=".sql,text/plain" className="hidden" onChange={onBaseline} aria-label="Baseline schema file" /></label>
            {baselineName && <span className="ml-2 text-muted">{baselineName}</span>}
            <textarea aria-label="Baseline schema SQL" className={`${field} mono mt-2 h-32 text-[12px]`} value={baselineText} onChange={(e) => setBaselineText(e.target.value)} placeholder="…or paste the schema SQL here" spellCheck={false} />
          </Panel>
          <Panel title="3 · Application repository (optional)">
            <p className="mb-2 text-muted">Needed for dependency analysis. Only directories below the configured roots can be selected.</p>
            <div className="flex gap-2">
              <select aria-label="Choose a directory" className={field} value="" onChange={(e) => e.target.value && setRepoPath(e.target.value)}>
                <option value="">Choose a directory below a root…</option>{repoOptions.map((o) => <option key={o} value={o}>{o}</option>)}
              </select>
            </div>
            <input aria-label="Repository path" className={`${field} mono mt-2`} value={repoPath} onChange={(e) => setRepoPath(e.target.value)} placeholder="or type an absolute path below a root" />
          </Panel>
          <Panel title="4 · Migrations (order matters)">
            <Tabs<Method> value={method} onChange={setMethod} tabs={[{ id: "upload", label: "Upload files" }, { id: "repository", label: "Select from repository" }, { id: "git", label: "Git diff" }]} />
            {method === "upload" && (
              <div>
                <label className="inline-flex cursor-pointer items-center gap-1.5 rounded border border-line2 bg-panel2 px-2.5 py-1 text-[12px] hover:bg-line"><Upload className="size-3.5" />Add .sql / Alembic .py files
                  <input type="file" multiple accept=".sql,.py" className="hidden" onChange={onFiles} aria-label="Migration files" /></label>
                <Order names={files.map((f) => f.name)} setNames={(n) => setFiles(n.map((x) => files.find((f) => f.name === x)!))} />
                {files.length === 0 && <p className="mt-2 text-muted">No files added. Files are applied in the order listed; SchemaSentinel never reorders them.</p>}
              </div>
            )}
            {method === "repository" && (
              <div>
                <Button onClick={loadCands} disabled={!repoPath}>List migration files in repository</Button>
                {!repoPath && <span className="ml-2 text-muted">Select a repository first.</span>}
                {candErr && <div className="mt-2"><ErrorBox error={candErr} /></div>}
                {cands && (cands.files.length === 0 ? <p className="mt-2 text-muted">No candidate migration files found.</p> : (
                  <div className="mt-2 max-h-56 overflow-auto rounded border border-line">
                    {cands.files.map((f) => (
                      <label key={f} className="flex cursor-pointer items-center gap-2 px-2 py-1 hover:bg-panel2">
                        <input type="checkbox" checked={repoFiles.includes(f)} onChange={(e) => setRepoFiles(e.target.checked ? [...repoFiles, f] : repoFiles.filter((x) => x !== f))} /><span className="mono text-[12px]">{f}</span>
                      </label>
                    ))}
                  </div>
                ))}
                <Order names={repoFiles} setNames={setRepoFiles} />
              </div>
            )}
            {method === "git" && (
              <div className="grid grid-cols-2 gap-3">
                <div><label className="mb-1 block text-muted" htmlFor="b">Base ref</label><input id="b" className={`${field} mono`} value={base} onChange={(e) => setBase(e.target.value)} /></div>
                <div><label className="mb-1 block text-muted" htmlFor="hd">Head ref</label><input id="hd" className={`${field} mono`} value={head} onChange={(e) => setHead(e.target.value)} /></div>
                <p className="col-span-2 text-muted">Added or modified <code className="mono">.sql</code> files and Alembic <code className="mono">.py</code> files below migrations/versions-style directories between the two refs are analysed. Requires the repository above.</p>
              </div>
            )}
          </Panel>
          <Panel title="5 · Synthetic test data (optional)">
            <p className="mb-2 text-muted">INSERT statements loaded into the sandbox so data-dependent risks (NULLs, duplicates, orphans) can be measured. Always labelled SYNTHETIC; never use production data.</p>
            <textarea aria-label="Synthetic data SQL" className={`${field} mono h-24 text-[12px]`} value={synthText} onChange={(e) => setSynthText(e.target.value)} placeholder="INSERT INTO users (...) VALUES (...);" spellCheck={false} />
          </Panel>
        </div>
        <div className="space-y-4">
          <Panel title="Run">
            <label className="mb-1 block text-muted" htmlFor="flow">Workflow</label>
            <select id="flow" className={field} value={flow} onChange={(e) => setFlow(e.target.value as typeof flow)}>
              <option value="agent">Full investigation (agent: parse → dependencies → risk → sandbox → report)</option>
              <option value="static">Static analysis only (no sandbox execution)</option>
              <option value="create">Create only</option>
            </select>
            {flow === "agent" && (<>
              <label className="mb-1 mt-3 block text-muted" htmlFor="mode">Mode</label>
              <select id="mode" className={field} value={mode} onChange={(e) => setMode(e.target.value as typeof mode)}>
                <option value="deterministic">Deterministic (no model)</option><option value="live">Live (local model: {llm.model})</option>
              </select>
              {mode === "live" && llm.status !== "ready" && <div className="mt-2"><Notice kind="warn">The local model is not ready ({llm.status}). A live run will stop with an explicit error; it will not fall back to deterministic mode.</Notice></div>}
            </>)}
            <label className="mb-1 mt-3 block text-muted" htmlFor="pg">PostgreSQL major version (optional)</label>
            <select id="pg" className={field} value={pg} onChange={(e) => setPg(e.target.value)}>
              <option value="">unknown (documented defaults, marked)</option>{[17, 16, 15, 14, 13, 12].map((v) => <option key={v}>{v}</option>)}
            </select>
            <div className="mt-4"><Button variant="primary" onClick={submit} disabled={!canSubmit} busy={busy}>{flow === "create" ? "Create analysis" : "Create and run"}</Button></div>
            {!canSubmit && !busy && <p className="mt-2 text-[12px] text-faint">Needs a name, a baseline schema and at least one migration{method !== "upload" ? " and a repository" : ""}.</p>}
            {steps.length > 0 && <ul className="mt-3 space-y-1">{steps.map((s, i) => <li key={i} className={s.state === "err" ? "text-sev-critical" : s.state === "ok" ? "text-ok" : "text-muted"}>{s.state === "run" ? "…" : s.state === "ok" ? "✓" : "✗"} {s.label}</li>)}</ul>}
            {error && <div className="mt-3"><ErrorBox error={error} /></div>}
            {created && error && <p className="mt-2 text-muted">The analysis was created: <Link to={`/analyses/${created}/migrations`}>open it</Link> to continue manually.</p>}
          </Panel>
          <Panel title="Supported input & restrictions">
            <ul className="list-disc space-y-1 pl-4 text-muted">
              <li>Migrations: <code className="mono">.sql</code> files and Alembic <code className="mono">.py</code> files. Alembic files are parsed with Python’s <code className="mono">ast</code>; they are never imported or executed.</li>
              <li>Up to {fmtBytes(lim.max_upload_bytes)} per file and {lim.max_files_per_request} files per request; text, UTF-8 only (binary files are rejected).</li>
              <li>Application code: Python repositories, analysed statically (no code is imported). Other languages are not analysed.</li>
              <li>Repositories must be local directories below the configured roots. Virtual environments, <code className="mono">node_modules</code>, <code className="mono">.git</code>, build output, binary and very large files are skipped; <code className="mono">.gitignore</code> is respected.</li>
              <li>The sandbox is a disposable PostgreSQL. Production databases are never contacted.</li>
              <li>Git diff: local repositories only; refs are validated and repository git configuration is ignored.</li>
            </ul>
          </Panel>
        </div>
      </div>
    </div>
  );
}
