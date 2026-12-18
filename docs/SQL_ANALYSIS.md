# SQL and migration analysis

## Principles

* The parser is **SQLGlot with the PostgreSQL dialect**. It is a convenience parser, **not a security boundary**: execution safety is decided by an independent policy (see SANDBOX_SECURITY).
* Nothing is executed during parsing. Alembic migrations are parsed with Python `ast`; they are never imported or run.
* Every statement gets a **support level**: `SUPPORTED` (fully interpreted), `PARTIAL` (some effects understood, others not), `UNSUPPORTED` (recognised but not interpreted) or `PARSE_ERROR`. Anything below `SUPPORTED` produces an `UNVERIFIED` finding (SS-R014); it is never assumed safe.
* PostgreSQL behaviour is only asserted where the documentation states it (`risk/pg_behavior.py`). Behaviour that depends on version, expression volatility or data is reported with an unverified condition.

## What is interpreted

| Statement family | Interpreted effects |
|---|---|
| `CREATE TABLE` | columns (type, nullability, default, identity/serial, generated), PK/UNIQUE/CHECK/FK constraints, inline and table-level |
| `ALTER TABLE` | add/drop/rename column; alter type, set/drop NOT NULL, set/drop default; add/drop constraint (including `NOT VALID`); rename table/constraint |
| `DROP TABLE`, `TRUNCATE` | with `IF EXISTS` and `CASCADE` flags |
| `CREATE/DROP INDEX` | columns, expressions, uniqueness, method, predicate, `CONCURRENTLY` |
| `CREATE/ALTER/DROP TYPE` (enum) | create, `ADD VALUE`, `RENAME VALUE`, drop |
| `INSERT`, `UPDATE`, `DELETE` | table, written columns, presence of `WHERE`; an `UPDATE` whose `WHERE` is a conjunction of `col IS NULL` covering every written column is flagged `only_fills_nulls` |
| `CREATE SEQUENCE`, views | recorded; effects on application code are not modelled |

## Alembic

`upgrade()` bodies are translated to equivalent SQL for: `create_table`, `drop_table`, `rename_table`, `add_column`, `drop_column`, `alter_column`
(type, nullability, default, rename), `create_index`, `drop_index`, `create_foreign_key`, `create_unique_constraint`, `create_primary_key`,
`create_check_constraint`, `drop_constraint`, and `execute` with a string literal. `revision`, `down_revision`, `branch_labels` and `depends_on` are read from
plain assignments.

Anything else is an **unresolved operation** with the source line: loops, computed names or types, unknown `op.*` calls, `op.execute` with a non-literal,
imports of helper modules. Unresolved operations are shown in the UI and make the affected findings `UNVERIFIED`.

## Sequence analysis

Detects duplicate revisions, missing predecessors, cycles, multiple heads/branches and a provided order that disagrees with the chain. The result
may include a *suggested* order; migrations are **never silently reordered**. When the analysis declares `baseline_revision`, the first migration's expected parent is compared with it and a mismatch is reported.

## Schema model and changes

* `SchemaModel` holds tables, columns, constraints, indexes, enums, sequences and views. It can be built from SQL (static) or from a live catalog
  (`schema/inspector.py`, used for the sandbox). Types use PostgreSQL's `format_type()` spelling so both sources compare equal; `tests/test_inspector.py` proves this on the demo baseline.
* `evolve()` applies statements in order and emits **`SchemaChange`** records with exact source file and line. These statement-derived changes are the primary record.
* A **snapshot diff** (baseline vs proposed) is a cross-check and the *only* source of `POSSIBLE_RENAME_COLUMN` (a drop plus an add of a compatible column). A possible rename is never presented as a confirmed rename.
* Simulation issues (dropping a missing column, adding an existing one, referencing an unknown table) are reported as SS-R016.

## Known gaps

Procedural code (functions, triggers, `DO` blocks), partitioning details, extensions, row-level security, grants and many rarely used `ALTER` forms are not interpreted. They are surfaced as `UNSUPPORTED`/`PARTIAL`, not guessed.
