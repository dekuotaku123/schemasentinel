"""Evidence validation: every displayed finding must be traceable to a real source location."""

from __future__ import annotations

from pathlib import Path

from app.risk.context import RiskContext
from app.risk.models import Evidence, Finding


def _norm(s: str) -> str:
    return " ".join(s.split()).lower()


class EvidenceValidator:
    def __init__(self, ctx: RiskContext):
        self.ctx = ctx
        self.mig_text: dict[str, str] = {}
        self.stmts: dict[str, list] = {}
        for m in ctx.migrations:
            self.stmts[m.filename] = m.statements
        self.code_root = Path(ctx.repo.summary.root) if ctx.repo else None
        self._code_cache: dict[str, list[str] | None] = {}

    def _code_lines(self, rel: str) -> list[str] | None:
        if rel not in self._code_cache:
            lines = None
            if self.code_root is not None:
                p = (self.code_root / rel)
                try:
                    if p.resolve().is_relative_to(self.code_root.resolve()) and p.is_file():
                        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    lines = None
            self._code_cache[rel] = lines
        return self._code_cache[rel]

    def check(self, e: Evidence) -> tuple[bool, str]:
        if e.type == "SQL_STATEMENT":
            sts = self.stmts.get(e.reference)
            if sts is None:
                return False, f"migration file {e.reference!r} is not part of this analysis"
            hit = [s for s in sts if s.line_start == e.line]
            if not hit:
                return False, f"no statement starts at {e.reference}:{e.line}"
            if e.statement and _norm(e.statement)[:80] not in _norm(hit[0].sql) and _norm(hit[0].sql)[:80] not in _norm(e.statement):
                return False, "statement text does not match the parsed statement at that line"
            return True, "matches parsed statement"
        if e.type == "CODE_REFERENCE":
            lines = self._code_lines(e.reference)
            if lines is None:
                return False, f"source file {e.reference!r} cannot be read from the analysed repository"
            if e.line is None or not (1 <= e.line <= len(lines)):
                return False, f"line {e.line} is outside {e.reference} ({len(lines)} lines)"
            if e.statement:
                window = _norm(" ".join(lines[max(0, e.line - 12): e.line + 12]))
                probe = _norm(e.statement)[:30]
                if probe and probe not in window:
                    if probe in _norm(" ".join(lines)):
                        return True, "snippet found in the file (defined away from the cited line)"
                    return False, "snippet not found in the cited file"
            return True, "snippet found in source"
        if e.type == "SCHEMA_OBJECT":
            return (bool(e.schema_object), "schema object recorded" if e.schema_object else "missing schema object")
        if e.type == "MIGRATION_HISTORY":
            return (bool(e.reference), "history record")
        # STATIC_ANALYSIS / DATABASE_EXECUTION / COMPATIBILITY_TEST come from the tools that ran; accepted as recorded.
        return True, "recorded by tool"

    def validate(self, findings: list[Finding]) -> tuple[list[Finding], list[dict]]:
        kept, discarded = [], []
        for f in findings:
            good: list[Evidence] = []
            bad: list[str] = []
            for e in f.evidence:
                ok, why = self.check(e)
                if ok:
                    e.verification_result = "VERIFIED" if e.type in ("SQL_STATEMENT", "CODE_REFERENCE") else e.verification_result
                    good.append(e)
                else:
                    e.verification_result = "REFUTED"
                    bad.append(f"{e.type} {e.reference}:{e.line}: {why}")
            f.evidence = good
            if bad:
                f.unverified_conditions.append(f"{len(bad)} evidence item(s) failed validation and were removed")
            has_anchor = any(e.type in ("SQL_STATEMENT", "CODE_REFERENCE", "MIGRATION_HISTORY", "STATIC_ANALYSIS", "SCHEMA_OBJECT") for e in good)
            if not has_anchor:
                discarded.append({"finding_id": f.finding_id, "rule_id": f.rule_id, "reason": "no valid evidence remained", "failures": bad})
                continue
            kept.append(f)
        return kept, discarded
