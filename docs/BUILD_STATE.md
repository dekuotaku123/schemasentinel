# SchemaSentinel — BUILD_STATE

_Last updated: after Phase 13 (final verification run: 307 passed, 1 skipped, after fixing debt D14 and D15; frontend typecheck, build, 4 tests clean)._

## Environment (actual, verified)
- Linux (Ubuntu 24.04), Python 3.12 venv at `backend/.venv`, Node 22 / npm 10, PostgreSQL 16 server binaries (initdb/pg_ctl) available.
- Docker CLI present but **no Docker daemon** → Docker sandbox backend cannot be executed here.
- Ollama **not installed** → live agent mode / real-Qwen tests cannot be executed here.
- Package versions installed: sqlglot 30.40, fastapi 0.168, pydantic 2.14, sqlalchemy 2.1, alembic 1.20, psycopg 3.3, langgraph 1.3.3, langchain-core 1.9, langchain-ollama 1.2.

## Phase status
| Phase | Status |
|---|---|
| 1 Environment + scaffold | done |
| 2 SQL parser / schema model | done, tests pass |
| 3 Schema inspector / diff / sequence | done, tests pass |
| 4 Dependency analyzer | done, tests pass (AST only; nothing imported/executed) |
| 5 Risk engine | done, tests pass (SS-R001..R016, scoring, evidence validator, recommendations) |
| 6 Sandbox | done: policy (independent lexer, allowlist-first), runner, merge into findings; real PG 16 tests. Docker backend IMPLEMENTED, NOT VERIFIED (no daemon) |
| 7 Agent | done: LangGraph orchestrator, 9 allowlisted tools, deterministic + LLM planner, FakeLLM tests; real Ollama/Qwen NOT VERIFIED (not installed) |
| 8 API | done: 15 tables (14 spec + `jobs`), Alembic `0001` verified (upgrade, no model/DB drift, downgrade), versioned `/api/v1`, bounded job manager, safe git, no stack traces. 27 API tests on real PG 16 |
| 9 Frontend | done: 9 pages, typechecks, builds, 4 unit tests. Every page was loaded in headless Chrome against the real API with a real analysis (no console errors); graph selection, sandbox re-run, downloads and the live-mode warning were exercised. Served by FastAPI from `frontend/dist` |
| 10 Demo repo | done: synthetic shop app (models, repositories, services, raw SQL), Alembic env + baseline revision, seed data with deliberate defects, 10 scenarios. Ground truth in `tests/end_to_end/expected/scenarios.json`, written independently. 34 repository-level tests (10 scenarios on real PG 16, 13-step API flow, demo integrity incl. real Alembic run) |
| 11 Config + scripts | `.env.example`, `docker-compose.yml` (app database only), `LICENSE` written. `scripts/*.ps1` written but **NOT VERIFIED** (no PowerShell here); the equivalent shell sequence was run from the repo root: `.env` honoured, init, seed, uvicorn serving UI + API, reset CLI |
| 12 Final verification | backend + repository suite 307 passed / 1 skipped; frontend typecheck, build, 4 tests; headless-Chrome smoke test of all pages |
| 13 Documentation | README, ARCHITECTURE, SQL_ANALYSIS, DEPENDENCY_ANALYSIS, RISK_ENGINE, SANDBOX_SECURITY, AGENT_DESIGN, API, DEMO_GUIDE (scores measured by running every scenario), INTERVIEW_GUIDE (37 Q&A), LIMITATIONS, this file |

## Architecture decisions
- Statement-derived `SchemaChange` (exact, with source line) is primary; snapshot diff (`diff.py`) cross-checks and is the only path that may produce `POSSIBLE_RENAME_COLUMN`.
- Canonical type spelling follows `format_type()` so static and catalog schemas are comparable (`test_inspector.py` proves equality on the demo baseline).
- CHECK constraints compare by name (SQLGlot and PostgreSQL deparse expressions differently).
- Alembic files are parsed with `ast` only and translated to SQL; dynamic code → `UNRESOLVED_ALEMBIC_OPERATION`.
- psycopg `execute(sql, prepare=True)` rejects multi-statement strings (verified) → used by the sandbox as defence in depth against statement smuggling.

