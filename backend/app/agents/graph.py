"""LangGraph orchestrator.

Input Validation -> Migration Parsing -> Baseline Schema Inspection -> Application Dependency Analysis -> Initial Findings ->
[ Investigation Planner -> Select Additional Tools -> Execute Analysis -> Risk Assessment ]* -> Compatibility Verification ->
Evidence Validation -> Report Generation -> Completed

The investigation loop is bounded by `max_rounds` and `max_ops`.  Mode (deterministic / live) is fixed at input validation and is
never changed afterwards; whenever the model could not be used for a step this is recorded in `mode_events` and shown in the report.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from langgraph.graph import END, START, StateGraph

from app.agents.config import AgentConfig
from app.agents.llm import LLM, LLMError, LLMTracker, LLMUnavailable, build_llm
from app.agents.planner import CANONICAL_ORDER, MAX_TOOLS_PER_ROUND, plan_deterministic, plan_with_llm
from app.agents.report import build_report, deterministic_narrative, llm_narrative, mode_block
from app.agents.state import AgentState, MigrationFile
from app.agents.tools import ALLOWED_TOOLS, PLANNABLE_TOOLS, ToolEnv, ToolRegistry
from app.agents.validation import classify, validate_findings
from app.risk.scoring import overall_score, overall_severity

MAX_BASELINE_BYTES = 5_000_000


def _all(state: AgentState) -> dict:
    """Shallow map of every field: nodes mutate the state in place and return it whole, so heavy objects are never copied or lost."""
    return {k: getattr(state, k) for k in type(state).model_fields}


class AgentRunner:
    def __init__(self, config: AgentConfig | None = None, llm: LLM | None = None, *, persist: Callable[[AgentState], None] | None = None,
                 cluster=None, sandbox_options=None, llm_factory: Callable[[AgentConfig], LLM] = build_llm):
        self.config = config or AgentConfig.from_env()
        self._llm = llm
        self._llm_factory = llm_factory
        self.persist = persist
        self.env = ToolEnv(config=self.config, cluster=cluster, sandbox_options=sandbox_options)
        self.registry = ToolRegistry(self.env)
        self.tracker: LLMTracker | None = None
        self.graph = self._build()

    # ------------------------------------------------------------------------------------------------ public
    def run(self, *, migration_files: list[dict | MigrationFile], baseline_sql: str | None = None, repository_path: str | None = None,
            synthetic_sql: str | None = None, mode: str | None = None, analysis_id: str | None = None, pg_major: int | None = None,
            baseline_revision: str | None = None, repo_exclude: list[str] | None = None, max_rounds: int | None = None,
            max_ops: int | None = None) -> AgentState:
        mf = [m if isinstance(m, MigrationFile) else MigrationFile(**m) for m in migration_files]
        kw: dict = {}
        if analysis_id:
            kw["analysis_id"] = analysis_id
        state = AgentState(repository_path=repository_path, migration_files=mf, baseline_sql=baseline_sql, synthetic_sql=synthetic_sql,
                           pg_major=pg_major, baseline_revision=baseline_revision, repo_exclude=repo_exclude or [],
                           mode=(mode or self.config.agent_mode), execution_status="RUNNING",  # type: ignore[arg-type]
                           max_rounds=max(1, min(10, max_rounds or self.config.max_investigation_rounds)),
                           max_ops=max(1, min(100, max_ops or self.config.max_diagnostic_operations)), **kw)
        self.tracker = None
        limit = state.max_rounds * 10 + 40
        out = self.graph.invoke(state, {"recursion_limit": limit})
        final = out if isinstance(out, AgentState) else AgentState.model_validate(out) if not isinstance(out, dict) else _merge(state, out)
        return final

    # ------------------------------------------------------------------------------------------------ graph
    def _build(self):
        g = StateGraph(AgentState)
        nodes = {"input_validation": self.n_input, "migration_parsing": self.n_parse, "baseline_inspection": self.n_baseline,
                 "dependency_analysis": self.n_deps, "initial_findings": self.n_initial, "investigation_planner": self.n_planner,
                 "select_tools": self.n_select, "execute_analysis": self.n_execute, "risk_assessment": self.n_risk,
                 "compatibility_verification": self.n_compat, "evidence_validation": self.n_evidence, "report_generation": self.n_report,
                 "completed": self.n_completed}
        for name, fn in nodes.items():
            g.add_node(name, self._wrap(name, fn))
        g.add_edge(START, "input_validation")
        g.add_conditional_edges("input_validation", lambda s: "report_generation" if s.execution_status in ("REJECTED_INPUT", "LLM_UNAVAILABLE")
                                else "migration_parsing", {"report_generation": "report_generation", "migration_parsing": "migration_parsing"})
        g.add_edge("migration_parsing", "baseline_inspection")
        g.add_edge("baseline_inspection", "dependency_analysis")
        g.add_edge("dependency_analysis", "initial_findings")
        g.add_edge("initial_findings", "investigation_planner")
        g.add_conditional_edges("investigation_planner", lambda s: "select_tools" if s.plan else "compatibility_verification",
                                {"select_tools": "select_tools", "compatibility_verification": "compatibility_verification"})
        g.add_edge("select_tools", "execute_analysis")
        g.add_edge("execute_analysis", "risk_assessment")
        g.add_conditional_edges("risk_assessment", self._after_assessment,
                                {"investigation_planner": "investigation_planner", "compatibility_verification": "compatibility_verification"})
        g.add_edge("compatibility_verification", "evidence_validation")
        g.add_edge("evidence_validation", "report_generation")
        g.add_edge("report_generation", "completed")
        g.add_edge("completed", END)
        return g.compile()

    def _wrap(self, name: str, fn: Callable[[AgentState], None]):
        def node(state: AgentState) -> dict:
            state.node_trace.append(name)
            try:
                fn(state)
            except Exception as ex:  # noqa: BLE001 - a node failure is reported, it must not leak a stack trace or hang the graph
                state.errors.append(f"node {name} failed: {type(ex).__name__}: {str(ex)[:200]}")
                if name not in ("report_generation", "completed"):
                    state.execution_status = "FAILED"
            if self.persist is not None:
                try:
                    self.persist(state)
                except Exception as ex:  # noqa: BLE001
                    state.notes.append(f"state persistence failed at {name}: {type(ex).__name__}")
            return _all(state)

        return node

    @staticmethod
    def _after_assessment(s: AgentState) -> str:
        return "compatibility_verification" if s.stop_reason else "investigation_planner"

    # ------------------------------------------------------------------------------------------------ nodes
    def n_input(self, s: AgentState) -> None:
        cfg = self.config
        problems: list[str] = []
        if s.mode not in ("deterministic", "live"):
            problems.append(f"unknown mode {s.mode!r}")
        if not s.migration_files:
            problems.append("no migration files supplied")
        if len(s.migration_files) > cfg.max_migration_files:
            problems.append(f"too many migration files (max {cfg.max_migration_files})")
        total = 0
        names = set()
        for m in s.migration_files:
            n = m.filename
            if not n or n != Path(n).name or n in (".", "..") or "\x00" in n or "\\" in n:
                problems.append(f"unsafe migration file name {n[:60]!r}")
            elif not n.lower().endswith((".sql", ".py")):
                problems.append(f"unsupported migration file type: {n[:60]!r} (expected .sql or .py)")
            if n in names:
                problems.append(f"duplicate migration file name {n[:60]!r}")
            names.add(n)
            total += len(m.content.encode("utf-8", "ignore"))
        if total > cfg.max_migration_bytes:
            problems.append(f"migration files exceed {cfg.max_migration_bytes} bytes")
        for label, text in (("baseline schema", s.baseline_sql), ("synthetic data", s.synthetic_sql)):
            if text is not None and len(text.encode("utf-8", "ignore")) > MAX_BASELINE_BYTES:
                problems.append(f"{label} exceeds {MAX_BASELINE_BYTES} bytes")
        if s.repository_path:
            try:
                p = Path(s.repository_path).expanduser().resolve()
                if not p.is_dir():
                    problems.append("repository path is not a directory")
                elif len(p.parts) < 2:
                    problems.append("repository path must not be the filesystem root")
                elif cfg.repo_roots and not any(p.is_relative_to(Path(r).resolve()) for r in cfg.repo_roots):
                    problems.append("repository path is outside the configured repository roots")
                else:
                    s.repository_path = str(p)
            except OSError:
                problems.append("repository path cannot be resolved")
        if problems:
            s.execution_status = "REJECTED_INPUT"
            s.errors.extend(problems)
            s.stop_reason = "input rejected"
            return
        if s.mode == "live":
            try:
                llm = self._llm or self._llm_factory(cfg)
            except LLMUnavailable as ex:
                s.execution_status = "LLM_UNAVAILABLE"
                s.stop_reason = "live mode requested but the local model is unavailable"
                s.errors.append(f"{ex}")
                s.mode_events.append("live mode was requested but the model is unavailable; no analysis ran and no other mode was substituted. "
                                     "Re-run explicitly in deterministic mode if that is what you want.")
                return
            self.tracker = LLMTracker(llm=llm, retries=cfg.llm_retries)

    def _sys(self, s: AgentState, tool: str) -> None:
        self.registry.execute(s, tool, {}, requested_by="system")

    def n_parse(self, s: AgentState) -> None:
        self._sys(s, "parse_migration")

    def n_baseline(self, s: AgentState) -> None:
        self._sys(s, "inspect_baseline_schema")

    def n_deps(self, s: AgentState) -> None:
        self._sys(s, "analyze_application_dependencies")

    def n_initial(self, s: AgentState) -> None:
        self._sys(s, "compare_schemas")
        self._sys(s, "analyze_migration_risk")
        s.risk_dirty = False
        last = s.tool_execution_history[-1]
        if last.status != "OK":
            s.execution_status = "FAILED"
            s.errors.append(f"initial risk analysis failed: {last.error or last.summary}")

    def n_planner(self, s: AgentState) -> None:
        allow = self.config.allow_sandbox
        done_or_skipped = s.executed_tools() | {t.tool for t in s.tool_execution_history if t.status == "SKIPPED"}
        if s.execution_status == "FAILED":
            s.plan, s.stop_reason = [], "a node failed"
            return
        if all(t in done_or_skipped for t in PLANNABLE_TOOLS):
            s.plan, s.stop_reason = [], "all approved tools were already executed"
            return
        floor = plan_deterministic(s, allow_sandbox=allow)
        if s.mode == "live" and self.tracker is not None and (floor or s.round == 0):
            try:
                plan, llm_done = plan_with_llm(s, self.tracker, self.registry, allow_sandbox=allow)
                s.plan = plan
                s.planner_log.append({"round": s.round + 1, "planner": "llm", "tools": [c.tool for c in plan], "model_done": llm_done,
                                      "reasons": {c.tool: c.reason[:200] for c in plan}})
            except LLMError as ex:
                s.plan = floor[:MAX_TOOLS_PER_ROUND]
                s.mode_events.append(f"fallback: investigation planning (round {s.round + 1}) used the deterministic planner because the "
                                     f"model returned no valid plan ({str(ex)[:120]})")
                s.planner_log.append({"round": s.round + 1, "planner": "deterministic (llm fallback)", "tools": [c.tool for c in s.plan],
                                      "reasons": {c.tool: c.reason for c in s.plan}})
        else:
            s.plan = floor[:MAX_TOOLS_PER_ROUND]
            s.planner_log.append({"round": s.round + 1, "planner": "deterministic", "tools": [c.tool for c in s.plan],
                                  "reasons": {c.tool: c.reason for c in s.plan}})
        if not s.plan:
            s.stop_reason = "no further investigation required"

    # when the budget cannot cover the whole plan, the most valuable checks are kept first
    _PRIORITY = ("execute_isolated_migration_test", "verify_application_compatibility", "inspect_migration_history",
                 "generate_migration_recommendation")

    def n_select(self, s: AgentState) -> None:
        left = s.max_ops - s.ops_used
        valid = []
        for c in s.plan:
            if c.tool not in ALLOWED_TOOLS or c.tool not in PLANNABLE_TOOLS:
                s.planner_log.append({"round": s.round + 1, "rejected": c.tool[:60], "reason": "not an approved investigation tool"})
            else:
                valid.append(c)
        ranked = sorted(valid, key=lambda c: self._PRIORITY.index(c.tool))
        keep = ranked[:max(0, left)]
        for c in ranked[max(0, left):]:
            s.planner_log.append({"round": s.round + 1, "rejected": c.tool, "reason": "diagnostic operation budget exhausted"})
        s.plan = sorted(keep, key=lambda c: CANONICAL_ORDER.index(c.tool))

    def n_execute(self, s: AgentState) -> None:
        s.round += 1
        for c in s.plan:
            self.registry.execute(s, c.tool, {}, requested_by=c.requested_by)
            if s.risk_dirty:  # new facts (sandbox) -> re-run the risk engine before anything is merged on top
                self.registry.execute(s, "analyze_migration_risk", {}, requested_by="system")
                s.risk_dirty = False
        s.plan = []

    def n_risk(self, s: AgentState) -> None:
        if s.risk_report is None or s.risk_dirty:
            self.registry.execute(s, "analyze_migration_risk", {}, requested_by="system")
            s.risk_dirty = False
        if s.execution_status == "FAILED":
            s.stop_reason = s.stop_reason or "a node failed"
        elif s.round >= s.max_rounds:
            s.stop_reason = f"maximum investigation rounds reached ({s.max_rounds})"
        elif s.ops_used >= s.max_ops:
            s.stop_reason = f"diagnostic operation budget exhausted ({s.max_ops})"

    def n_compat(self, s: AgentState) -> None:
        ex = s.executed_tools()
        if s.risk_report is None:
            return
        if "verify_application_compatibility" not in ex:
            self._sys(s, "verify_application_compatibility")
        if s.compatibility_results is not None and not s.compat_applied:
            # results arrived after a previous merge attempt; the tool is idempotent per risk report
            self.registry.specs["verify_application_compatibility"].fn(s, self.env, None)  # type: ignore[arg-type]
        if "generate_migration_recommendation" not in s.executed_tools():
            self._sys(s, "generate_migration_recommendation")

    def n_evidence(self, s: AgentState) -> None:
        if s.risk_report is None:
            return
        kept, disc = validate_findings(s)
        s.discarded_findings.extend(disc)
        rep = s.risk_report
        rep.findings = sorted(kept, key=lambda f: (-f.severity.rank, -f.score, f.rule_id))
        rep.overall_severity, rep.overall_score = overall_severity(rep.findings), overall_score(rep.findings)
        s.verified_findings, s.unresolved_findings = classify(rep.findings)

    def n_report(self, s: AgentState) -> None:
        rep = s.risk_report
        findings = s.verified_findings + s.unresolved_findings
        findings.sort(key=lambda f: (-f.severity.rank, -f.score, f.rule_id))
        from app.risk.models import Severity

        overall = rep.overall_severity if rep else Severity.INFORMATIONAL
        score = rep.overall_score if rep else 0
        sb = s.compatibility_results
        blocked = bool(sb is not None and (sb.failed or sb.not_executed or sb.status not in ("COMPLETED",)))
        if s.execution_status in ("REJECTED_INPUT", "LLM_UNAVAILABLE", "FAILED") and rep is None:
            narr = {"source": "deterministic", "model": None, "rejected": [], "finding_explanations": {}, "migration_strategy": "",
                    "executive_summary": f"No analysis was produced ({s.execution_status}): " + "; ".join(s.errors[:5])}
        else:
            narr = deterministic_narrative(s, findings, overall, score)
            if s.mode == "live" and self.tracker is not None and findings:
                try:
                    narr = llm_narrative(s, self.tracker, findings, overall, blocked)
                except LLMError as ex:
                    s.mode_events.append(f"fallback: report explanations were written by deterministic templates because the model output "
                                         f"was unavailable or failed validation ({str(ex)[:140]})")
                    narr["rejected"] = [str(ex)[:200]]
        if s.execution_status == "RUNNING":
            limited = bool(s.errors) or (sb is not None and sb.status != "COMPLETED") or sb is None or bool(s.unresolved_findings) \
                or any(t.status == "ERROR" for t in s.tool_execution_history)
            s.execution_status = "COMPLETED_WITH_LIMITATIONS" if limited else "COMPLETED"
        s.final_report = build_report(s, self.tracker, narr)
        if s.execution_status == "LLM_UNAVAILABLE":
            s.final_report["mode"] = {"mode": "live", "label": "LIVE requested - local model unavailable; no analysis was performed and no other mode "
                                      "was substituted.", "llm": None, "notes": list(s.mode_events), "degraded": True}
        elif s.mode == "live" and self.tracker is None:
            s.final_report["mode"] = mode_block(s, None)

    def n_completed(self, s: AgentState) -> None:
        s.node_trace.append("done")


def _merge(state: AgentState, out: dict) -> AgentState:
    for k, v in out.items():
        if k in type(state).model_fields:
            object.__setattr__(state, k, v)
    return state
