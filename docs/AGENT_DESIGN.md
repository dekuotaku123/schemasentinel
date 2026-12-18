# Agent design

## Shape

One LangGraph state machine (`app/agents/graph.py`) with typed state (`AgentState`) and an allowlisted tool registry. The agent is **bounded**: by default at most 3 investigation rounds and 15
diagnostic operations (`SS_MAX_INVESTIGATION_ROUNDS`, `SS_MAX_DIAGNOSTIC_OPERATIONS`, also settable per analysis).

```
input_validation -> migration_parsing -> baseline_inspection -> dependency_analysis -> initial_findings
   -> investigation_planner -> select_tools -> execute_analysis -> risk_assessment -+-> (loop, bounded)
                                                                                     +-> compatibility_verification -> evidence_validation
                                                                                         -> report_generation -> completed
```

`input_validation` can end the run early with `REJECTED_INPUT` or `LLM_UNAVAILABLE`.

## Modes

* The mode (`deterministic` or `live`) is **fixed at input validation** and recorded in the report. It never changes silently.
* `live` with the model unreachable or the model missing at start: status `LLM_UNAVAILABLE`, no analysis, no substitute run.
* A model call that fails *during* a live run falls back to the deterministic step **visibly**: the event is listed under `mode_events` and the report label becomes `LIVE (DEGRADED)`.

## Tools

Only these tools exist; each has a typed argument model with `extra="forbid"`:

| Tool | Purpose |
|---|---|
| `parse_migration` | Parse the supplied migration files (SQL and Alembic, statically) and check their sequence. |
| `inspect_baseline_schema` | Build the baseline schema model from the supplied schema SQL. |
| `analyze_application_dependencies` | Statically scan the repository for SQL, ORM models and code that touches database objects. |
| `compare_schemas` | Simulate the migrations on the baseline and list the schema changes. |
| `analyze_migration_risk` | Run every deterministic risk rule and validate evidence. |
| `execute_isolated_migration_test` | Run the migrations in a disposable PostgreSQL sandbox, validate application SQL against the migrated schema. |
| `verify_application_compatibility` | Merge sandbox results (failed statements, broken queries, ORM mismatches) into the findings. |
| `inspect_migration_history` | Report on the migration chain: order, gaps, branches, duplicates. |
| `generate_migration_recommendation` | Assemble expand-and-contract recommendations from the verified findings. |

The planner can request only `execute_isolated_migration_test`, `verify_application_compatibility`, `inspect_migration_history` and `generate_migration_recommendation`. The rest are run by the graph itself.
Each tool runs at most once. Arguments are never taken from a model: paths and SQL come from the validated analysis. The agent has no tool that executes arbitrary SQL, shell commands or code.

## Planner

* **Deterministic planner** (`plan_deterministic`) defines the *required-check floor*: for example, with a repository and a baseline, the sandbox run, compatibility merge and recommendations are required. Reasons are logged.
* **LLM planner** (`plan_with_llm`) may *add* allowlisted tools, give a priority order for findings (a hint for ordering attention only) and write narrative. It cannot remove a required check, pass arguments, or alter findings or severities.
* If the budget is too small for everything, tools are kept by priority (sandbox > verify > history > recommend) and the report lists what was not done. The diagnostic-operation budget counts planner-selected tools; the graph's mandatory pipeline tools are recorded but not counted.

## LLM guardrails

| Risk | Control |
|---|---|
| Prompt injection from migrations or code | Untrusted text is never placed in instructions. It is sent only inside bounded, sanitised JSON labelled `DATA`; the system prompt says to ignore instructions found there. Planner output must be JSON that validates against a schema. |
| Hallucinated findings or locations | Model text is validated: finding ids must exist, `file:line` references must lie inside analysed files and line ranges. A rejected text is replaced by deterministic text, and the number of rejections is reported. |
| False reassurance | Text claiming the migration is safe is rejected when severity is above LOW or any test failed. |
| Overriding the engine | The model's output has no write path into findings, severities, scores or evidence. |
| Cost / runaway | Temperature 0, context size and timeout are set (`OLLAMA_NUM_CTX`, `OLLAMA_TIMEOUT_SECONDS`); retries are bounded (`LLM_RETRIES`); a calls/failures counter is in the report. |
| Data exposure | Only a local Ollama server is supported; no hosted inference, no telemetry. |

## What the user sees

The Investigation page shows the stage progress, each tool execution (who requested it, status, time, summary), the planner's concise reasons, mode events and the outcome. It shows **no chain of thought**: only actions and their short explanations.

## Testing

`tests/test_agent.py` (36 tests) covers deterministic mode without any model, planner floors, budget and round limits, tool allowlist and argument rejection, validation of model text, degraded live runs and `LLM_UNAVAILABLE`,
using a scripted `FakeLLM`. One test exercises a **real** Ollama model; it is opt-in (`SS_OLLAMA_TESTS=1`) and was **not run** by the author because Ollama was not installed. Live mode against a real model is therefore **NOT VERIFIED**.
