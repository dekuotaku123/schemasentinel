"""Migration ordering / graph validation.  Migrations are never silently reordered."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.analysis.parser.operations import ParsedMigration


class SequenceIssue(BaseModel):
    code: Literal["DUPLICATE_ID", "MISSING_PARENT", "CYCLE", "ORDER_MISMATCH", "BRANCH", "MISSING_PREDECESSOR_STATE", "MERGE_REVISION"]
    severity: Literal["ERROR", "WARNING", "INFO"]
    message: str
    migration_ids: list[str] = Field(default_factory=list)


class SequenceReport(BaseModel):
    issues: list[SequenceIssue] = Field(default_factory=list)
    provided_order: list[str] = Field(default_factory=list)
    suggested_order: list[str] | None = None  # only shown to the user; never applied
    ok: bool = True


def assign_implicit_parents(migrations: list[ParsedMigration]) -> None:
    """Migrations without explicit parent metadata are chained in the order they were provided."""
    for i, m in enumerate(migrations):
        if m.parent_identifier is None and not m.metadata_explicit and i > 0:
            m.parent_identifier = migrations[i - 1].identifier
            m.parent_inferred = True


def analyze_sequence(migrations: list[ParsedMigration], baseline_revision: str | None = None) -> SequenceReport:
    rep = SequenceReport(provided_order=[m.identifier for m in migrations])
    ids = [m.identifier for m in migrations]
    seen: set[str] = set()
    for i in ids:
        if i in seen:
            rep.issues.append(SequenceIssue(code="DUPLICATE_ID", severity="ERROR",
                                            message=f"migration identifier '{i}' appears more than once", migration_ids=[i]))
        seen.add(i)
    idset = set(ids)
    by_id = {m.identifier: m for m in migrations}
    parent_count: dict[str, list[str]] = {}
    for pos, m in enumerate(migrations):
        parents = ([m.parent_identifier] if m.parent_identifier else []) + list(m.merge_parents)
        if m.merge_parents:
            rep.issues.append(SequenceIssue(code="MERGE_REVISION", severity="INFO",
                                            message=f"'{m.identifier}' is a merge revision with parents {parents}", migration_ids=[m.identifier]))
        for p in parents:
            parent_count.setdefault(p, []).append(m.identifier)
            if p not in idset:
                if pos == 0:
                    if baseline_revision is not None and p != baseline_revision:
                        rep.issues.append(SequenceIssue(
                            code="MISSING_PARENT", severity="ERROR", migration_ids=[m.identifier],
                            message=f"first migration '{m.identifier}' expects predecessor '{p}' but the baseline is at '{baseline_revision}'"))
                    elif baseline_revision is None:
                        rep.issues.append(SequenceIssue(
                            code="MISSING_PREDECESSOR_STATE", severity="WARNING", migration_ids=[m.identifier],
                            message=f"first migration '{m.identifier}' has parent '{p}' which is not part of the analysis; "
                                    "the baseline schema is assumed to represent that revision"))
                else:
                    rep.issues.append(SequenceIssue(code="MISSING_PARENT", severity="ERROR", migration_ids=[m.identifier],
                                                    message=f"migration '{m.identifier}' references missing parent '{p}'"))
    for p, kids in parent_count.items():
        if len(kids) > 1 and p in idset:
            rep.issues.append(SequenceIssue(code="BRANCH", severity="WARNING", migration_ids=kids,
                                            message=f"migrations {kids} share parent '{p}' (branch); order between them is ambiguous"))
    # cycles
    for m in migrations:
        chain, cur = [], m.identifier
        visited: set[str] = set()
        while cur in by_id and cur not in visited:
            visited.add(cur)
            chain.append(cur)
            nxt = by_id[cur].parent_identifier
            if nxt is None:
                break
            cur = nxt
        if cur in visited and by_id.get(cur) and by_id[cur].parent_identifier is not None and cur in chain:
            cyc = chain[chain.index(cur):]
            if not any(i.code == "CYCLE" and set(i.migration_ids) == set(cyc) for i in rep.issues):
                rep.issues.append(SequenceIssue(code="CYCLE", severity="ERROR", migration_ids=cyc,
                                                message=f"circular migration dependency: {' -> '.join(cyc + [cyc[0]])}"))
    # ordering: parent must precede child
    pos = {i: n for n, i in enumerate(ids)}
    for m in migrations:
        for p in ([m.parent_identifier] if m.parent_identifier else []) + list(m.merge_parents):
            if p in pos and pos[p] > pos[m.identifier]:
                rep.issues.append(SequenceIssue(code="ORDER_MISMATCH", severity="ERROR", migration_ids=[p, m.identifier],
                                                message=f"'{m.identifier}' is listed before its parent '{p}' (migrations are applied in the "
                                                        "order provided and are not reordered automatically)"))
    if any(i.code == "ORDER_MISMATCH" for i in rep.issues) and not any(i.code in ("CYCLE", "DUPLICATE_ID") for i in rep.issues):
        rep.suggested_order = _toposort(migrations)
    rep.ok = not any(i.severity == "ERROR" for i in rep.issues)
    return rep


def _toposort(migrations: list[ParsedMigration]) -> list[str]:
    ids = [m.identifier for m in migrations]
    remaining = {m.identifier: m for m in migrations}
    out: list[str] = []
    while remaining:
        progressed = False
        for i in ids:
            m = remaining.get(i)
            if m is None:
                continue
            ps = ([m.parent_identifier] if m.parent_identifier else []) + list(m.merge_parents)
            if all(p not in remaining for p in ps):
                out.append(i)
                del remaining[i]
                progressed = True
        if not progressed:
            break
    return out
