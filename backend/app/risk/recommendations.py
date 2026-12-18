"""Safer-migration (expand-and-contract) recommendation planner.

Plans are advisory text + SQL *templates*.  ``safer_sql`` only ever contains non-destructive
statements; destructive "contract" steps are described and shown as deferred templates that must
only be run after the stated preconditions hold.  Identifiers are taken from the analysed schema.
"""

from __future__ import annotations

import re

from app.risk.context import RiskContext, Usage
from app.risk.models import Recommendation

_SIMPLE = re.compile(r"^[a-z_][a-z0-9_]*$")


def qi(name: str) -> str:
    return name if _SIMPLE.match(name) else '"' + name.replace('"', '""') + '"'


def qt(schema: str, table: str) -> str:
    return qi(table) if schema == "public" else f"{qi(schema)}.{qi(table)}"


def _step(phase: str, title: str, detail: str, sql: str | None = None, deferred: bool = False, order: int | None = None) -> dict:
    s: dict = {"phase": phase, "title": title, "detail": detail}
    if sql:
        s["sql"] = sql
    if deferred:
        s["deferred"] = True
    if order is not None:
        s["deploy_order"] = order
    return s


def _deploy_note(u: Usage) -> str:
    n = len(u.files)
    return f"{n} file(s) and {len(u.functions)} function(s) currently reference it" if n else "no static references were found (dynamic SQL may still exist)"


def rename_column(ctx: RiskContext, schema: str, table: str, old: str, new: str, u: Usage) -> Recommendation:
    t = qt(schema, table)
    col = ctx.baseline.find_table(f"{schema}.{table}")
    c = col.column(old) if col else None
    typ = c.data_type if c else "<type>"
    nn = " NOT NULL" if c and not c.nullable else ""
    add_sql = f"ALTER TABLE {t} ADD COLUMN {qi(new)} {typ};"
    backfill = f"UPDATE {t} SET {qi(new)} = {qi(old)} WHERE {qi(new)} IS NULL;  -- run in primary-key batches on large tables"
    steps = [
        _step("EXPAND", "Add the new column (nullable)", "Catalog-only change; existing code keeps working.", add_sql, order=1),
        _step("APPLICATION COMPATIBILITY", "Deploy code that writes both columns and reads the new one (falling back to the old)",
              f"Update every reference to {old!r}: {_deploy_note(u)}. Dual-write until all application versions are upgraded.", order=2),
        _step("BACKFILL", "Backfill existing rows in batches", "Avoid one huge transaction; keep the backfill idempotent.", backfill, order=3),
        _step("VERIFICATION", "Verify data consistency",
              f"SELECT count(*) FROM {t} WHERE {qi(new)} IS DISTINCT FROM {qi(old)};  -- expect 0", None, order=4),
    ]
    if nn:
        steps.append(_step("VERIFICATION", "Enforce NOT NULL safely",
                           f"Add CHECK ({qi(new)} IS NOT NULL) NOT VALID, VALIDATE it, then SET NOT NULL (PostgreSQL 12+ skips the scan when the "
                           f"validated CHECK exists).", f"ALTER TABLE {t} ADD CONSTRAINT {qi(table + '_' + new + '_nn')} CHECK ({qi(new)} IS NOT NULL) NOT VALID;\n"
                           f"ALTER TABLE {t} VALIDATE CONSTRAINT {qi(table + '_' + new + '_nn')};", order=5))
    steps.append(_step("CONTRACT", "Drop the old column only after no deployed code references it",
                       "Confirm via logs/pg_stat_statements that the old name is no longer used, and that older application versions are retired.",
                       f"-- DEFERRED, destructive: ALTER TABLE {t} DROP COLUMN {qi(old)};", deferred=True, order=9))
    return Recommendation(
        summary=f"Do not rename {table}.{old} in place while any deployed application version still uses the old name; use expand-and-contract.",
        steps=steps, safer_sql=[add_sql],
        rollback_notes=["Until the contract step, every phase is reversible (drop the new column).",
                        "After the old column is dropped its data and name cannot be restored without a backup."])


