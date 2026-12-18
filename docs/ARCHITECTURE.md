# Architecture

```
                         +------------------------- React dashboard (frontend/) -------------------------+
                         | Overview, New analysis, Migration explorer, Dependency explorer, Risk,         |
                         | Compatibility, Agent investigation, Report, Settings        (talks to /api/v1)  |
                         +------------------------------------+-------------------------------------------+
                                                              |
                         +------------------------------------v-------------------------------------------+
                         | FastAPI (backend/app/api)  - validation, repo-root confinement, job manager     |
                         +-----+-------------------+--------------------+-------------------+-------------+
                               |                   |                    |                   |
                     +---------v------+  +---------v-------+  +---------v--------+  +-------v----------+
                     | analysis/      |  | risk/           |  | agents/          |  | sandbox/         |
                     | parser, schema |  | rules, scoring, |  | LangGraph graph, |  | policy, runner,  |
                     | dependencies   |  | evidence,       |  | tools, planner,  |  | cluster, docker, |
                     | (static only)  |  | recommendations |  | LLM guardrails   |  | merge            |
                     +----------------+  +-----------------+  +--------+---------+  +-------+----------+
                                                                       | optional           | disposable
                                                              local Ollama model     PostgreSQL instance
                         +---------------------------------------------------------------------------+
                         | Persistence (backend/app/models, services): SchemaSentinel's own PostgreSQL |
                         +---------------------------------------------------------------------------+
```

## Principles

1. **Deterministic first.** Parsing, schema simulation, dependency resolution, risk rules, scoring and evidence validation use no model. The agent can run without one.
2. **The model is an advisor.** It may request additional allowlisted checks, order findings for attention and write explanations. It cannot execute SQL, supply tool arguments (paths, SQL), remove a required check, or change a finding. Its text is validated against the deterministic result and replaced when it does not match.
3. **Untrusted inputs.** Migrations and repositories are data. Python is parsed with `ast`; Alembic modules are never imported; repository files are never executed.
4. **Fail closed.** Anything not positively recognised (statement form, dependency, Alembic operation) is reported as unsupported or unresolved. It is never assumed safe and never silently dropped.
5. **Say how you know.** Every finding carries evidence and a verification status. Reports state their mode, what was executed and what was not.

## Data flow for one analysis

1. **Input**: baseline schema SQL, migration files (upload, inline, repository files or a git diff), optional repository path, optional synthetic data.
2. **Parse** (`analysis/parser`): statements with line numbers, support level (SUPPORTED / PARTIAL / UNSUPPORTED / PARSE_ERROR), operations. Alembic files become equivalent SQL; dynamic code becomes an *unresolved operation*.
3. **Sequence check**: duplicate/missing/cyclic revisions, branches, ordering. No silent reordering.
4. **Schema simulation** (`analysis/schema`): the statements are applied to the baseline model, producing exact `SchemaChange` records and the proposed schema. Inconsistencies (for example a column that does not exist) are reported.
5. **Dependencies** (`analysis/dependencies`): models, queries, ORM use, call graph, each with a confidence.
6. **Risk rules** (`risk/`): SS-R001 to SS-R016 over changes, dependencies and optional data facts; evidence validator; scoring; recommendations.
7. **Sandbox** (`sandbox/`): disposable PostgreSQL; baseline loaded; statements pass the policy, then execute one by one; application SQL is checked with `PREPARE`; ORM and structural checks run on the catalog; the sandbox is destroyed and cleanup is verified.
8. **Merge** (`sandbox/merge.py`): measured results update the findings (verification status, compatibility status, evidence) and may add findings (SS-R017 to SS-R020).
9. **Report** (`agents/report.py`): JSON and Markdown with mode, findings, evidence, sandbox results, recommendations and unresolved items.

## Backend layout

| Package | Responsibility |
|---|---|
| `app/analysis/parser` | SQL and Alembic parsing, sequence analysis, type classification |
| `app/analysis/schema` | Schema model, change derivation, evolution, diff, live catalog inspector |
| `app/analysis/dependencies` | File scanner, Python analyzer, SQL reference extraction, layered graph |
| `app/risk` | Rules, context, scoring, evidence validation, PostgreSQL behaviour facts, recommendations |
| `app/sandbox` | Policy lexer, cluster backends, runner, application checks, merge |
| `app/agents` | LangGraph graph, state, tools, planner, LLM client, validation, report |
| `app/api`, `app/schemas`, `app/services` | HTTP layer, request/response models, orchestration and persistence |
| `app/models`, `migrations/` | SQLAlchemy tables and Alembic revisions for SchemaSentinel's own data |
| `app/core` | Settings, error type, path/ref validation |

## Persistence

SchemaSentinel stores its own data in PostgreSQL (JSONB for structured results). Tables: `repositories`, `analyses`, `migrations`,
`migration_statements`, `schemas` (baseline / proposed / sandbox before / sandbox after / synthetic data snapshots), `schema_objects`, `code_files`,
`code_dependencies`, `findings`, `evidence`, `recommendations`, `compatibility_tests`, `test_results`, `agent_events`, and `jobs` (the 14 tables of the
specification plus `jobs`). The final report is stored on the analysis row. Schema is managed by Alembic (`backend/migrations`). `python -m app.database.reset --yes` re-creates these tables only; it
refuses non-local hosts and databases whose name does not start with `schemasentinel`, and never drops a database.

## Background jobs

Long operations (dependency scan, compatibility test, investigation) return `202` with a job. A bounded thread pool runs them (`job_workers`,
`job_queue_max`; the queue limit answers `429`). Job state is persisted; jobs left running by a crash are marked `FAILED` at the next start. The job
time limit is *soft*: an `overdue` flag is set, it does not kill a thread. Hard limits come from the sandbox watchdog, the LLM timeout and the git timeout.

## Trust boundaries

| Boundary | Control |
|---|---|
| Browser to API | Localhost bind by default; JSON validation with `extra=forbid`; body-size limit; request IDs; no stack traces in responses |
| API to filesystem | Repository paths must resolve inside configured roots; files are read with size/count limits; symlinks are not followed for config |
| API to git | No shell; refs validated; hooks, fsmonitor and external diff disabled; user git config ignored; timeout |
| Backend to SQL | Only the sandbox executes migration SQL; policy is independent of the parser; non-superuser role |
| Backend to model | Bounded, sanitised JSON `DATA` only; model output is validated; tool arguments cannot come from the model |
