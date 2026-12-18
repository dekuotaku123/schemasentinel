# Demo guide

The demo uses `demo-repository/`, a **synthetic** shop back end (users, orders, payments, audit log). It is not derived from any real system. The seed data is fake and contains three deliberate defects so that some migrations fail:

| Defect in `seed/synthetic_data.sql` | Needed by |
|---|---|
| Three e-mail addresses appear twice | scenario 8 (UNIQUE) |
| Two `audit_log.user_id` values (999, 1000) have no user | scenario 7 (foreign key) |
| `orders` has rows, and several `orders.notes` values are longer than 40 characters | scenario 4 (NOT NULL without default) and scenario 5 (type narrowing) |

Expected outcomes are **not** in the demo repository. They are kept in `tests/end_to_end/expected/scenarios.json` and checked by `tests/end_to_end/test_demo_scenarios.py` (which runs all ten scenarios against a real PostgreSQL sandbox). The agent never reads that file.

## Setup

```powershell
.\scripts\check_environment.ps1
.\scripts\demo.ps1               # deterministic mode, opens http://127.0.0.1:8000
```

## Doing one scenario in the UI

1. **New analysis**. Name it after the scenario.
2. Repository: choose the `demo-repository` root (the `.schemasentinel.json` file there excludes migrations, scenarios and seed files from the code scan, so only `app/` is analysed).
3. Baseline schema: paste or upload `demo-repository/schema/baseline.sql`.
4. Migration: upload the SQL file from `demo-repository/scenarios/NN_*/` (scenario 10: both `.py` files, in order, and set the baseline revision to `0001_baseline`).
5. Optional but recommended for scenarios 4, 5, 7 and 8: synthetic data = `demo-repository/seed/synthetic_data.sql`. 
6. Open **Agent investigation** and start it (Deterministic). Then read **Risk analysis**, **Compatibility testing**, **Dependency explorer** and **Migration report**.

The same through the API (PowerShell):

```powershell
$base = 'http://127.0.0.1:8000/api/v1'
$demo = (Resolve-Path .\demo-repository).Path
$a = Invoke-RestMethod "$base/analyses" -Method Post -ContentType 'application/json' -Body (@{
    name = 'scenario 2'; repository_path = $demo; baseline_sql = (Get-Content .\demo-repository\schema\baseline.sql -Raw)
    synthetic_sql = (Get-Content .\demo-repository\seed\synthetic_data.sql -Raw) } | ConvertTo-Json)
Invoke-RestMethod "$base/analyses/$($a.id)/migrations" -Method Post -ContentType 'application/json' `
    -Body (@{ repository_files = @('scenarios/02_drop_column/001_drop_email.sql') } | ConvertTo-Json)
