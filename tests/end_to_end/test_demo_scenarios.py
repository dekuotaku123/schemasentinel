"""Ten demonstration scenarios, run end to end (agent -> parser -> dependency analysis -> risk engine -> disposable PostgreSQL -> report) and
compared with the independent ground truth in `expected/scenarios.json`.

The expectations were written from the semantics of each migration and the demo code; the agent never reads them (see test_ground_truth_is_isolated).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.agents import AgentConfig, AgentRunner
from app.risk.models import Severity

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "demo-repository"
EXPECTED = json.loads((Path(__file__).parent / "expected" / "scenarios.json").read_text())
SCENARIOS = sorted(EXPECTED["scenarios"])
RANK = {s.value: s.rank for s in Severity}

pytestmark = pytest.mark.e2e


def load_files(name: str) -> list[dict]:
    d = DEMO / "scenarios" / name
    return [{"filename": f.name, "content": f.read_text()} for f in sorted(d.iterdir()) if f.suffix in (".sql", ".py")]


@pytest.fixture(scope="module")
def results(pg_cluster):
    """One full agent run per scenario (deterministic mode, real PostgreSQL sandbox, synthetic seed data)."""
    base = (DEMO / "schema" / "baseline.sql").read_text()
    seed = (DEMO / "seed" / "synthetic_data.sql").read_text()
    out = {}
    for name in SCENARIOS:
        runner = AgentRunner(AgentConfig(agent_mode="deterministic"), cluster=pg_cluster)
        out[name] = runner.run(migration_files=load_files(name), baseline_sql=base, repository_path=str(DEMO), synthetic_sql=seed,
                               mode="deterministic", baseline_revision="0001_baseline")
    return out


def findings(st):
    return st.verified_findings + st.unresolved_findings


def overall(st) -> str | None:
    return st.risk_report.overall_severity.value if st.risk_report else None


def broken(st) -> tuple[set[str], set[str]]:
    """(functions, files) reported as broken by the executed migration (prepared SQL + ORM + structural checks)."""
    sb = st.compatibility_results
    fns = {q.function.split(".<")[0] for q in sb.queries_introduced if q.function}
    files = {q.file for q in sb.queries_introduced} | {o.file for o in sb.orm_introduced} | {i["file"] for i in sb.structural_introduced}
    return fns, files


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenario_matches_independent_expectations(results, name):
    st, exp = results[name], EXPECTED["scenarios"][name]
    assert st.mode == "deterministic" and st.execution_status in ("COMPLETED", "COMPLETED_WITH_LIMITATIONS"), (st.execution_status, st.errors)
    sb = st.compatibility_results
    assert sb is not None, "the migration must have been executed in the isolated PostgreSQL sandbox"
    assert sb.backend == "local" and sb.cleanup and sb.cleanup.status == "CLEAN"
    assert sb.status == exp["sandbox_status"], (sb.status, [(s.status, s.error) for s in sb.statements])

    # overall severity
    assert overall(st) in [s for s in exp["severity_in"]] or (overall(st) is None and None in exp["severity_in"]), (name, overall(st))

    # rules
    got = {f.rule_id for f in findings(st)}
    assert set(exp["rules"]) <= got, (name, "missing", set(exp["rules"]) - got)
    assert not (set(exp.get("forbidden_rules", [])) & got), (name, "forbidden", set(exp["forbidden_rules"]) & got)
    for rule, cap in exp.get("rule_max_severity", {}).items():
        for f in findings(st):
            if f.rule_id == rule:
                assert f.severity.rank <= RANK[cap], (name, rule, f.severity.value)

    # statement outcomes measured by PostgreSQL itself
    actual = [(s.status, (s.error or {}).get("sqlstate")) for s in sb.statements]
    assert actual == [tuple(x) for x in exp["statements"]], (name, actual)

    # application impact
    fns, files = broken(st)
    for fn in exp["broken_functions"]:
        assert any(f == fn or f.endswith("." + fn) or f.endswith(fn) for f in fns), (name, fn, sorted(fns))
    if "max_broken" in exp:
        assert len(fns) <= exp["max_broken"], (name, sorted(fns))
    for path in exp.get("unbroken_files", []):
        assert not any(f.endswith(path) for f in files), (name, "wrongly reported", path)
    affected = {p for f in findings(st) for p in f.affected_files}
    for path in exp.get("affected_files", []):
        assert any(a.endswith(path) for a in affected), (name, "not linked to a finding", path, sorted(affected))


@pytest.mark.parametrize("name", [n for n in SCENARIOS if EXPECTED["scenarios"][n]["sandbox_status"] == "FAILED"])
def test_failed_runs_are_never_reported_as_clean(results, name):
    """A statement that fails against synthetic data must not produce a compatibility pass, and the report must say what is unproven."""
    st = results[name]
    assert st.execution_status == "COMPLETED_WITH_LIMITATIONS"
    assert st.compatibility_results.crosscheck_status.startswith("SKIPPED")
    assert any("not" in n.lower() or "partial" in n.lower() or "incomplete" in n.lower() for n in st.compatibility_results.notes + st.notes)


@pytest.mark.parametrize("name", SCENARIOS)
def test_data_facts_are_labelled_synthetic_not_execution_verified(results, name):
    for f in findings(results[name]):
        if f.rule_id in ("SS-R004", "SS-R006", "SS-R007", "SS-R011") and f.verification_status.endswith("DATA_VERIFIED"):
            assert f.verification_status == "SYNTHETIC_DATA_VERIFIED", (name, f.finding_id)


@pytest.mark.parametrize("cmp", EXPECTED["comparisons"], ids=lambda c: f"{c['safer']}-vs-{c['than']}")
def test_expand_and_contract_is_safer(results, cmp):
    safe, risky = results[cmp["safer"]], results[cmp["than"]]
    assert RANK[overall(safe)] < RANK[overall(risky)], cmp
    assert safe.risk_report.overall_score < risky.risk_report.overall_score
    assert len(broken(safe)[0]) < len(broken(risky)[0])


def test_scenario_09_makes_no_unsupported_claims(results):
    exp = EXPECTED["scenarios"]["09_index_large_table"]
    text = " ".join(f.description + " " + (f.severity_reason or "") for f in findings(results["09_index_large_table"])).lower()
    for phrase in exp["forbidden_phrases"]:
        assert phrase not in text, phrase
    assert any("unknown" in c.lower() or "not known" in c.lower() or "volume" in c.lower() or "row count" in c.lower()
               for f in findings(results["09_index_large_table"]) for c in f.unverified_conditions), "table size is unknown here and must be said so"


def test_reports_identify_their_mode_and_never_claim_safety(results):
    from app.agents import render_markdown

    for name, st in results.items():
        md = render_markdown(st.final_report)
        assert "DETERMINISTIC" in md, name
        for sentence in re.split(r"(?<=[.!?])\s+|\n", md):
            low = sentence.lower()
            if re.search(r"\b(is|are|be|deemed|considered)\s+safe\b|safe to (deploy|run|apply)", low):
                assert re.search(r"\bnot\b|\bnever\b|cannot|can't|n't|unless", low), (name, "affirmative safety claim", sentence)
