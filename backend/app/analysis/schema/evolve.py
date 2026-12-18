"""Apply an ordered migration sequence to a baseline schema (static simulation)."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.analysis.parser.operations import ParsedMigration
from app.analysis.parser.sql_parser import parse_sql_text
from app.analysis.schema.builder import SchemaBuilder
from app.analysis.schema.changes import ApplyIssue, SchemaChange
from app.analysis.schema.model import SchemaModel


@dataclass
class EvolutionResult:
    baseline: SchemaModel
    proposed: SchemaModel
    changes: list[SchemaChange] = field(default_factory=list)
    issues: list[ApplyIssue] = field(default_factory=list)
    states_before: dict[str, SchemaModel] = field(default_factory=dict)  # migration identifier -> state it was applied to


def evolve(baseline: SchemaModel, migrations: list[ParsedMigration]) -> EvolutionResult:
    """Each migration is interpreted against the state left by its predecessor (not the original baseline)."""
    builder = SchemaBuilder(baseline)
    states: dict[str, SchemaModel] = {}
    for m in migrations:
        states[m.identifier] = builder.schema.deep_copy()
        builder.apply_statements(m.statements)
    builder.schema.source = "STATIC_SIMULATION"
    return EvolutionResult(baseline=baseline, proposed=builder.schema, changes=builder.changes, issues=builder.issues,
                           states_before=states)


def schema_from_sql(sql: str, filename: str = "<baseline>") -> tuple[SchemaModel, ParsedMigration, list[ApplyIssue]]:
    """Build a schema from a schema-only SQL file (e.g. ``pg_dump --schema-only``)."""
    pm = parse_sql_text(sql, filename=filename)
    b = SchemaBuilder(None)
    b.apply_statements(pm.statements)
    b.schema.source = "STATIC_SQL"
    return b.schema, pm, b.issues
