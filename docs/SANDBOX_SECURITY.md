# Sandbox security

## Purpose and threat model

The sandbox runs a proposed migration in a **disposable PostgreSQL instance** so that failures, data problems and application incompatibilities are *observed* instead of guessed.

The migration is **untrusted input**. It may be buggy or hostile: file access through `COPY ... PROGRAM`, server configuration changes, role escalation, calls to external servers,
resource exhaustion, or attempts to smuggle a second statement past a parser. The sandbox must never reach a real database, the host filesystem beyond its own directory, or any production credential.

Not in scope: defending against a malicious *PostgreSQL server binary*, a compromised host, or kernel-level container escapes.

## Defence in depth

| Layer | Control |
|---|---|
| 1. Never the real database | The sandbox creates its own instance; there is no connection string for a user database anywhere in the execution path. Production credentials are never read. |
| 2. Independent policy | `sandbox/policy.py` has its **own lexer** and an **allowlist-first** decision procedure. It does not use SQLGlot, which is a convenience parser and not a security boundary. |
| 3. Unknown means not executed | Anything not positively recognised gets `MANUAL_REVIEW` and is **not executed**. Known-dangerous constructs get `BLOCK`. Both are listed in the report with the reason (SS-R019). |
| 4. One statement at a time | Every statement is sent with `execute(sql, prepare=True)`; PostgreSQL rejects text containing more than one command, so a disagreement between the lexer and the server fails closed. |
| 5. Least-privilege role | A per-run role: `NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS`, with a connection limit; it owns a per-run database. `CONNECT` on `postgres` and `template1` is revoked from `PUBLIC`. |
| 6. Time limits | `statement_timeout` (15 s), `lock_timeout` (3 s), `idle_in_transaction_session_timeout` (30 s), set as role defaults **and** per connection; plus a wall-clock watchdog per statement (60 s) that cancels even if a `SET` tried to lift the timeout. A migration's own `SET` of these timeouts is executed only for a positive value of at most 60 s; `0`, `DEFAULT`, expressions, unparsable values and larger values are not executed (manual review), so a migration cannot disable the limits. The watchdog exists in addition, as an independent limit. |
| 7. Resource limits | Local backend: small `shared_buffers`, `temp_file_limit`, `max_connections`. Docker backend: memory, CPU and PID limits. |
| 8. Network isolation | The local cluster listens on `127.0.0.1` on a random port with SCRAM and a random password. The Docker container publishes `127.0.0.1` only. |
| 9. Automatic cleanup | The process is stopped and the data directory removed (or the container removed); cleanup is *verified* (process gone, directory gone, port released) and reported as `CLEAN`/`PARTIAL`/`FAILED`. An `atexit` reaper handles abnormal exits. |

## Policy decisions

* **Allowed forms** (examples): `CREATE/ALTER/DROP` for table, index, type, sequence, view, schema, domain; `INSERT/UPDATE/DELETE/TRUNCATE/MERGE`; `COMMENT ON`; transaction control; a small set of `SET` variables; `SELECT`.
* **Blocked** (always): `COPY` (any form), `ALTER SYSTEM`, role/user/group administration, `CREATE/ALTER/DROP DATABASE`, tablespaces, `GRANT/REVOKE`, role switching (`SET ROLE`, `SET SESSION AUTHORIZATION`), foreign servers, user mappings, subscriptions and publications, `LOAD`, languages, event triggers, `OWNER TO`, `SET TABLESPACE`.
* **Blocked functions and objects** referenced anywhere in a statement: filesystem and program functions (`pg_read_file`, `pg_ls_dir`, `lo_import`/`lo_export`, ...), `dblink` and similar network functions, administrative functions (`pg_terminate_backend`, `set_config`, advisory locks, ...), `pg_sleep`, and credential catalogs (`pg_authid`, `pg_shadow`, ...).
* **Manual review**: procedural code (`DO`, functions, procedures, triggers), `CALL`, `EXECUTE`, `PREPARE`, `EXPLAIN`, `SECURITY DEFINER`, row-level-security changes, and any unrecognised statement form.
* **`CREATE EXTENSION`** is blocked unless the name is in an explicit per-run allowlist (empty by default).

After the first statement that is blocked, in manual review, unresolved or failed, later statements are marked `SKIPPED_*` and the run status is `INCOMPLETE`/`FAILED`: later results would describe a schema that never existed.

## Application checks never execute application SQL

Application queries found by the dependency analyzer are only **prepared** (`PREPARE`), which makes PostgreSQL parse and resolve names without running them. A query that prepared
on the baseline but fails after the migration (for example `42703 undefined_column`) is a measured incompatibility. Queries that fail to prepare for other reasons (for example parameter typing) are recorded separately (`ERROR_OTHER`) and are not counted as migration-introduced incompatibilities.

## Known weaker points (read these)

* **The local backend shares the host kernel and filesystem namespace and the loopback interface.** The database owner role can use PostgreSQL features that do not need superuser (for example trusted extensions), so the **policy** is the primary control, not the role. Prefer the Docker backend where it is available.
* The Docker backend (`--cap-drop ALL`, `no-new-privileges`, read-only root, tmpfs data directory, no host mounts, no Docker socket, memory/CPU/PID limits, random password, loopback publish only) is **implemented and its command line is unit-tested, but it was never run against a Docker daemon** by the author (none was available). Status: **NOT VERIFIED**.
* Starting `initdb`/`postgres` as a subprocess is itself powerful. The backend must run as an unprivileged user in production.
* The policy is an allowlist of statement *forms*; a permitted `CREATE TABLE` can still consume resources until the limits above trigger.
* Synthetic fixture data supplied by the user is executed as SQL too and is subject to the same policy.

## What the report tells you

For each run: backend, server version, data provenance (`NONE` or `SYNTHETIC`), per-statement status (`EXECUTED`, `FAILED`, `BLOCKED`, `MANUAL_REVIEW`, `SKIPPED_*`), SQLSTATE and message for failures, the policy reason for statements that were not executed, and the cleanup result.
**A statement that executed is not evidence that the migration is safe** for production data volume, locking behaviour or application traffic, and the report says so.
