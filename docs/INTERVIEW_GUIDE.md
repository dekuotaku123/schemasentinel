# Interview guide

Questions you may be asked about SchemaSentinel, with honest answers. Where the answer depends on something that was not tested, it says so; do not claim more than `docs/LIMITATIONS.md` does.

## Purpose and design

**1. What problem does it solve?**
Before a database migration ships, it estimates what could break: the data, the running application, and the operation itself (locks, rewrites). It combines static analysis of the migration and the Python code with a real execution in a disposable PostgreSQL.

**2. Why is it "deterministic-first"?**
Parsing, dependency resolution, risk rules and sandbox results must be reproducible and explainable. An LLM is probabilistic, so it is not allowed to produce or alter a finding. It only adds extra checks to run, orders what to look at, and writes narrative that is validated.

**3. What does the LLM actually do, then?**
In live mode it may request additional allowlisted tools, give a priority hint, and write explanations. It cannot remove required checks, pass arguments such as paths or SQL, or change findings, severities or evidence. Its text is checked (finding ids, file:line references, "safe" claims) and replaced with deterministic text if rejected.

**4. What are the two modes and how are they kept apart?**
Deterministic (no model) and live (local Ollama/Qwen). The mode is fixed at input validation and written in the report header. Live mode with the model unreachable at the start ends with `LLM_UNAVAILABLE`; a mid-run failure continues deterministically but the report says `LIVE (DEGRADED)`. There is never a silent switch.

**5. Why a graph (LangGraph) rather than a single function?**
The stages are explicit nodes with a bounded investigation loop (default 3 rounds, 15 diagnostic operations), and every node and tool execution is recorded as an event the UI can show. Honestly, the deterministic path would also work as a plain pipeline; the graph earns its place mainly in live mode, where planning and loops exist.

**6. Why only PostgreSQL?**
Locking, rewrite and error behaviour are database-specific. Claims about them must come from the PostgreSQL documentation or from running PostgreSQL. Supporting one database properly seemed better than several loosely.

## SQL and schema analysis

**7. Why SQLGlot, and is it trusted for security?**
It parses the PostgreSQL dialect into an AST so statements can be interpreted. It is **not** a security boundary: the sandbox uses a separate allowlist-first lexer for what may execute.

**8. How do you know what a migration changes?**
Each supported statement is interpreted into a typed schema change with its source line (exact). A snapshot diff between baseline and proposed schema is a cross-check and the only source of `POSSIBLE_RENAME`. Unsupported statements are reported (SS-R014), not guessed.

**9. How are Alembic migrations handled without running them?**
They are parsed with Python's `ast` and translated to SQL. Dynamic code becomes `UNRESOLVED_ALEMBIC_OPERATION`. Alembic Python is never executed or imported by the backend.

**10. How do you detect a rename?**
A `RENAME COLUMN` statement is exact. A drop plus add that looks like a rename is only `POSSIBLE_RENAME` with lower confidence.

**11. What happens with a statement you do not understand?**
It is listed as unsupported, it is not executed in the sandbox unless the policy allows it, and an UNVERIFIED finding says what could not be checked.

## Dependency analysis

**12. How is application code analysed?**
By walking Python ASTs of the repository (nothing imported or run), finding ORM models, raw SQL strings and column references, and building a layered graph: database, table, column, model, repository function, service function.

**13. How reliable is it?**
Direct references are reliable within the patterns it knows. Instance attribute and call-graph edges are heuristics and are labelled INFERRED. Dynamically built SQL, reflection and other languages are invisible, and SS-R015 says so.

**14. Why exclude migrations and scenarios from the scan in the demo?**
`.schemasentinel.json` excludes them so migration files are not mistaken for application code.

## Risk engine

**15. How are severity and risk score related?**
Severity is the category (CRITICAL to INFORMATIONAL, plus UNVERIFIED). The score is a separate ranking aid: a base per severity plus factors. The overall score is the highest finding score plus a small, capped bonus for other serious findings. It is not a probability.

**16. Why does a finding sometimes say UNVERIFIED?**
When the rule's conclusion depends on something unknown, such as production table size or version-dependent behaviour. The finding keeps the open conditions listed instead of guessing.

**17. What are the verification statuses?**
`STATICALLY_DETERMINED`, `EXECUTION_VERIFIED` (the sandbox ran it), `SYNTHETIC_DATA_VERIFIED` (a data fact observed on the synthetic data only), and `UNVERIFIED`. Data facts are never EXECUTION_VERIFIED because the data is not real.

**18. Give an example where execution success hides a problem.**
Scenario 2: `DROP COLUMN users.email` executes without error, yet two application queries fail to prepare afterwards (`42703`). Scenario 6 (drop table) is the same.

