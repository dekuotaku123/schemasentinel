# Limitations and verification status

This file lists what SchemaSentinel does **not** do, and what the author could **not run** in the build environment. It is meant to be read before relying on any result.

## Status vocabulary

| Status | Meaning |
|---|---|
| IMPLEMENTED | Code exists. |
| EXECUTION VERIFIED | Code was run and its result checked, in the build environment, by an automated test or a recorded manual run. |
| PARTIALLY VERIFIED | Some parts executed; the rest only unit-tested or reviewed. |
| NOT VERIFIED | Code exists but was not run end to end. |
| NOT IMPLEMENTED | Does not exist. |

## Verification status by component

| Component | Status | Evidence / gap |
|---|---|---|
| SQL parsing and schema simulation (PostgreSQL dialect) | EXECUTION VERIFIED | Parser tests; the static baseline schema equals the catalog read from a real PostgreSQL 16 for the demo baseline. |
| Alembic parsing (AST only) | EXECUTION VERIFIED | Unit tests; the demo's real `alembic upgrade` is also run in tests to confirm the baseline revision equals `baseline.sql`. Dynamic Python goes to `UNRESOLVED_ALEMBIC_OPERATION`. |
| Python dependency analysis | PARTIALLY VERIFIED | Verified on the demo repository and unit fixtures. The call graph and instance-attribute edges are heuristic and marked INFERRED. |
| Risk rules SS-R001 to SS-R016 and scoring | EXECUTION VERIFIED | Unit tests plus the ten demo scenarios against independent expectations. |
| Local PostgreSQL sandbox | EXECUTION VERIFIED | Throw-away `initdb` cluster on PostgreSQL 16.15; statement policy, timeouts, watchdog and cleanup report (`CLEAN`) are tested. |
| Docker sandbox backend | NOT VERIFIED | The build environment has a Docker CLI but no daemon. Only the generated command line (hardening flags) is unit-tested. |
| LangGraph agent, deterministic mode | EXECUTION VERIFIED | Agent tests and all ten scenarios through the API. |
| LangGraph agent, live mode with Ollama/Qwen | NOT VERIFIED | Ollama is not installed here. Live-mode logic is tested with a fake model (validation, fallback, unavailable-at-start). One opt-in test against a real model exists and was skipped. The behaviour of `qwen3.5:4b` itself is unknown. |
| REST API (`/api/v1`), persistence, Alembic `0001` | EXECUTION VERIFIED | API tests on a real PostgreSQL; the 13-step flow; migration upgrade/downgrade and no drift. |
| React dashboard | PARTIALLY VERIFIED | Typecheck, build, 4 unit tests, and a headless-Chrome run of every page against the real API with no console errors. Not tested on other browsers, narrow screens, or with a screen reader. |
| `scripts/*.ps1` (PowerShell) | NOT VERIFIED | There is no PowerShell in the build environment. The equivalent shell sequence (`.env`, init, seed, uvicorn serving UI and API, reset) was run, but the `.ps1` files were never executed. Windows 11 is the intended target and is untested. |
| `docker-compose.yml` | NOT VERIFIED | Provides the application database only; not started here (no daemon). |

The last full test run in the build environment was 307 passed and 1 skipped (the opt-in real-Ollama test).

## What the analysis cannot tell you

* **Execution success is not compatibility.** A migration that runs can still break the application (scenarios 2, 3 and 6 execute successfully). Conversely, the tool reports compatibility only as "nothing it checked failed".
* **No safety guarantee.** The tool never says a migration is safe. The best outcome is "no issue found by the checks that were run", together with the checks it could not run.
* **Synthetic data is not production data.** Failures on synthetic rows are labelled `SYNTHETIC_DATA_VERIFIED`. They show a mechanism, not that your data has the problem. Passing on synthetic data proves nothing about production. The demo scenario 9 cannot show large-table behaviour because the seed is tiny; the tool reports lock and rewrite behaviour from PostgreSQL documentation and never invents a duration.
* **Production size, load and lock queues are unknown.** Only a human with production metrics can judge lock-wait impact.
* **Application coverage is partial.** Only Python is analysed, by static AST. Dynamic SQL (string building at runtime), reflection, other languages, stored procedures, triggers that touch the column, views, BI tools and other services reading the database are not seen. Unresolved references make the report say so (SS-R015) and lower certainty.
* **ORM support is limited** to the declarative patterns the analyzer recognises. Something it does not recognise is not "no dependency".
* **Migration statements** outside the supported set are not simulated: they become SS-R014 findings and are listed as not executed.
* **Version-dependent behaviour** (for example default-value rewrites) is reported with its certainty. When a behaviour depends on the server version or expression volatility, it is marked `DEPENDS`/`UNKNOWN` and left UNVERIFIED rather than guessed.
* **Rename detection from snapshot diffs is a guess.** A drop plus an add of a similar column is reported as POSSIBLE_RENAME. Renames written as statements are exact.
* **Evidence of DATABASE_EXECUTION, STATIC_ANALYSIS and COMPATIBILITY_TEST kinds** is accepted as recorded by the tools that produced it; the evidence validator checks structure and consistency, not that a tool was honest.

## Security limitations

* **The API has no authentication.** It binds to `127.0.0.1` by default. Do not expose it to a network without adding authentication and TLS in front of it.
* **The local sandbox shares the host kernel and filesystem.** The throw-away PostgreSQL cluster runs as the same OS user as the API, on a loopback port, with SCRAM authentication and a per-run non-superuser role. The statement policy (an independent lexer, allowlist first, not SQLGlot) is the primary control, and unknown statements go to manual review. A database owner can use trusted extensions, so the policy, not the role, is what blocks `CREATE EXTENSION`. For stronger isolation use the Docker backend; it was **not verified here**.
* **The policy is a defence, not a proof.** It was tested with a set of hostile statements; no claim is made that it is exhaustive. Never point the sandbox at a production database: it only ever creates its own cluster.
* **Job timeouts are soft** (an `overdue` flag). Hard limits come from the sandbox watchdog (60 s), the statement and lock timeouts, the LLM timeout and the git timeout.
* **Repository paths** are restricted to configured roots (`SS_REPO_ROOTS`), but anything inside a root is readable by the analyzer.

## Agent and model limitations

* The language model is optional and can neither run SQL, nor change findings, nor remove required checks. It adds tool requests, a priority hint and narrative, all validated. A 4B-parameter local model may produce poor or rejected text; rejected text is replaced by deterministic text and the replacement is recorded.
* If live mode is requested and the model is unavailable at the start, the run stops with `LLM_UNAVAILABLE`. It does not fall back to deterministic mode silently.

## Product scope

* PostgreSQL only (tested on 16). Other databases are not supported.
* Docker Compose starts only the application database. There is no tested application Dockerfile, and no deployment tooling.
* Not implemented: multi-user accounts, authentication, CI integration, non-Python code analysis, data-volume estimation from production statistics, automatic generation of migrations.
* About 21 non-behavioural `ruff` style findings remain in `backend/app`.

## Defects the build found in itself

Defects found by running the scenarios and checks, all fixed with regression tests, are listed in `docs/BUILD_STATE.md`.
