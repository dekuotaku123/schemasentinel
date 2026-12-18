"""Agent-level evidence validation and report-reference validation (the second, independent gate).

The risk engine already validates evidence for rule findings.  Findings added later by the sandbox merge, and everything the language
model writes, pass through here before anything is saved or shown.
"""

from __future__ import annotations

import re

from app.agents.state import AgentState
from app.risk.evidence import EvidenceValidator
from app.risk.models import Finding, Severity

VERIFIED_STATUSES = {"STATICALLY_DETERMINED", "EXECUTION_VERIFIED", "SYNTHETIC_DATA_VERIFIED", "DATA_VERIFIED"}
_FILE_LINE = re.compile(r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]+\.(?:py|sql|ini|toml|cfg)):(\d+)")
_FINDING_ID = re.compile(r"\bF-SS-R\d{3}-[0-9a-f]{10}\b")
_SAFE_CLAIM = re.compile(r"\b(safe to (?:deploy|apply|run|merge|ship)|completely safe|no (?:risk|risks|issues) (?:found|detected)|zero risk)\b", re.IGNORECASE)


def validate_findings(state: AgentState) -> tuple[list[Finding], list[dict]]:
    """Re-check every reference of every finding.  Returns (kept, discarded) and records removals in state.validation_log."""
    rep = state.risk_report
    if rep is None:
        return [], []
    v = EvidenceValidator(state.risk_context)
    sandbox_ran = state.compatibility_results is not None
    kept: list[Finding] = []
    discarded: list[dict] = []
    for f in rep.findings:
        good, bad = [], []
        for e in f.evidence:
            if e.type == "DATABASE_EXECUTION":
                ok, why = (sandbox_ran, "sandbox result recorded" if sandbox_ran else "no sandbox execution happened in this analysis")
            elif e.type == "COMPATIBILITY_TEST" and not e.reference.startswith("sandbox:"):
                lines = v._code_lines(e.reference)
                if lines is None:
                    ok, why = False, f"file {e.reference!r} is not part of the analysed repository"
                elif e.line is None or not (1 <= e.line <= len(lines)):
                    ok, why = False, f"line {e.line} is outside {e.reference}"
                else:
                    ok, why = True, "location exists"
            else:
                ok, why = v.check(e)
            (good if ok else bad).append(e if ok else f"{e.type} {e.reference}:{e.line}: {why}")
        ac_bad = []
        good_code = []
        for c in f.affected_code:
            lines = v._code_lines(c.file)
            if lines is None or not (1 <= c.line <= len(lines)):
                ac_bad.append(f"{c.file}:{c.line}")
            else:
                good_code.append(c)
        if ac_bad:
            f.affected_code = good_code
            f.finalize()
        if f.migration_file and f.migration_file not in {m.filename for m in state.parsed_statements}:
            bad.append(f"migration file {f.migration_file!r} unknown")
        f.evidence = good  # type: ignore[assignment]
        if bad or ac_bad:
            state.validation_log.append({"finding_id": f.finding_id, "removed_evidence": bad, "removed_code_references": ac_bad})
            f.unverified_conditions.append(f"{len(bad) + len(ac_bad)} reference(s) failed agent-level validation and were removed")
        if not good:
            discarded.append({"finding_id": f.finding_id, "rule_id": f.rule_id, "reason": "no valid evidence remained after agent validation",
                              "failures": bad[:5]})
            continue
        kept.append(f)
    return kept, discarded


def classify(findings: list[Finding]) -> tuple[list[Finding], list[Finding]]:
    verified, unresolved = [], []
    for f in findings:
        (verified if f.verification_status in VERIFIED_STATUSES and f.severity != Severity.UNVERIFIED else unresolved).append(f)
    return verified, unresolved


def validate_narrative(text: str, state: AgentState, *, allowed_ids: set[str], overall: Severity, blocked_or_failed: bool) -> list[str]:
    """Problems found in a model-written text.  An empty list means every reference checks out.

    Checks: finding ids exist, `file:line` references point at real analysed files/lines, and the text does not claim safety
    when deterministic results say otherwise (heuristic phrase check; documented in LIMITATIONS).
    """
    problems: list[str] = []
    for fid in _FINDING_ID.findall(text):
        if fid not in allowed_ids:
            problems.append(f"unknown finding id {fid}")
    known_files = {m.filename: len(m.content.splitlines()) for m in state.migration_files}
    repo_v = EvidenceValidator(state.risk_context) if state.risk_context is not None else None
    for path, line in _FILE_LINE.findall(text):
        n = int(line)
        base = path.split("/")[-1]
        if path in known_files or base in known_files:
            total = known_files.get(path) or known_files.get(base) or 0
            if not (1 <= n <= max(total, 1)):
                problems.append(f"line {n} outside {path}")
            continue
        lines = repo_v._code_lines(path) if repo_v else None
        if lines is None:
            problems.append(f"file {path} is not part of the analysis")
        elif not (1 <= n <= len(lines)):
            problems.append(f"line {n} outside {path}")
    if _SAFE_CLAIM.search(text) and (overall.rank >= Severity.MEDIUM.rank or blocked_or_failed or overall == Severity.UNVERIFIED):
        problems.append("text claims the migration is safe, contradicting the deterministic result")
    return problems
