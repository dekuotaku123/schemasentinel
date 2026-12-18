# SchemaSentinel demo repository

A small, **entirely synthetic** e-commerce back end used to demonstrate SchemaSentinel. It is not derived from any real system and the
seed data is fake. It is isolated from the SchemaSentinel code: SchemaSentinel only *reads* these files (static AST analysis) and never imports or
executes them.

| Path | Contents |
|---|---|
| `app/models/` | SQLAlchemy models: `User`, `Order`, `Payment`, `AuditLog` |
| `app/repositories/` | Data access (ORM and raw SQL) |
| `app/services/` | Business logic on top of the repositories |
| `app/queries/` | Raw SQL query examples (reports) |
| `schema/baseline.sql` | PostgreSQL schema the application expects today |
| `migrations/` | Alembic environment and the baseline revision |
| `seed/synthetic_data.sql` | Synthetic rows, deliberately containing duplicate e-mails, orphaned `audit_log.user_id` values and over-long order notes |
| `scenarios/` | Ten proposed migrations of varying risk (`NN_name/`), each with a `NOTES.md` that describes the change, **not** the expected analysis result |

Expected outcomes are kept outside this directory (`tests/end_to_end/expected/`) so they are never visible to the agent.
