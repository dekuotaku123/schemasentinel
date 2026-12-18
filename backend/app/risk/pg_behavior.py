"""Documented PostgreSQL behaviour used by the risk rules.

Each entry cites the PostgreSQL documentation page it is based on and carries the
minimum major version for which the statement holds.  Where behaviour depends on
something we cannot determine statically (row counts, existing data), the helper
returns ``UNKNOWN`` rather than guessing.  Claims are deliberately conservative:
"may" language is used wherever PostgreSQL's behaviour depends on version, data,
or configuration.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.analysis.parser.types import classify_type_change

Certainty = Literal["DOCUMENTED", "DEPENDS", "UNKNOWN"]

DEFAULT_PG_MAJOR = 16

DOC_ALTER_TABLE = "https://www.postgresql.org/docs/current/sql-altertable.html"
DOC_CREATE_INDEX = "https://www.postgresql.org/docs/current/sql-createindex.html"
DOC_EXPLICIT_LOCKING = "https://www.postgresql.org/docs/current/explicit-locking.html"
DOC_ALTER_TYPE = "https://www.postgresql.org/docs/current/sql-altertype.html"

# Functions whose result is not constant (a column default that calls one forces a table rewrite on ADD COLUMN).
VOLATILE_DEFAULT_FUNCTIONS = ("random(", "gen_random_uuid(", "uuid_generate_v4(", "nextval(", "clock_timestamp(", "timeofday(",
                              "uuid_generate_v1(")
# STABLE (not volatile) functions: evaluated once at ADD COLUMN time, so no rewrite (PG11+).
STABLE_DEFAULT_FUNCTIONS = ("now(", "current_timestamp", "current_date", "current_time", "localtimestamp", "transaction_timestamp(")


@dataclass(frozen=True)
class Behavior:
    statement: str
    certainty: Certainty
    doc: str
    min_version: int = 9


def default_kind(default: str | None) -> Literal["NONE", "CONSTANT", "STABLE", "VOLATILE", "UNKNOWN"]:
    if default is None or default.strip() == "":
        return "NONE"
    d = default.strip().lower()
    if any(f in d for f in VOLATILE_DEFAULT_FUNCTIONS):
        return "VOLATILE"
    if any(f in d for f in STABLE_DEFAULT_FUNCTIONS):
        return "STABLE"
    if "(" in d and not d.startswith("'") and "::" not in d.split("(")[0]:
        return "UNKNOWN"  # arbitrary function call: volatility not known statically
    return "CONSTANT"


def add_column_rewrite(default: str | None, pg_major: int, generated: bool = False, identity: bool = False) -> Behavior:
    if generated:
        return Behavior("ADD COLUMN ... GENERATED ALWAYS AS (...) STORED rewrites the table.", "DOCUMENTED", DOC_ALTER_TABLE, 12)
    if identity:
        return Behavior("ADD COLUMN with an identity column rewrites the table.", "DOCUMENTED", DOC_ALTER_TABLE, 10)
    k = default_kind(default)
    if k == "NONE":
        return Behavior("ADD COLUMN without a default only updates the catalog (no table rewrite).", "DOCUMENTED", DOC_ALTER_TABLE)
    if k == "VOLATILE":
        return Behavior("ADD COLUMN with a volatile default (e.g. random(), gen_random_uuid(), nextval()) rewrites the table.", "DOCUMENTED",
                        DOC_ALTER_TABLE, 11)
    if pg_major >= 11 and k in ("CONSTANT", "STABLE"):
        return Behavior("ADD COLUMN with a non-volatile default does not rewrite the table (the default is stored in the catalog).", "DOCUMENTED",
                        DOC_ALTER_TABLE, 11)
    if pg_major < 11:
        return Behavior("Before PostgreSQL 11, ADD COLUMN with any default rewrites the table.", "DOCUMENTED", DOC_ALTER_TABLE, 9)
    return Behavior("Whether this default expression is volatile cannot be determined statically; a volatile default rewrites the table.",
                    "UNKNOWN", DOC_ALTER_TABLE, 11)


def alter_type_rewrite(old: str, new: str, using: str | None) -> Behavior:
    info = classify_type_change(old, new)
    if info.rewrite == "NO_REWRITE_DOCUMENTED" and not using:
        return Behavior(info.explanation, "DOCUMENTED", DOC_ALTER_TABLE)
    return Behavior("ALTER COLUMN TYPE rewrites the table unless the change is binary-coercible with no length reduction; "
                    "this conversion is not on the documented no-rewrite list" + (" and uses a USING expression" if using else "")
                    + ". The table is locked (ACCESS EXCLUSIVE) while it is rewritten.", "DEPENDS", DOC_ALTER_TABLE)


def set_not_null_scan(has_validated_check_not_null: bool, pg_major: int) -> Behavior:
    if pg_major >= 12 and has_validated_check_not_null:
        return Behavior("SET NOT NULL skips the full-table scan when a validated CHECK (col IS NOT NULL) constraint exists (PostgreSQL 12+).",
                        "DOCUMENTED", DOC_ALTER_TABLE, 12)
    return Behavior("SET NOT NULL scans the whole table to verify no NULLs exist, while holding an ACCESS EXCLUSIVE lock.", "DOCUMENTED",
                    DOC_ALTER_TABLE)


def create_index_lock(concurrently: bool) -> Behavior:
    if concurrently:
        return Behavior("CREATE INDEX CONCURRENTLY does not block concurrent writes, takes longer, cannot run inside a transaction block, and can "
                        "leave an INVALID index if it fails.", "DOCUMENTED", DOC_CREATE_INDEX)
    return Behavior("CREATE INDEX (without CONCURRENTLY) takes a SHARE lock on the table: concurrent writes are blocked until it finishes; "
                    "reads are allowed.", "DOCUMENTED", DOC_CREATE_INDEX)


def add_constraint_validation(kind: str, not_valid: bool) -> Behavior:
    if kind == "FOREIGN KEY":
        if not_valid:
            return Behavior("ADD FOREIGN KEY ... NOT VALID skips checking existing rows; VALIDATE CONSTRAINT later checks them with a weaker lock.",
                            "DOCUMENTED", DOC_ALTER_TABLE, 9)
        return Behavior("ADD FOREIGN KEY validates every existing row while holding SHARE ROW EXCLUSIVE locks on both tables.", "DOCUMENTED",
                        DOC_ALTER_TABLE)
    if kind == "CHECK":
        if not_valid:
            return Behavior("ADD CHECK ... NOT VALID skips checking existing rows; VALIDATE CONSTRAINT checks them later.", "DOCUMENTED", DOC_ALTER_TABLE)
        return Behavior("ADD CHECK scans the table to validate existing rows while holding an ACCESS EXCLUSIVE lock.", "DOCUMENTED", DOC_ALTER_TABLE)
    if kind in ("UNIQUE", "PRIMARY KEY"):
        return Behavior("ADD UNIQUE / PRIMARY KEY builds a unique index over the existing rows (blocking writes while it builds) and fails if "
                        "duplicates exist. NOT VALID is not supported for these constraints.", "DOCUMENTED", DOC_ALTER_TABLE)
    return Behavior("Constraint validation behaviour is not classified.", "UNKNOWN", DOC_ALTER_TABLE)


ENUM_ADD_VALUE = Behavior("ALTER TYPE ... ADD VALUE is additive; before PostgreSQL 12 it cannot run inside a transaction block, and a newly added "
                          "value cannot be used until the transaction that added it has committed.", "DOCUMENTED", DOC_ALTER_TYPE)
DROP_COLUMN_BEHAVIOR = Behavior("DROP COLUMN does not physically rewrite the table (the column is marked dropped) but takes ACCESS EXCLUSIVE "
                                "briefly, and the data is unrecoverable without a backup.", "DOCUMENTED", DOC_ALTER_TABLE)
RENAME_BEHAVIOR = Behavior("RENAME takes a brief ACCESS EXCLUSIVE lock; it is a catalog-only change, but any code using the old name fails immediately.",
                           "DOCUMENTED", DOC_ALTER_TABLE)