def drop_column(ctx: RiskContext, schema: str, table: str, col: str, u: Usage) -> Recommendation:
    t = qt(schema, table)
    steps = [
        _step("APPLICATION COMPATIBILITY", "Remove every reference to the column from application code and ORM models first",
              f"{_deploy_note(u)}. Deploy and let all running versions retire.", order=1),
        _step("VERIFICATION", "Verify nothing still reads or writes the column",
              "Check pg_stat_statements / query logs for the column name, and ensure no views, triggers or reports depend on it.", order=2),
        _step("EXPAND", "Optionally keep a recoverable copy", f"CREATE TABLE {qi(table + '_' + col + '_archive')} AS SELECT <primary key>, {qi(col)} FROM {t};",
              f"CREATE TABLE {qi(table + '_' + col + '_archive')} AS SELECT * FROM {t} WHERE false;  -- define keys, then copy data deliberately",
              order=3),
        _step("CONTRACT", "Drop the column in a later release", "Only after the steps above.", f"-- DEFERRED, destructive: ALTER TABLE {t} DROP COLUMN {qi(col)};",
              deferred=True, order=4),
    ]
    return Recommendation(summary=f"Stop using {table}.{col} in code before dropping it; drop in a separate, later release.", steps=steps,
                          rollback_notes=["DROP COLUMN is not reversible: the data is lost unless restored from backup. Rolling back the "
                                          "application after the drop does not bring the column back."])


def drop_table(ctx: RiskContext, schema: str, table: str, u: Usage, fk_children: list[str]) -> Recommendation:
    t = qt(schema, table)
    steps = [_step("APPLICATION COMPATIBILITY", "Remove models, queries and services that use the table", _deploy_note(u), order=1)]
    if fk_children:
        steps.append(_step("APPLICATION COMPATIBILITY", "Resolve foreign keys that reference the table",
                           "Referencing tables: " + ", ".join(fk_children) + ". Drop or repoint those constraints deliberately; avoid CASCADE.", order=2))
    steps.append(_step("EXPAND", "Rename instead of dropping (soft delete) to keep a rollback path", "Renaming is quick and reversible.",
                       f"ALTER TABLE {t} RENAME TO {qi(table + '_deprecated')};", order=3))
    steps.append(_step("CONTRACT", "Drop after a retention period", "Take and verify a backup first.", f"-- DEFERRED, destructive: DROP TABLE {qt(schema, table + '_deprecated')};",
                       deferred=True, order=4))
    return Recommendation(summary=f"Retire {table} in stages (code first, rename, then drop).", steps=steps,
                          safer_sql=[f"ALTER TABLE {t} RENAME TO {qi(table + '_deprecated')};"],
                          rollback_notes=["DROP TABLE cannot be rolled back after commit; only a backup restores the data."])


def alter_type(ctx: RiskContext, schema: str, table: str, col: str, old: str, new: str, u: Usage) -> Recommendation:
    t = qt(schema, table)
    newcol = f"{col}_new"
    add_sql = f"ALTER TABLE {t} ADD COLUMN {qi(newcol)} {new};"
    steps = [
        _step("EXPAND", "Add a column with the new type", "Catalog-only change.", add_sql, order=1),
        _step("APPLICATION COMPATIBILITY", "Dual-write and read the new column", _deploy_note(u), order=2),
        _step("BACKFILL", "Backfill with an explicit conversion, in batches", "Pre-check that every value converts; handle failures explicitly.",
              f"UPDATE {t} SET {qi(newcol)} = {qi(col)}::{new} WHERE {qi(newcol)} IS NULL;", order=3),
        _step("VERIFICATION", "Verify conversions and constraints", f"SELECT count(*) FROM {t} WHERE {qi(newcol)} IS DISTINCT FROM {qi(col)}::{new};", order=4),
        _step("CONTRACT", "Swap names and drop the old column in a later release", "Rename is brief; keep the old column until rollback is no longer needed.",
              f"-- DEFERRED: ALTER TABLE {t} RENAME COLUMN {qi(col)} TO {qi(col + '_old')}; ALTER TABLE {t} RENAME COLUMN {qi(newcol)} TO {qi(col)};",
              deferred=True, order=5),
    ]
    return Recommendation(summary=f"Changing {table}.{col} from {old} to {new} may rewrite the table or fail on existing values; migrate via a new column.",
                          steps=steps, safer_sql=[add_sql],
                          rollback_notes=["A narrowing conversion discards information that cannot be restored by converting back."])