**19. Why is scenario 9 only MEDIUM and why no duration?**
A non-concurrent `CREATE INDEX` blocks writes while it builds; that is documented behaviour. How long depends on the table size and load, which the sandbox cannot know (its rows are synthetic). The finding therefore claims no duration and recommends `CREATE INDEX CONCURRENTLY`, with the size question left open.

**20. Why is the scenario 10 backfill only INFORMATIONAL?**
`UPDATE ... WHERE email_address IS NULL` fills only NULL cells, so no existing value is overwritten. The first version of the tool called it irreversible data loss; the scenario test exposed that, and the parser now detects the pattern conservatively.

**21. What is expand-and-contract and where does the tool use it?**
Add the new structure first, backfill, switch the application, and drop the old one in a later release. The recommendations for drops, renames, type changes and new required columns are written that way; scenario 10 is the safe version of scenarios 2 and 3.

## Sandbox

**22. How is the sandbox isolated?**
By default a throw-away `initdb` cluster on 127.0.0.1 with SCRAM, a per-run non-superuser role, statement and lock timeouts, a wall-clock watchdog, and automatic cleanup with a reported `CLEAN` status. An optional Docker backend adds container limits and network isolation, but it was not run in the build environment.

**23. Is it safe to run untrusted migrations?**
It is designed to reduce the risk, not to remove it. The policy blocks `COPY ... PROGRAM`, `ALTER SYSTEM`, role/database administration, `CREATE EXTENSION`, file functions, `dblink` and unsafe procedural blocks; unknown statements go to manual review. The local backend still shares the host kernel and filesystem, so for untrusted input the Docker backend is the better choice once it has been verified in your environment.

**24. What stops a migration from disabling the timeouts?**
The policy sends `SET statement_timeout` to manual review when the value is 0, `DEFAULT`, an expression or above 60 s. The wall-clock watchdog is independent of in-session settings. A test proves a migration cannot disable them. (This was a defect: the check was originally an empty stub, found while writing the docs.)

**25. Why check application SQL with PREPARE?**
It lets PostgreSQL itself report missing columns and tables (`42703`, `42P01`) without executing the query or touching data.

**26. Can the user see what was not executed?**
Yes. The compatibility page lists each statement with its status and the policy reason for anything not executed.

## API and persistence

**27. Why a job manager?**
Sandbox and agent runs are long. They are background jobs with one active job per analysis and a bounded queue (429 when full). The timeout is soft; hard limits sit in the sandbox, LLM client and git calls.

**28. How are untrusted inputs handled?**
Repository paths must stay under configured roots (symlink escapes rejected), uploads are size-limited and names validated, git is called without a shell and without user config, validation errors never echo submitted values, and unexpected errors return a request id instead of a stack trace.

**29. What is persisted?**
Fifteen tables: the fourteen of the specification plus `jobs`, created by Alembic migration `0001`, verified by upgrade, downgrade and a model/database drift check.

**30. Is there authentication?**
No. It binds to localhost. That is a stated limitation.

## Testing and honesty

**31. How were the expected scenario outcomes chosen?**
Written down from SQL and PostgreSQL semantics in `tests/end_to_end/expected/scenarios.json` before looking at the tool's output, outside the demo repository so the agent cannot read them. They were amended twice, in both cases because a human reasoning error in the fixture was found (scenario 6 has a second broken query; scenario 10's backfill may be INFORMATIONAL).

**32. What defects did the tests find in your own code?**
The UPDATE-fills-NULLs misclassification, synthetic row counts treated as table size, `.env` values not reaching the agent (only `Settings` read them), and the stubbed SET-timeout check. Each has a regression test (see `docs/BUILD_STATE.md`).

**33. What is not verified?**
The Docker backend, live mode against a real Qwen model, the PowerShell scripts, and Windows itself. See `docs/LIMITATIONS.md`.

**34. How many tests are there?**
307 passed and 1 skipped (the opt-in real-Ollama test) at the last run in the build environment. Counts change as the code does; run `cd backend && python -m pytest -o addopts=`.

**35. Does a clean report mean the migration is safe?**
No. It means the checks that were run found nothing, and the report lists the checks that could not be run. The tool never claims safety just because a migration executed.

## Trade-offs and next steps

**36. What would you do with more time?**
Verify the Docker backend and live mode, add authentication, extend the analyzer beyond Python and recognised ORM patterns, accept production statistics (row counts, table sizes) as explicit labelled input, and run the PowerShell scripts on Windows.

**37. What would you not trust it for?**
Large-table lock or duration estimates, applications with heavy dynamic SQL, polyglot services sharing the database, and any untrusted input run on the local sandbox backend.
