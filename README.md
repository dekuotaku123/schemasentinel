# SchemaSentinel

**Agentic database-migration risk analysis and compatibility verification for PostgreSQL.**

**Live demo:** [schemasentinel-0yu2.onrender.com](https://schemasentinel-0yu2.onrender.com/)

SchemaSentinel reads a proposed migration (plain SQL or Alembic), the schema it will run against and the application code that uses that schema.
It explains what the migration changes, which application code it can break, and what it could not establish. Where it is allowed to, it
runs the migration in a **disposable PostgreSQL instance** and checks the application's queries against the result.

> **Never pretend.** A migration that executes is not thereby safe. Every finding says how it is known
> (`STATICALLY_DETERMINED`, `INFERRED`, `EXECUTION_VERIFIED`, `SYNTHETIC_DATA_VERIFIED`, `UNVERIFIED`), and every report says whether a language model
> was involved. Synthetic fixtures are never presented as production data.

## What it does

| Capability | How |
|---|---|
| Parse migrations | SQLGlot (PostgreSQL dialect) for SQL; Python `ast` for Alembic. Migrations are **never executed** by the backend. |
| Validate order | Revision chains, gaps, branches, duplicates. Migrations are never silently reordered. |
| Diff schemas | Exact changes from statements; snapshot diff only for *possible* renames (always marked as such). |
| Map application dependencies | AST analysis of Python: SQLAlchemy models, raw SQL, ORM use, call graph. Nothing is imported or run. |
| Assess risk | 16 deterministic rules (SS-R001 to SS-R016) plus 4 sandbox-merge rules; evidence-backed severities. |
| Verify in a sandbox | Throw-away PostgreSQL, least-privilege role, allowlist-first statement policy, timeouts, verified cleanup. |
| Investigate | A bounded LangGraph agent calls allowlisted tools. An optional local model (Ollama) plans and explains; it can never change findings. |
| Recommend | Expand-and-contract plans with rollback notes. Never executed against your database. |

## Two modes, never mixed up

* **Deterministic**: no language model at all. Complete analysis. Default for the demo.
* **Live**: a local Ollama model (`qwen3.5:4b` by default) adds extra tool requests, a priority ordering and written explanations. If the model is
  unavailable the run stops with `LLM_UNAVAILABLE`; it does **not** silently turn into a deterministic run. If it fails mid-run the report is labelled
  `LIVE (DEGRADED)` and lists the fallbacks.

No paid APIs, no hosted inference. Nothing is downloaded for you: install the model yourself with `ollama pull qwen3.5:4b`.

## Quick start (Windows 11, PowerShell)

Requirements: Python 3.12+, Node 20+, Docker Desktop (for SchemaSentinel's own PostgreSQL), and either PostgreSQL server binaries or Docker for the sandbox.

```powershell
.\scripts\check_environment.ps1     # read-only check; tells you what is missing
.\scripts\demo.ps1                  # creates .env, starts the database, builds the UI, runs the app at http://127.0.0.1:8000
.\scripts\demo.ps1 -Mode live       # same, but live mode (needs Ollama + the model)
.\scripts\reset.ps1                 # clears SchemaSentinel's own data (asks you to type RESET)
```

Linux/macOS (the commands the scripts wrap):

```bash
cp .env.example .env                       # then set a real POSTGRES_PASSWORD and the same value inside DATABASE_URL
docker compose up -d --wait db
python -m venv backend/.venv && backend/.venv/bin/pip install -e backend
(cd frontend && npm ci && npm run build)
backend/.venv/bin/python -m app.database.init && backend/.venv/bin/python -m app.database.seed
backend/.venv/bin/python -m uvicorn app.main:app_factory --factory --port 8000    # UI + API on http://127.0.0.1:8000
```

Then follow [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md): ten reproducible scenarios against a synthetic shop application.

## Repository layout

```
backend/            FastAPI app, analysis engine, risk rules, sandbox, agent, Alembic migrations of SchemaSentinel's own tables
frontend/           React + TypeScript + Vite + Tailwind dashboard (9 pages)
demo-repository/    Synthetic sample application, schema, seed data and ten migration scenarios
tests/              Repository-level fixtures, end-to-end tests and the independent expected outcomes
scripts/            PowerShell: check_environment.ps1, demo.ps1, reset.ps1
docs/               Documentation (below)
```

## Documentation

| Document | Contents |
|---|---|
| [ARCHITECTURE](docs/ARCHITECTURE.md) | Components, data flow, trust boundaries, persistence |
| [SQL_ANALYSIS](docs/SQL_ANALYSIS.md) | Parser, Alembic handling, schema model, change derivation |
| [DEPENDENCY_ANALYSIS](docs/DEPENDENCY_ANALYSIS.md) | What the Python analyzer resolves and what it reports as unresolved |
| [RISK_ENGINE](docs/RISK_ENGINE.md) | Rules, severities, scoring formula, evidence validation |
| [SANDBOX_SECURITY](docs/SANDBOX_SECURITY.md) | Threat model, execution policy, isolation, cleanup |
| [AGENT_DESIGN](docs/AGENT_DESIGN.md) | Graph, tools, planner, bounds, LLM guardrails |
| [API](docs/API.md) | Endpoints, jobs, errors |
| [DEMO_GUIDE](docs/DEMO_GUIDE.md) | The ten scenarios with commands and what to observe |
| [INTERVIEW_GUIDE](docs/INTERVIEW_GUIDE.md) | Design questions and honest answers |
| [LIMITATIONS](docs/LIMITATIONS.md) | What is not covered and what is not verified |
| [BUILD_STATE](docs/BUILD_STATE.md) | What was built, tested and verified, with the real test counts |

## Tests

```bash
cd backend && source .venv/bin/activate
python -m pytest -o addopts=          # backend + repository-level tests (needs PostgreSQL server binaries for the sandbox tests)
cd ../frontend && npm run typecheck && npm run build && npm test
```

Statuses of what has actually been run are in [docs/BUILD_STATE.md](docs/BUILD_STATE.md) and the final section of [docs/LIMITATIONS.md](docs/LIMITATIONS.md).

## Security posture in one paragraph

Migrations and application code are treated as untrusted: they are parsed, never imported or executed by the backend. SQL only executes inside a
disposable database as a non-superuser, after an independent allowlist-first policy (SQLGlot is not trusted as a security boundary) and with query,
lock and wall-clock limits. Unknown statements go to manual review and are listed in the report with the reason. The API binds to localhost by default,
reads only configured repository roots, never returns stack traces or secrets, and has no default credentials.

## License

MIT, see [LICENSE](LICENSE).