def set_not_null(ctx: RiskContext, schema: str, table: str, col: str, pg_major: int) -> Recommendation:
    t = qt(schema, table)
    cn = qi(f"{table}_{col}_not_null")
    steps = [
        _step("VERIFICATION", "Find offending rows", f"SELECT count(*) FROM {t} WHERE {qi(col)} IS NULL;", order=1),
        _step("BACKFILL", "Backfill or fix NULLs in batches", "Choose a meaningful value; don't invent defaults silently.",
              f"UPDATE {t} SET {qi(col)} = <value> WHERE {qi(col)} IS NULL;", order=2),
        _step("EXPAND", "Add a CHECK constraint without scanning", "Brief lock only.",
              f"ALTER TABLE {t} ADD CONSTRAINT {cn} CHECK ({qi(col)} IS NOT NULL) NOT VALID;", order=3),
        _step("VERIFICATION", "Validate with a weaker lock", "Scans the table but allows normal reads and writes.",
              f"ALTER TABLE {t} VALIDATE CONSTRAINT {cn};", order=4),
    ]
    if pg_major >= 12:
        steps.append(_step("CONTRACT", "Set NOT NULL (no extra scan on PostgreSQL 12+), then drop the helper CHECK",
                           "PostgreSQL 12+ uses the validated CHECK to skip the full-table scan.",
                           f"ALTER TABLE {t} ALTER COLUMN {qi(col)} SET NOT NULL;\nALTER TABLE {t} DROP CONSTRAINT {cn};", order=5))
    else:
        steps.append(_step("CONTRACT", "Set NOT NULL", "On PostgreSQL < 12 this scans the table while holding a lock; schedule a low-traffic window.",
                           f"ALTER TABLE {t} ALTER COLUMN {qi(col)} SET NOT NULL;", order=5))
    safe = [f"ALTER TABLE {t} ADD CONSTRAINT {cn} CHECK ({qi(col)} IS NOT NULL) NOT VALID;"]
    return Recommendation(summary=f"Validate and backfill NULLs in {table}.{col} before enforcing NOT NULL.", steps=steps, safer_sql=safe,
                          rollback_notes=["SET NOT NULL is reversible (DROP NOT NULL); backfilled values remain."])


def add_required_column(ctx: RiskContext, schema: str, table: str, col: str, typ: str, pg_major: int) -> Recommendation:
    t = qt(schema, table)
    add = f"ALTER TABLE {t} ADD COLUMN {qi(col)} {typ};"
    steps = [
        _step("EXPAND", "Add the column as nullable (or with a constant default)",
              "Nullable without default is catalog-only. A constant default is also rewrite-free on PostgreSQL 11+." if pg_major >= 11
              else "Before PostgreSQL 11 any default rewrites the table; add nullable first.", add, order=1),
        _step("APPLICATION COMPATIBILITY", "Deploy code that always supplies the value on insert", "Older application versions that omit the column will fail "
              "against a NOT NULL column with no default.", order=2),
        _step("BACKFILL", "Backfill existing rows in batches", "Idempotent batches by primary key.",
              f"UPDATE {t} SET {qi(col)} = <value> WHERE {qi(col)} IS NULL;", order=3),
        _step("CONTRACT", "Enforce NOT NULL using the NOT VALID CHECK pattern",
              "See the SET NOT NULL recommendation.", f"ALTER TABLE {t} ALTER COLUMN {qi(col)} SET NOT NULL;", deferred=True, order=4),
    ]
    return Recommendation(summary=f"Add {table}.{col} in stages instead of declaring it NOT NULL without a default.", steps=steps, safer_sql=[add],
                          rollback_notes=["Dropping the added column rolls the expand step back; no pre-existing data is lost."])


def add_foreign_key(ctx: RiskContext, schema: str, table: str, name: str, cols: list[str], ref: str, ref_cols: list[str]) -> Recommendation:
    t = qt(schema, table)
    cl, rl = ", ".join(map(qi, cols)), ", ".join(map(qi, ref_cols))
    add = f"ALTER TABLE {t} ADD CONSTRAINT {qi(name)} FOREIGN KEY ({cl}) REFERENCES {ref} ({rl}) NOT VALID;"
    steps = [
        _step("VERIFICATION", "Find orphan rows", f"SELECT count(*) FROM {t} c LEFT JOIN {ref} p ON "
              + " AND ".join(f"c.{qi(a)} = p.{qi(b)}" for a, b in zip(cols, ref_cols)) + f" WHERE p.{qi(ref_cols[0])} IS NULL AND c.{qi(cols[0])} IS NOT NULL;", order=1),
        _step("BACKFILL", "Repair or remove orphans deliberately", "Decide per case: null out, re-parent, or archive.", order=2),
        _step("EXPAND", "Add the constraint NOT VALID (new rows are checked immediately)", "Short lock; existing rows are not checked yet.", add, order=3),
        _step("VERIFICATION", "VALIDATE CONSTRAINT", "Checks existing rows with a weaker lock.", f"ALTER TABLE {t} VALIDATE CONSTRAINT {qi(name)};", order=4),
    ]
    return Recommendation(summary=f"Add the foreign key {name} with NOT VALID, then validate.", steps=steps, safer_sql=[add],
                          rollback_notes=["Dropping the constraint reverses the change."])


