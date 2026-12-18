"""Shared, read-only inputs handed to every risk rule."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.analysis.dependencies.graph import ImpactedFunction, impacted_functions
from app.analysis.dependencies.models import CodeDependency, ModelDef, RepoAnalysis
from app.analysis.parser.operations import ParsedMigration, ParsedStatement
from app.analysis.parser.sequence import SequenceReport
from app.analysis.schema.changes import ApplyIssue, SchemaChange
from app.analysis.schema.model import DEFAULT_SCHEMA, SchemaModel
from app.risk.models import AffectedCode, Evidence
from app.risk.pg_behavior import DEFAULT_PG_MAJOR

WRITE_OPS = {"INSERT", "UPDATE", "DELETE"}
MAX_SNIPPET = 300


@dataclass
class Usage:
    """How application code uses a table or a column (static analysis only)."""

    refs: list[CodeDependency] = field(default_factory=list)  # queries / ORM accesses (not model definitions)
    model_defs: list[CodeDependency] = field(default_factory=list)  # ORM/Core declarations of the object
    table_wide: list[CodeDependency] = field(default_factory=list)  # SELECT * / entity loads / positional inserts on the table
    possible: list[CodeDependency] = field(default_factory=list)  # UNRESOLVED / PARTIAL deps that might touch the object
    models: list[ModelDef] = field(default_factory=list)

    @property
    def all_direct(self) -> list[CodeDependency]:
        seen: dict[str, CodeDependency] = {}
        for d in [*self.refs, *self.table_wide, *self.model_defs]:
            seen[d.dep_id] = d
        return list(seen.values())

    @property
    def writes(self) -> list[CodeDependency]:
        return [d for d in [*self.refs, *self.table_wide] if d.operation in WRITE_OPS]

    @property
    def files(self) -> set[str]:
        return {d.file for d in self.all_direct}

    @property
    def functions(self) -> set[str]:
        return {d.function_id for d in [*self.refs, *self.table_wide] if d.function_id}

    @property
    def any(self) -> bool:
        return bool(self.refs or self.model_defs or self.table_wide)


@dataclass
class RiskContext:
    changes: list[SchemaChange]
    baseline: SchemaModel
    proposed: SchemaModel
    migrations: list[ParsedMigration] = field(default_factory=list)
    issues: list[ApplyIssue] = field(default_factory=list)
    sequence: SequenceReport | None = None
    repo: RepoAnalysis | None = None
    pg_major: int = DEFAULT_PG_MAJOR
    pg_version_known: bool = False
    # facts established by executing against a real database / synthetic data: key -> value.
    # keys: "null_count:<schema.table>.<col>", "row_count:<schema.table>", "orphan_count:<constraint_id>", "duplicate_count:<constraint_id>"
    data_facts: dict[str, Any] = field(default_factory=dict)
    data_available: bool = False
    options: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._stmt_index: dict[tuple[str, int], ParsedStatement] = {}
        for m in self.migrations:
            for s in m.statements:
                self._stmt_index[(s.migration_file, s.index)] = s
        self._impact_cache: dict[tuple, list[ImpactedFunction]] = {}

    # ------------------------------------------------------------------ statements / evidence
    def statement_for(self, change: SchemaChange) -> ParsedStatement | None:
        if change.migration_file is None or change.statement_index is None:
            return None
        return self._stmt_index.get((change.migration_file, change.statement_index))

    def sql_evidence(self, change: SchemaChange, detail: str = "") -> Evidence | None:
        st = self.statement_for(change)
        if st is None:
            return None
        return Evidence(type="SQL_STATEMENT", reference=st.migration_file, line=st.line_start,
                        statement=" ".join(st.sql.split())[:MAX_SNIPPET * 2], schema_object=change.object_id,
                        detail=detail or f"{change.change_type.value} in migration {st.migration_id or st.migration_file}")

    def schema_evidence(self, obj: str, where: str, detail: str) -> Evidence:
        return Evidence(type="SCHEMA_OBJECT", reference=where, schema_object=obj, detail=detail, statement=None)

    @property
    def data_provenance(self) -> str:
        return str(self.options.get("data_provenance", "USER_PROVIDED"))  # SYNTHETIC | USER_PROVIDED

    @property
    def data_status(self) -> str:
        """Verification status for conclusions drawn from ``data_facts`` (synthetic fixtures are never presented as production data)."""
        return "SYNTHETIC_DATA_VERIFIED" if self.data_provenance == "SYNTHETIC" else "DATA_VERIFIED"

    @property
    def data_source(self) -> str:
        return ("synthetic fixture data (NOT production data)" if self.data_provenance == "SYNTHETIC"
                else "user-provided baseline data")

    def fact(self, key: str) -> Any | None:
        return self.data_facts.get(key)

    # ------------------------------------------------------------------ dependency lookups
    @property
    def has_repo(self) -> bool:
        return self.repo is not None

    def _deps(self) -> list[CodeDependency]:
        return self.repo.dependencies if self.repo else []

    @staticmethod
    def _same_table(d: CodeDependency, schema: str, table: str) -> bool:
        return d.table == table and (d.schema_name or DEFAULT_SCHEMA) == (schema or DEFAULT_SCHEMA)

    def usage_of_table(self, schema: str, table: str) -> Usage:
        u = Usage()
        for d in self._deps():
            if d.operation == "FOREIGN_KEY":
                continue
            if self._same_table(d, schema, table):
                if d.operation == "MODEL_DEFINITION":
                    u.model_defs.append(d)
                elif d.confidence == "UNRESOLVED" or d.resolution == "UNRESOLVED":
                    u.possible.append(d)
                else:
                    u.refs.append(d)
                    if d.star:
                        u.table_wide.append(d)
                    if d.resolution == "PARTIAL":
                        u.possible.append(d)
            elif d.table is None and (d.confidence == "UNRESOLVED" or d.resolution == "UNRESOLVED") and d.operation != "MODEL_DEFINITION":
                u.possible.append(d)
        if self.repo:
            u.models = [m for m in self.repo.models if m.table == table and (m.schema_name or DEFAULT_SCHEMA) == (schema or DEFAULT_SCHEMA)]
        return u

    def usage_of_column(self, schema: str, table: str, column: str) -> Usage:
        t = self.usage_of_table(schema, table)
        u = Usage(models=t.models)
        for d in t.refs:
            if column in d.columns:
                u.refs.append(d)
        for d in t.model_defs:
            if column in d.columns:
                u.model_defs.append(d)
        u.table_wide = [d for d in t.table_wide if column not in d.columns]  # star deps that implicitly include the column
        u.possible = list(t.possible)
        return u

    def fk_dependents(self, schema: str, table: str, column: str | None = None) -> list[tuple[str, Any]]:
        """Foreign keys in the baseline schema that reference this table (optionally a column)."""
        out = []
        for t in self.baseline.tables.values():
            for k in t.foreign_keys():
                if k.ref_table == table and (k.ref_schema or DEFAULT_SCHEMA) == schema and (column is None or column in k.ref_columns):
                    out.append((t.qname, k))
        return out

    # ------------------------------------------------------------------ evidence / affected code builders
    def impact(self, deps: list[CodeDependency]) -> dict[str, ImpactedFunction]:
        if not self.repo or not deps:
            return {}
        key = tuple(sorted(d.dep_id for d in deps))
        if key not in self._impact_cache:
            self._impact_cache[key] = impacted_functions(self.repo, deps)
        return {i.function_id: i for i in self._impact_cache[key]}

    def affected_code(self, deps: list[CodeDependency], limit: int = 40) -> list[AffectedCode]:
        imp = self.impact(deps)
        callers_by_fid: dict[str, list[str]] = {}
        # transitive callers per direct function: any impacted function whose call path passes through it
        for i in imp.values():
            if i.distance > 0:
                for f in i.via[:-1]:
                    callers_by_fid.setdefault(f, []).append(i.qualname)
        out: list[AffectedCode] = []
        for d in sorted(deps, key=lambda x: (x.file, x.line, x.dep_id))[:limit]:
            out.append(AffectedCode(file=d.file, line=d.line, function=d.function, function_id=d.function_id, dependency_id=d.dep_id,
                                    query_source=d.query_source, confidence=d.confidence, snippet=d.snippet[:MAX_SNIPPET],
                                    transitive_callers=sorted(set(callers_by_fid.get(d.function_id or "", [])))[:10]))
        return out

    def code_evidence(self, deps: list[CodeDependency], schema_object: str, limit: int = 25) -> list[Evidence]:
        out = []
        for d in sorted(deps, key=lambda x: (x.file, x.line))[:limit]:
            out.append(Evidence(type="CODE_REFERENCE", reference=d.file, line=d.line, statement=d.snippet[:MAX_SNIPPET],
                                schema_object=schema_object,
                                detail=f"{d.operation} via {d.query_source} in {d.function or '<module>'} ({d.confidence})"))
        return out
