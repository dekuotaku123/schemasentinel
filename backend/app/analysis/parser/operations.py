"""Normalized schema operations and parsed-statement records."""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from app.analysis.schema.model import ColumnModel, ConstraintModel, IndexModel, TableModel


class OpType(str, Enum):
    CREATE_TABLE = "CREATE_TABLE"
    DROP_TABLE = "DROP_TABLE"
    TRUNCATE_TABLE = "TRUNCATE_TABLE"
    RENAME_TABLE = "RENAME_TABLE"
    ADD_COLUMN = "ADD_COLUMN"
    DROP_COLUMN = "DROP_COLUMN"
    RENAME_COLUMN = "RENAME_COLUMN"
    ALTER_COLUMN_TYPE = "ALTER_COLUMN_TYPE"
    SET_NOT_NULL = "SET_NOT_NULL"
    DROP_NOT_NULL = "DROP_NOT_NULL"
    SET_DEFAULT = "SET_DEFAULT"
    DROP_DEFAULT = "DROP_DEFAULT"
    ADD_CONSTRAINT = "ADD_CONSTRAINT"
    DROP_CONSTRAINT = "DROP_CONSTRAINT"
    VALIDATE_CONSTRAINT = "VALIDATE_CONSTRAINT"
    CREATE_INDEX = "CREATE_INDEX"
    DROP_INDEX = "DROP_INDEX"
    RENAME_INDEX = "RENAME_INDEX"
    CREATE_ENUM = "CREATE_ENUM"
    DROP_ENUM = "DROP_ENUM"
    ALTER_ENUM_ADD_VALUE = "ALTER_ENUM_ADD_VALUE"
    ALTER_ENUM_RENAME_VALUE = "ALTER_ENUM_RENAME_VALUE"
    CREATE_SEQUENCE = "CREATE_SEQUENCE"
    DROP_SEQUENCE = "DROP_SEQUENCE"
    CREATE_VIEW = "CREATE_VIEW"
    DROP_VIEW = "DROP_VIEW"
    DATA_INSERT = "DATA_INSERT"
    DATA_UPDATE = "DATA_UPDATE"
    DATA_DELETE = "DATA_DELETE"
    DATA_MERGE = "DATA_MERGE"
    COMMENT = "COMMENT"
    TRANSACTION = "TRANSACTION"
    SESSION_SETTING = "SESSION_SETTING"
    UNSUPPORTED = "UNSUPPORTED"


class SchemaOperation(BaseModel):
    """One normalized effect of a statement. A statement may yield several."""

    op: OpType
    schema_name: str | None = None
    table: str | None = None
    column: str | None = None
    new_name: str | None = None
    column_def: ColumnModel | None = None
    new_type: str | None = None
    using: str | None = None
    default: str | None = None
    constraint: ConstraintModel | None = None
    constraint_name: str | None = None
    index: IndexModel | None = None
    table_def: TableModel | None = None
    tables: list[str] = Field(default_factory=list)  # qualified names (drop/truncate)
    enum_name: str | None = None
    enum_values: list[str] = Field(default_factory=list)
    enum_value: str | None = None
    enum_position: tuple[Literal["BEFORE", "AFTER"], str] | None = None
    view_query: str | None = None
    view_tables: list[str] = Field(default_factory=list)
    view_columns: list[str] = Field(default_factory=list)  # "table.col" best effort
    sequence_owned_by: str | None = None
    concurrently: bool = False
    if_exists: bool = False
    if_not_exists: bool = False
    cascade: bool = False
    not_valid: bool = False
    has_where: bool | None = None
    columns_written: list[str] = Field(default_factory=list)
    only_fills_nulls: bool = False  # UPDATE whose WHERE is a conjunction of `col IS NULL` covering every written column
    detail: str | None = None  # human readable note, e.g. why unsupported


SupportLevel = Literal["SUPPORTED", "PARTIAL", "UNSUPPORTED", "PARSE_ERROR"]


class ParsedStatement(BaseModel):
    index: int  # global ordinal within the analysis' migration sequence
    ordinal_in_file: int
    migration_file: str
    migration_id: str | None = None
    sql: str  # statement text exactly as it appears in the source (comments excluded)
    kind: str  # e.g. ALTER_TABLE, CREATE_TABLE, UNSUPPORTED
    support: SupportLevel
    line_start: int
    line_end: int
    offset_start: int = 0
    offset_end: int = 0
    synthesized_from: str | None = None  # python source text for Alembic-derived statements
    tables: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)  # "schema.table.column"
    operations: list[SchemaOperation] = Field(default_factory=list)
    comments: list[str] = Field(default_factory=list)  # kept as DATA only; never forwarded to an LLM
    error: str | None = None
    unsupported_reason: str | None = None
    unresolved: bool = False  # dynamically generated, could not be statically resolved


class ParsedMigration(BaseModel):
    filename: str
    identifier: str
    parent_identifier: str | None = None
    kind: Literal["sql", "alembic"] = "sql"
    sha256: str | None = None
    statements: list[ParsedStatement] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    metadata_explicit: bool = False  # identifier/parent came from file content, not filename/order
    parent_inferred: bool = False  # parent was inferred from the provided order
    merge_parents: list[str] = Field(default_factory=list)  # additional parents (alembic merge revisions)
    unresolved_operations: list[str] = Field(default_factory=list)

    @property
    def statement_count(self) -> int:
        return len(self.statements)

    @property
    def affected_tables(self) -> list[str]:
        seen: dict[str, None] = {}
        for s in self.statements:
            for t in s.tables:
                seen.setdefault(t, None)
        return list(seen)