def add_check(ctx: RiskContext, schema: str, table: str, name: str, expr: str) -> Recommendation:
    t = qt(schema, table)
    add = f"ALTER TABLE {t} ADD CONSTRAINT {qi(name)} CHECK ({expr}) NOT VALID;"
    return Recommendation(summary=f"Add {name} as NOT VALID, repair offending rows, then validate.",
                          steps=[_step("VERIFICATION", "Find violating rows", f"SELECT count(*) FROM {t} WHERE NOT ({expr});", order=1),
                                 _step("EXPAND", "Add NOT VALID", "New writes are checked; existing rows are not.", add, order=2),
                                 _step("VERIFICATION", "Validate", "", f"ALTER TABLE {t} VALIDATE CONSTRAINT {qi(name)};", order=3)],
                          safer_sql=[add], rollback_notes=["DROP CONSTRAINT reverses it."])


def add_unique(ctx: RiskContext, schema: str, table: str, name: str, cols: list[str]) -> Recommendation:
    t = qt(schema, table)
    cl = ", ".join(map(qi, cols))
    ix = f"CREATE UNIQUE INDEX CONCURRENTLY {qi(name + '_idx')} ON {t} ({cl});"
    return Recommendation(summary="Find duplicates first; build the unique index concurrently, then attach it as a constraint.",
                          steps=[_step("VERIFICATION", "Find duplicates", f"SELECT {cl}, count(*) FROM {t} GROUP BY {cl} HAVING count(*) > 1;", order=1),
                                 _step("BACKFILL", "Resolve duplicates deliberately", "Merge/rename/delete with business input.", order=2),
                                 _step("EXPAND", "Build the index without blocking writes (outside a transaction)", "", ix, order=3),
                                 _step("CONTRACT", "Attach as a constraint (fast, reuses the index)", "",
                                       f"ALTER TABLE {t} ADD CONSTRAINT {qi(name)} UNIQUE USING INDEX {qi(name + '_idx')};", order=4)],
                          safer_sql=[ix], rollback_notes=["Dropping the constraint/index reverses it."])


def create_index_concurrently(ctx: RiskContext, schema: str, table: str, name: str, cols: list[str], unique: bool) -> Recommendation:
    t = qt(schema, table)
    sql = f"CREATE {'UNIQUE ' if unique else ''}INDEX CONCURRENTLY {qi(name)} ON {t} ({', '.join(map(qi, cols))});"
    return Recommendation(summary="Use CREATE INDEX CONCURRENTLY for tables that take writes.",
                          steps=[_step("EXPAND", "Create the index concurrently (cannot run inside a transaction block)",
                                       "Check pg_index.indisvalid afterwards; drop and retry if it is INVALID.", sql, order=1)],
                          safer_sql=[sql], rollback_notes=["DROP INDEX CONCURRENTLY reverses it."])


def enum_change(ctx: RiskContext, name: str, removed: bool) -> Recommendation:
    if removed:
        return Recommendation(summary="PostgreSQL cannot remove enum values in place; migrate columns to a new type deliberately.",
                              steps=[_step("EXPAND", "Create the new enum type", "", f"CREATE TYPE {qi(name + '_v2')} AS ENUM (...);", order=1),
                                     _step("BACKFILL", "Move columns using a USING cast, in a controlled window", "Rewrites the table; verify no rows hold removed values.", order=2),
                                     _step("CONTRACT", "Drop the old type after nothing references it", "", f"-- DEFERRED: DROP TYPE {qi(name)};", deferred=True, order=3)],
                              rollback_notes=["Rows that held removed values cannot be converted back."])
    return Recommendation(summary="Deploy application code that understands the new value before (or together with) the migration; older code may fail on unknown values.",
                          steps=[_step("APPLICATION COMPATIBILITY", "Update enum declarations and exhaustive switches/validators", "", order=1)])
