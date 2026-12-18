"""Records produced by the application-code dependency analysis."""

from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import BaseModel, Field

Operation = Literal["SELECT", "INSERT", "UPDATE", "DELETE", "DDL", "MODEL_DEFINITION", "ORM_ATTRIBUTE", "FOREIGN_KEY", "UNKNOWN"]
QuerySource = Literal["RAW_SQL", "SQLALCHEMY_TEXT", "ORM_QUERY", "ORM_ATTRIBUTE", "ORM_MODEL", "CORE_TABLE", "DYNAMIC_SQL"]
Confidence = Literal["DIRECT", "INFERRED", "UNRESOLVED"]
Resolution = Literal["RESOLVED", "PARTIAL", "UNRESOLVED"]


class ModelColumn(BaseModel):
    attr: str
    column: str  # database column name
    data_type: str | None = None  # canonical PostgreSQL spelling when resolvable
    nullable: bool | None = None
    primary_key: bool = False
    unique: bool = False
    indexed: bool = False
    foreign_key: str | None = None  # "table.column"
    enum_name: str | None = None
    has_default: bool = False
    line: int = 0
    resolved: bool = True


class ModelDef(BaseModel):
    file: str
    class_name: str
    kind: Literal["DECLARATIVE", "CORE_TABLE"] = "DECLARATIVE"
    var_name: str | None = None  # for CORE_TABLE: the module-level variable holding the Table
    table: str | None = None
    schema_name: str = "public"
    line: int = 0
    columns: list[ModelColumn] = Field(default_factory=list)
    relationships: list[dict] = Field(default_factory=list)  # {attr, target, line}
    indexes: list[dict] = Field(default_factory=list)  # {name, columns, unique, line}
    constraints: list[dict] = Field(default_factory=list)  # {kind, columns, ref, line}
    resolved: bool = True
    notes: list[str] = Field(default_factory=list)

    def column_by_attr(self, attr: str) -> ModelColumn | None:
        for c in self.columns:
            if c.attr == attr:
                return c
        return None

    def column_by_name(self, name: str) -> ModelColumn | None:
        for c in self.columns:
            if c.column == name:
                return c
        return None

    @property
    def qtable(self) -> str | None:
        return f"{self.schema_name}.{self.table}" if self.table else None


class CodeDependency(BaseModel):
    dep_id: str = ""
    file: str
    function: str | None = None  # qualified: Class.method / function / <module>
    function_id: str | None = None  # "file::qualname"
    line: int
    end_line: int | None = None
    operation: Operation
    table: str | None = None  # bare table name
    schema_name: str = "public"
    columns: list[str] = Field(default_factory=list)  # database column names ("*" => all columns)
    column_roles: dict[str, list[str]] = Field(default_factory=dict)  # column -> roles (select/where/set/...)
    query_source: QuerySource
    confidence: Confidence
    resolution: Resolution
    snippet: str = ""  # SQL text or code line (bounded)
    star: bool = False  # depends on all columns of the table (SELECT * / positional INSERT / full model load)
    model_class: str | None = None
    notes: list[str] = Field(default_factory=list)
    sql: str | None = None  # complete SQL (raw-SQL dependencies) for compatibility validation
    param_style: str | None = None

    @property
    def qtable(self) -> str | None:
        return f"{self.schema_name}.{self.table}" if self.table else None

    def finalize(self) -> CodeDependency:
        h = hashlib.sha1(f"{self.file}|{self.function}|{self.line}|{self.operation}|{self.table}|{','.join(self.columns)}|"
                         f"{self.query_source}|{self.confidence}".encode()).hexdigest()[:10]
        self.dep_id = f"DEP-{h}"
        return self


class FunctionInfo(BaseModel):
    function_id: str
    file: str
    qualname: str
    line: int
    end_line: int


class CallEdge(BaseModel):
    caller: str
    callee: str
    line: int
    resolution: Literal["CLASS_ATTRIBUTE_TYPE", "SELF_METHOD", "UNIQUE_NAME"]


class ScanSummary(BaseModel):
    root: str
    files_scanned: int = 0
    files_skipped: dict[str, int] = Field(default_factory=dict)  # reason -> count
    skipped_examples: list[str] = Field(default_factory=list)
    truncated: bool = False
    bytes_read: int = 0
    parse_errors: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=lambda: ["python"])


class RepoAnalysis(BaseModel):
    summary: ScanSummary
    models: list[ModelDef] = Field(default_factory=list)
    dependencies: list[CodeDependency] = Field(default_factory=list)
    functions: list[FunctionInfo] = Field(default_factory=list)
    call_edges: list[CallEdge] = Field(default_factory=list)
    code_files: list[dict] = Field(default_factory=list)  # {path, sha256, size, parse_status}

    @property
    def unresolved(self) -> list[CodeDependency]:
        return [d for d in self.dependencies if d.confidence == "UNRESOLVED" or d.resolution == "UNRESOLVED"]