$job = Invoke-RestMethod "$base/analyses/$($a.id)/investigate" -Method Post -ContentType 'application/json' -Body '{"mode":"deterministic"}'
do { Start-Sleep 1; $j = Invoke-RestMethod "$base/jobs/$($job.id)" } while ($j.status -in 'QUEUED','RUNNING')
(Invoke-RestMethod "$base/analyses/$($a.id)/report").report.overall.severity
```

## The ten scenarios

The results below were **measured** by running each scenario through the API in deterministic mode on PostgreSQL 16.15 with the synthetic seed (scenario 10 with baseline revision `0001_baseline`). The end-to-end tests assert the independent expectations; these exact scores are what the current code produced and may change if rules are tuned.

| # | Migration | Overall (score) | Findings (rule, severity) | Sandbox result |
|---|---|---|---|---|
| 1 | `ALTER TABLE users ADD COLUMN nickname VARCHAR(100);` | INFORMATIONAL (0) | none | Executed; no application query fails. This is the strongest statement the tool makes, and the report still lists its standing limitations. |
| 2 | `ALTER TABLE users DROP COLUMN email;` | CRITICAL (93) | SS-R001 CRITICAL, SS-R010 CRITICAL, SS-R017 HIGH | The statement **executes**, yet two queries fail to prepare with `42703` (`user_repository.py:15`, `order_repository.py:27`). Payment and audit code is not reported. Execution success is not compatibility. |
| 3 | `ALTER TABLE users RENAME COLUMN email TO email_address;` | CRITICAL (87) | SS-R003 CRITICAL, SS-R017 HIGH | Executes; the same two queries fail with `42703`. |
| 4 | `ALTER TABLE orders ADD COLUMN status VARCHAR(30) NOT NULL;` | CRITICAL (82) | SS-R006 CRITICAL (`SYNTHETIC_DATA_VERIFIED`) | Statement **fails** (`23502 not_null_violation`) because the synthetic `orders` table has rows. Run status `FAILED`. |
| 5 | `ALTER TABLE orders ALTER COLUMN notes TYPE VARCHAR(40);` | CRITICAL (93) | SS-R004 CRITICAL, SS-R009 HIGH (both `SYNTHETIC_DATA_VERIFIED`) | Statement **fails** (`22001 string_data_right_truncation`): long notes exist in the synthetic data. |
| 6 | `DROP TABLE payments;` | CRITICAL (92) | SS-R002 CRITICAL, SS-R010 CRITICAL | Executes; `reports.py:31` and `payment_repository.py:21` fail with `42P01`. |
| 7 | `ALTER TABLE audit_log ADD CONSTRAINT ... FOREIGN KEY (user_id) REFERENCES users (id);` | CRITICAL (81) | SS-R011 CRITICAL, SS-R009 HIGH | Statement **fails** (`23503 foreign_key_violation`): two orphan `user_id` values. |
| 8 | `ALTER TABLE users ADD CONSTRAINT uq_users_email UNIQUE (email);` | CRITICAL (81) | SS-R007 CRITICAL, SS-R009 HIGH | Statement **fails** (`23505 unique_violation`): duplicate e-mails. |
| 9 | `CREATE INDEX ix_orders_user_created ON orders (user_id, created_at);` | MEDIUM (38) | SS-R008 MEDIUM (`STATICALLY_DETERMINED`) | Executes. The finding states only the documented behaviour (a non-concurrent build blocks writes while it runs), **claims no duration**, and keeps the open condition *production table size unknown (the sandbox rows are synthetic)*. Recommendation: `CREATE INDEX CONCURRENTLY`. |
| 10 | Alembic: add nullable `users.email_address`, then `UPDATE users SET email_address = email WHERE email_address IS NULL` | INFORMATIONAL (0) | SS-R010 INFORMATIONAL (the backfill only fills NULL cells) | Both statements execute; no application query fails; `email` is kept. |

Notes on reading the table:

* The SQLSTATEs come from PostgreSQL itself (stored with each statement result in the compatibility test, under `error.sqlstate`).
* SS-R009 is HIGH in scenarios 5, 7 and 8 **not** because the tables are known to be large (synthetic row counts are never used for that) but because the sandbox merge raises any finding attached to a statement that failed in the sandbox to at least HIGH.
* SS-R017 (HIGH) is added when an application query that prepared on the baseline fails after the migration.
* Scores rank findings; they are not probabilities. Scenarios 4, 7 and 8 fail on the *synthetic* data only; whether production data has the same problem is something the tool cannot know. The report's expand-and-contract plan includes read-only verification queries (for example a count of NULL rows, orphan rows or duplicate keys) that you would run against your real data before releasing.

### Why scenario 10 is safer than 2 and 3

All three move toward `email_address`. Scenarios 2/3 remove the old name in one step, so every application version that still uses `email` fails the moment the migration commits. Scenario 10 adds the new column first and leaves `email` in place:
old and new code both work during the rollout, the application can dual-write and switch reads, and only then does a later migration drop the old column (when SchemaSentinel can verify that no code references it). The tests assert this ordering (overall severity, score and number of broken queries are strictly lower).

## Live mode

Install the model yourself (`ollama pull qwen3.5:4b`), start Ollama, then `.\scripts\demo.ps1 -Mode live`. The Settings page shows whether the model is reachable. Findings, severities and sandbox results are identical to deterministic mode; the model adds
extra tool requests, a priority hint and written explanations, each checked against the deterministic result. The report header says `LIVE` or `LIVE (DEGRADED)`. This path was **not executed** by the author because Ollama was not available (status NOT VERIFIED).

## Resetting

`.\scripts\reset.ps1` clears SchemaSentinel's own stored analyses. It does not touch the demo repository. Nothing in the demo touches any other database: the sandbox is created and removed per run.