- Agent: the deterministic planner defines the floor of checks; the model may add tools / rank findings / write explanations but cannot remove a required check, pass arguments (paths/SQL), or change findings. Model text is validated (finding ids, file:line, 'safe' claims) and replaced by deterministic text when rejected. Live mode never falls back silently: model-unavailable at start => status LLM_UNAVAILABLE and no analysis; mid-run failures are listed in the report (`LIVE (DEGRADED)`).
- Diagnostic-operation budget counts planner-selected tools only; the graph's mandatory pipeline tools are recorded but not counted. Compatibility verification and recommendation are always completed by the graph.
- Sandbox data facts are only used when synthetic fixture SQL was loaded; verification status is SYNTHETIC_DATA_VERIFIED / DATA_VERIFIED, never EXECUTION_VERIFIED for data facts.

## Defects found by the scenario tests (fixed, with regression tests)
- An `UPDATE ... WHERE col IS NULL` that only fills NULL cells was reported as an irreversible destructive operation. The parser now sets `only_fills_nulls` (conservatively: only a conjunction of `IS NULL` predicates covering every written column) and SS-R010 reports INFORMATIONAL with accurate wording.
- Synthetic sandbox row counts were being used as the table size by SS-R008/SS-R009, which removed the "production size unknown" caveat. Synthetic counts are now never used for size/duration judgements.

- `.env` values (`OLLAMA_MODEL`, `AGENT_MODE`, ...) were read only by `Settings`, so the agent and sandbox ignored them. `load_env_file()` now exports `.env` into the process environment before configuration is built (existing environment variables win); regression test added.
- `_sets_dangerous_value` in the sandbox statement policy was an empty stub that always returned False, so a migration could disable `statement_timeout` / `lock_timeout`. Implemented: only a single literal in (0, 60000 ms] is allowed; 0, DEFAULT, expressions, bad units and larger values go to manual review. 15 policy cases and two runner tests (watchdog stops a long statement; migration cannot disable timeouts) added.
- Smaller fixes found while building the UI: first-render crash after dependency changes in `useAsync`, misleading "not executed" text on executed statements, a clipped references table, duplicate `not_executed` type.

## Known issues
- Job timeout is soft (`overdue` flag); hard limits come from the sandbox watchdog, LLM timeout and git timeout.
- A DB-owner role can create trusted extensions, so the statement policy (not role privileges) is the control for CREATE EXTENSION.
- `ruff` still reports ~21 style findings (unused unpacked variables, `dict()` calls, `__enter__` return types); none affect behaviour (B023 sites call the closure immediately).
- Dependency analyzer is name/type heuristic for instance attributes and call graph; such results are marked INFERRED, never DIRECT.
- Risk rules that need data (NULL counts, duplicates, orphans, row counts) report UNVERIFIED until the sandbox/baseline data supplies `data_facts`.

## Tests executed (actual)
- `cd backend && python -m pytest -o addopts=`: **307 passed, 1 skipped** (last run: 16.5 s; includes the repository-level `../tests`, 34 tests, and PostgreSQL-backed tests). Earlier per-area counts (may have grown): API 27, database tools 9, parser 31, alembic/sequence 7, inspector 2 (real PG 16), python analyzer 11, risk engine 50, sandbox policy 50, sandbox runner 20 (real PG 16, cleanup verified CLEAN), docker backend 2 (command hardening only), agent 36.
- `npm run typecheck`, `npm run build`, `npm test` (frontend): clean, 4 tests passed.
- Skipped: `test_real_ollama_live_mode` (needs `SS_OLLAMA_TESTS=1`, Ollama + `qwen3.5:4b`) - NOT VERIFIED here.

## Not verified (see docs/LIMITATIONS.md)
- Docker sandbox backend (no daemon): command line unit-tested only.
- Live mode with a real Ollama/Qwen model (Ollama not installed): fake-model tests only; the real-model test is skipped.
- `scripts/*.ps1` and Windows 11 (no PowerShell here).
- `docker-compose.yml` (not started).

## Next
- Run the PowerShell scripts on Windows 11, `ollama pull qwen3.5:4b` and the live-mode test (`SS_OLLAMA_TESTS=1`), and verify the Docker sandbox backend with a daemon.

## Post-release fixes
- D14: `PythonRepoAnalyzer._entity_of_chain` recursed forever on `query = query.where(...)`; it now tracks the variable names being resolved (regression test in `tests/test_python_analyzer.py`).
- D15: `python -m app.database.init` now checks `server_encoding` and refuses a non-UTF8 database with a clear message (regression test in `tests/test_database_tools.py`).
