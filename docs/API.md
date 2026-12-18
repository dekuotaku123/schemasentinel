# API

Base path `/api/v1`. The OpenAPI document is served at `/openapi.json` and the interactive docs at `/docs` while the API runs. All bodies are JSON (migration upload also accepts `multipart/form-data`). Unknown fields are rejected.

## Endpoints

| Method | Path | Summary |
|---|---|---|
| POST | `/api/v1/analyses` | Create Analysis |
| GET | `/api/v1/analyses` | List Analyses |
| GET | `/api/v1/analyses/{analysis_id}` | Get Analysis |
| DELETE | `/api/v1/analyses/{analysis_id}` | Delete Analysis |
| PUT | `/api/v1/analyses/{analysis_id}/baseline` | Set the baseline schema (schema-only SQL). Existing derived results are invalidated. |
| POST | `/api/v1/analyses/{analysis_id}/compatibility-tests` | Run the migrations in a disposable PostgreSQL sandbox and test application SQL against the migrated schema (background job). |
| GET | `/api/v1/analyses/{analysis_id}/compatibility-tests` | List Compat |
| GET | `/api/v1/analyses/{analysis_id}/compatibility-tests/{test_id}` | Get Compat |
| POST | `/api/v1/analyses/{analysis_id}/dependencies` | Static (AST only) scan of the repository. Runs as a background job; nothing in the repository is imported or executed. |
| GET | `/api/v1/analyses/{analysis_id}/dependencies` | List Dependencies |
| GET | `/api/v1/analyses/{analysis_id}/dependency-graph` | Layered graph: Database -> Table -> Column -> Application model -> Repository function -> Service function. Edges carry |
| GET | `/api/v1/analyses/{analysis_id}/events` | Agent events in order (nodes, tool executions, plans, mode notes). Poll with `after_seq` to follow a running investigation. |
| GET | `/api/v1/analyses/{analysis_id}/findings` | List Findings |
| GET | `/api/v1/analyses/{analysis_id}/findings/{finding_id}` | Get Finding |
| POST | `/api/v1/analyses/{analysis_id}/investigate` | Run the agent (LangGraph) end to end. `mode` is `deterministic` or `live`; the mode is never switched silently. |
| GET | `/api/v1/analyses/{analysis_id}/jobs` | List Jobs |
| POST | `/api/v1/analyses/{analysis_id}/migrations` | Add migration files, in order: multipart upload (`files`), inline JSON (`files`), repository files (`repository_files`) or a git diff (`git_diff`). |
| GET | `/api/v1/analyses/{analysis_id}/migrations` | List Migrations |
| GET | `/api/v1/analyses/{analysis_id}/migrations/{migration_id}` | Get Migration |
| POST | `/api/v1/analyses/{analysis_id}/parse` | Parse migrations statically (never executed), check their sequence and simulate the schema change. |
| GET | `/api/v1/analyses/{analysis_id}/report` | The latest completed report. `report_source` says how it was produced (static | compatibility | agent); its `mode` block says whether a model was used. |
| POST | `/api/v1/analyses/{analysis_id}/risk-assessment` | Static deterministic risk analysis (no sandbox execution). Persists findings, evidence and recommendations. |
| GET | `/api/v1/analyses/{analysis_id}/schema` | Baseline and simulated (proposed) schema models; sandbox_before/after exist after a compatibility test. |
| GET | `/api/v1/analyses/{analysis_id}/schema/diff` | Schema changes derived from the migration statements (exact) plus possible renames from the snapshot comparison (marked POSSIBLE). |
| GET | `/api/v1/analyses/{analysis_id}/statements` | Statements |
| PUT | `/api/v1/analyses/{analysis_id}/synthetic-data` | Optional synthetic fixture data for the sandbox. It is always labelled SYNTHETIC; it is never treated as production data. |
| GET | `/api/v1/health` | Health |
| GET | `/api/v1/health/dependencies` | Actual availability of every dependency.  Missing optional dependencies degrade features; they are reported, not hidden. |
| GET | `/api/v1/jobs/{job_id}` | Get Job |
| GET | `/api/v1/llm/status` | Actual local-model configuration and availability.  No secrets are involved or returned. |
| GET | `/api/v1/repositories/migration-candidates` | Lists candidate migration files (.sql, or .py below migrations/versions-like directories) of a repository. |
| GET | `/api/v1/repositories/roots` | Configured repository roots and the directories directly below them (for choosing a local repository). |

(Summaries are taken from the code; endpoints with a generic summary are plain reads.)

## Typical sequence

```
POST /analyses                          {name, baseline_sql, repository_path?, synthetic_sql?, baseline_revision?, mode?}
POST /analyses/{id}/migrations          {files:[{filename, content}]} | {repository_files:[...]} | {git_diff:{base_ref, head_ref}} | multipart
POST /analyses/{id}/parse               -> statements, schema/diff
POST /analyses/{id}/dependencies        -> 202 job
POST /analyses/{id}/risk-assessment     -> static findings (no sandbox)
POST /analyses/{id}/compatibility-tests -> 202 job (sandbox)
POST /analyses/{id}/investigate         -> 202 job (agent; {"mode": "deterministic" | "live"})
GET  /analyses/{id}/report[?format=markdown]
```

## Jobs

Long operations return `202` and a job object `{id, kind, status, created_at, started_at, finished_at, overdue, result, error}`. Poll `GET /jobs/{id}` until `status` is
`SUCCEEDED`, `FAILED` or `TIMED_OUT`. One job per analysis runs at a time; a full queue answers `429`. `GET /analyses/{id}/events?after_seq=N` streams the agent's node, tool, plan and mode events for a running investigation.

## Reports

`report_source` is `static` (nothing was executed), `compatibility` (static plus sandbox) or `agent` (full investigation). The `mode` block says whether a model was used, and the findings carry their `verification_status`. A report
exists only after one of those stages ran; `404 no_report` otherwise.

## Errors

```json
{"error": {"code": "dependencies_not_analyzed", "message": "call POST /dependencies first", "details": null}}
```

Validation errors are `422` with `{location, message}` entries and never echo submitted values. Unexpected errors are `500 internal_error` with a `request_id` (also in the `X-Request-ID` header); the stack trace stays in the server log.
Other codes include `no_baseline`, `no_migrations`, `no_repository`, `not_parsed`, `sandbox_disabled`, `sandbox_not_run`, `payload_too_large`, `not_found`.

## Safety properties of the API

* Repository paths must resolve **inside a configured root** (`SS_REPO_ROOTS`, default the demo repository); `..`, symlink escapes and absolute paths elsewhere are rejected.
* Uploaded filenames are checked; uploads and request bodies are size-limited (`max_upload_bytes`, request limit 25 MB).
* Git operations use no shell, validated refs, no hooks/fsmonitor/external diff, no user git config, and a timeout.
* There are no default credentials; `DATABASE_URL` is required. `/llm/status` and `/health/dependencies` never return secrets.
* The API binds to `127.0.0.1` by default and has **no authentication**: do not expose it beyond the local machine without adding it.
