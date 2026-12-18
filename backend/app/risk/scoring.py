"""Deterministic numeric risk score.  NOT a failure probability; the qualitative severity is authoritative.

Per finding (0-100)::

    score = clamp( base[severity] + sum(factors), 0, 100 )

    base: CRITICAL 70, HIGH 50, MEDIUM 30, UNVERIFIED 20, LOW 10, INFORMATIONAL 0
    factors (each only when its condition holds):
      +2 per distinct affected source file, capped at +10          (blast radius in code)
      +5 a write path (INSERT/UPDATE/DELETE) is affected
      +5 the operation is irreversible (drop / truncate / narrowing conversion)
      +5 the finding relies on a documented table rewrite / full-table lock
      +3 per unverified condition, capped at +9                    (uncertainty)
      +10 a sandbox run confirmed the incompatibility; -5 a sandbox run confirmed compatibility

Per migration set::

    overall = clamp( max(finding scores) + min(10, number of other findings with score >= 30), 0, 100 )
"""

from __future__ import annotations

from app.risk.models import Finding, ScoreFactor, Severity

BASE = {Severity.CRITICAL: 70, Severity.HIGH: 50, Severity.MEDIUM: 30, Severity.UNVERIFIED: 20, Severity.LOW: 10, Severity.INFORMATIONAL: 0}
IRREVERSIBLE_RULES_WORDS = ("drop", "truncate", "narrowing", "irreversib", "cannot be undone")


def score_finding(f: Finding) -> Finding:
    factors = [ScoreFactor(name="severity base", points=BASE[f.severity], reason=f"{f.severity.value} base score")]
    files = len({c.file for c in f.affected_code})
    if files:
        factors.append(ScoreFactor(name="code blast radius", points=min(10, 2 * files), reason=f"{files} affected file(s)"))
    ops = {(d.snippet or "").lower().split(" ", 1)[0] for d in f.affected_code}
    if ops & {"insert", "update", "delete"}:
        factors.append(ScoreFactor(name="write path", points=5, reason="a write statement is affected"))
    text = f"{f.description} {f.severity_reason}".lower()
    if any(w in text for w in IRREVERSIBLE_RULES_WORDS):
        factors.append(ScoreFactor(name="irreversible", points=5, reason="destructive or lossy operation"))
    if "rewrite" in text or "access exclusive" in text or "blocks writes" in text or "scans the whole table" in text:
        factors.append(ScoreFactor(name="locking/rewrite", points=5, reason="documented rewrite or strong lock"))
    if f.unverified_conditions:
        factors.append(ScoreFactor(name="uncertainty", points=min(9, 3 * len(f.unverified_conditions)), reason=f"{len(f.unverified_conditions)} unverified condition(s)"))
    if f.compatibility_status == "INCOMPATIBLE":
        factors.append(ScoreFactor(name="sandbox: incompatible", points=10, reason="confirmed by execution"))
    elif f.compatibility_status == "COMPATIBLE":
        factors.append(ScoreFactor(name="sandbox: compatible", points=-5, reason="confirmed by execution"))
    f.score_factors = factors
    f.score = max(0, min(100, sum(x.points for x in factors)))
    return f


def overall_score(findings: list[Finding]) -> int:
    if not findings:
        return 0
    scores = sorted((f.score for f in findings), reverse=True)
    extra = sum(1 for s in scores[1:] if s >= 30)
    return max(0, min(100, scores[0] + min(10, extra)))


def overall_severity(findings: list[Finding]) -> Severity:
    """Highest-ranked severity; UNVERIFIED outranks LOW so unknowns are never reported as 'low risk'."""
    if not findings:
        return Severity.INFORMATIONAL
    return max((f.severity for f in findings), key=lambda s: s.rank)
