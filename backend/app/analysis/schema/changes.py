"""Structured schema change records."""

from __future__ import annotations

import hashlib
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class ChangeType(str, Enum):
    ADD_TABLE = "ADD_TABLE"
    DROP_TABLE = "DROP_TABLE"
    RENAME_TABLE = "RENAME_TABLE"
    TRUNCATE_TABLE = "TRUNCATE_TABLE"
    ADD_COLUMN = "ADD_COLUMN"
    DROP_COLUMN = "DROP_COLUMN"
    RENAME_COLUMN = "RENAME_COLUMN"
    POSSIBLE_RENAME_COLUMN = "POSSIBLE_RENAME_COLUMN"
    ALTER_COLUMN_TYPE = "ALTER_COLUMN_TYPE"
    SET_NOT_NULL = "SET_NOT_NULL"
    DROP_NOT_NULL = "DROP_NOT_NULL"
    SET_DEFAULT = "SET_DEFAULT"
    DROP_DEFAULT = "DROP_DEFAULT"
    ADD_CONSTRAINT = "ADD_CONSTRAINT"
    DROP_CONSTRAINT = "DROP_CONSTRAINT"
    VALIDATE_CONSTRAINT = "VALIDATE_CONSTRAINT"
    ADD_INDEX = "ADD_INDEX"
    DROP_INDEX = "DROP_INDEX"
    RENAME_INDEX = "RENAME_INDEX"
    ADD_ENUM = "ADD_ENUM"
    DROP_ENUM = "DROP_ENUM"
    ENUM_ADD_VALUE = "ENUM_ADD_VALUE"
    ENUM_RENAME_VALUE = "ENUM_RENAME_VALUE"
    ENUM_REMOVE_VALUE = "ENUM_REMOVE_VALUE"
    ADD_VIEW = "ADD_VIEW"
    DROP_VIEW = "DROP_VIEW"
    ADD_SEQUENCE = "ADD_SEQUENCE"
    DROP_SEQUENCE = "DROP_SEQUENCE"
    DATA_INSERT = "DATA_INSERT"
    DATA_UPDATE = "DATA_UPDATE"
    DATA_DELETE = "DATA_DELETE"
    DATA_MERGE = "DATA_MERGE"


class SchemaChange(BaseModel):
    change_id: str = ""
    change_type: ChangeType
    schema_name: str = "public"
    table: str | None = None  # bare table name
    column: str | None = None
    object_id: str  # stable identifier of the primary affected object
    before: dict | None = None
    after: dict | None = None
    source: Literal["STATEMENT", "SNAPSHOT_DIFF"] = "STATEMENT"
    confidence: Literal["EXACT", "POSSIBLE"] = "EXACT"
    statement_index: int | None = None
    migration_file: str | None = None
    migration_id: str | None = None
    line_start: int | None = None
    detail: dict = Field(default_factory=dict)

    @property
    def table_qname(self) -> str | None:
        return f"{self.schema_name}.{self.table}" if self.table else None

    def finalize(self) -> SchemaChange:
        if not self.change_id:
            h = hashlib.sha1(
                f"{self.change_type.value}|{self.object_id}|{self.statement_index}|{self.source}|{self.after}".encode()
            ).hexdigest()[:10]
            self.change_id = f"CH-{h}"
        return self


class ApplyIssue(BaseModel):
    """A problem encountered while simulating a statement against the preceding schema state."""

    code: str  # TABLE_NOT_FOUND, COLUMN_NOT_FOUND, TABLE_EXISTS, DEPENDENCY_BLOCKS, ...
    level: Literal["ERROR", "WARNING"] = "ERROR"
    message: str
    statement_index: int | None = None
    migration_file: str | None = None
    line_start: int | None = None
    object_id: str | None = None
