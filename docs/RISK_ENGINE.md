# Risk engine

The engine is deterministic: the same inputs produce the same findings, severities, scores and evidence. No language model is involved.

## Finding

Each finding has: `rule_id`, `rule_name`, `severity`, `risk_category`, `schema_object`, `description`, `severity_reason`, `evidence[]`,
`affected_code[]` (file, line, function, snippet, confidence, transitive callers), `compatibility_status`, `verification_status`,
`unverified_conditions[]`, `score` with `score_factors[]`, and an optional `recommendation`.

**Severities**: `CRITICAL`, `HIGH`, `MEDIUM`, `LOW`, `INFORMATIONAL`, `UNVERIFIED`. `UNVERIFIED` is a first-class result meaning *the tool could not rule risk out*. It
outranks `LOW` when the overall severity is computed, so unknowns are never reported as low risk.

**Verification status**: `STATICALLY_DETERMINED` (follows from the SQL and code alone), `INFERRED` (heuristic), `EXECUTION_VERIFIED` (observed in the sandbox),
`SYNTHETIC_DATA_VERIFIED` / `DATA_VERIFIED` (a data-dependent fact checked against synthetic fixture rows or user-provided baseline data), `UNVERIFIED`.
A data fact from a synthetic fixture is **never** labelled `EXECUTION_VERIFIED` or presented as production data.

## Rules

Generated from the code (`default_rules()`), so it cannot drift:

| Rule | Name | Category | Severity logic |
|---|---|---|---|
| SS-R001 | Dropped column used by application code | APPLICATION_COMPATIBILITY | No repository -> UNVERIFIED. No reference/mapping -> LOW (UNVERIFIED if unresolved dynamic SQL touches the table). Reference or ORM mapping -> HIGH; CRITICAL if a write names it, it is ORM-mapped and the table is loaded whole, or >=3 files use it. |
| SS-R002 | Dropped table with application dependencies | APPLICATION_COMPATIBILITY | Code reference or ORM/Core model -> CRITICAL. Only foreign keys from other tables (baseline) -> HIGH. Nothing found -> LOW (UNVERIFIED if unresolved dynamic SQL or no repository). |
| SS-R003 | Renamed column or table | APPLICATION_COMPATIBILITY | Uses the same formula as SS-R001 for references to the OLD name. A snapshot-diff POSSIBLE rename (drop+add that looks like a rename) is reported at least MEDIUM with INFERRED verification; it is never treated as a confirmed rename. |
| SS-R004 | Changed column type | TYPE_COMPATIBILITY | Same type -> no finding. Documented widening (e.g. varchar(n) -> larger) -> LOW. Narrowing -> HIGH (existing values may not fit; UNVERIFIED without data). Other conversions -> MEDIUM. Unknown type pair -> MEDIUM with an unverified condition. +1 level when code writes/filters on the column and the ORM-declared type differs from the new type. |
| SS-R005 | NOT NULL enforced on an existing column | DATA_VALIDITY | Known NULL rows -> CRITICAL (the statement will fail). Known zero NULLs -> LOW. Earlier statement in this analysis added the column nullable without default (existing rows are NULL) -> HIGH. Otherwise MEDIUM with an UNVERIFIED data-level condition. HIGH when code inserts into the table without supplying the column and it has no default. |
| SS-R006 | Added required column | DATA_VALIDITY | NOT NULL, no default, not serial/identity: known rows -> CRITICAL; known empty table -> LOW; unknown -> HIGH. +HIGH floor when code inserts omit the column. NOT NULL with a default -> INFORMATIONAL (rewrite behaviour is reported by SS-R009). |
| SS-R007 | Constraint change | DATA_VALIDITY | ADD UNIQUE/PK/CHECK (validated) on an existing table: known violating rows -> CRITICAL; known none -> LOW; unknown -> MEDIUM. ADD ... NOT VALID -> LOW. DROP PRIMARY KEY -> HIGH; DROP UNIQUE -> MEDIUM (HIGH when code uses ON CONFLICT on the table); DROP CHECK -> LOW. Foreign keys are handled by SS-R011. |
| SS-R008 | Index operation | OPERATIONAL | Non-concurrent CREATE INDEX on an existing table -> MEDIUM (HIGH when the table is known to be large). CONCURRENTLY -> INFORMATIONAL (note: cannot run in a transaction block). Duplicate of an existing index -> LOW. DROP INDEX -> MEDIUM when code filters/joins on its leading column, else LOW. Locking claims are limited to documented behaviour. |
| SS-R009 | Table rewrite or expensive operation | OPERATIONAL | Only operations the PostgreSQL docs describe as rewriting/scanning are reported. MEDIUM by default; HIGH when the table is known to be large (>= large_table_rows, default 1,000,000). Operations whose behaviour depends on version or expression volatility are reported with certainty DEPENDS/UNKNOWN and an UNVERIFIED condition. Documented rewrite-free forms produce no finding. |
| SS-R010 | Destructive operation | DATA_LOSS | DROP TABLE -> HIGH; DROP COLUMN -> MEDIUM (HIGH when rows are known to exist); TRUNCATE -> HIGH (CRITICAL when other tables reference it or code uses it); DELETE without WHERE -> HIGH, with WHERE -> MEDIUM; UPDATE without WHERE -> MEDIUM, with WHERE -> LOW, and INFORMATIONAL when the WHERE only matches NULL cells of the written columns (nothing is overwritten). Escalated one level when application dependencies are known. Data volume is UNVERIFIED unless row counts are available. |
| SS-R011 | Foreign-key modification | REFERENTIAL_INTEGRITY | Missing referenced table/column, non-unique target or incompatible column types -> CRITICAL (statement fails). Known orphan rows -> CRITICAL. ADD (validated) on an existing table with unknown data -> MEDIUM; ADD NOT VALID -> LOW (INFORMATIONAL-level note if never validated); DROP FOREIGN KEY -> MEDIUM. |
| SS-R012 | Enum modification | APPLICATION_COMPATIBILITY | ADD VALUE (automatically safe for the database) -> LOW; MEDIUM when ORM/code uses columns of the type (application enums may need updating) or PostgreSQL < 12. RENAME VALUE -> MEDIUM; HIGH when code uses the type's columns or a column default uses the old label. DROP TYPE / removed value -> HIGH; CRITICAL when code references columns of the type. |
| SS-R013 | Migration sequence integrity | MIGRATION_HISTORY | ERROR -> HIGH; WARNING -> MEDIUM; MISSING_PREDECESSOR_STATE -> UNVERIFIED; INFO -> INFORMATIONAL. Migrations are never silently reordered. |
| SS-R014 | Unsupported or unresolved migration statement | ANALYSIS_LIMITATION | UNSUPPORTED/PARTIAL/PARSE_ERROR/unresolved statements -> UNVERIFIED (not LOW): the tool cannot rule out risk. |
| SS-R015 | Application dependencies not fully resolved | ANALYSIS_LIMITATION | UNVERIFIED when schema-changing statements exist and either no repository was analysed or dynamic/unresolved SQL exists. INFORMATIONAL otherwise is not emitted. |
| SS-R016 | Migration inconsistent with preceding schema state | MIGRATION_HISTORY | Simulation ERROR -> HIGH (the statement would be rejected by PostgreSQL when applied in this order); WARNING -> LOW. |

### Sandbox-merge rules

Added when a sandbox run supplies measured results (`sandbox/merge.py`):

| Rule | Name | Severity | Meaning |
|---|---|---|---|
| SS-R017 | Application SQL incompatible with migrated schema | HIGH | A query that prepared on the baseline fails to prepare after the migration (SQLSTATE such as `42703`, `42P01`). |
| SS-R018 | Migration statement failed in the sandbox | HIGH | A statement failed in PostgreSQL; the error and SQLSTATE are included. |
| SS-R019 | Statement blocked by the sandbox execution policy / requires manual review | HIGH (blocked) / UNVERIFIED (manual review) | The statement was **not executed** and its effect is unknown; the reason is listed. |
| SS-R020 | Static simulation differs from the real catalog | UNVERIFIED | The static schema model and the sandbox catalog disagree; the difference is listed. |

Existing findings are also updated by the sandbox: a failed statement sets `compatibility_status=INCOMPATIBLE`, raises severity to at least HIGH and adds `DATABASE_EXECUTION` evidence;
a successful statement adds evidence that says *this does not establish application compatibility*.

## Evidence

Evidence types: see `EvidenceType` in `app/risk/models.py` (for example `SQL_STATEMENT`, `SCHEMA_OBJECT`, `CODE_REFERENCE`, `DATABASE_EXECUTION`, `COMPATIBILITY_TEST`, `STATIC_ANALYSIS`). The **evidence validator** (`risk/evidence.py`) checks that each piece of evidence points to a real location (a statement in a supplied migration, a line inside the repository, a known schema object). A finding that fails is removed and the removal is recorded in the report (`discarded_findings`). Evidence of type `STATIC_ANALYSIS`, `DATABASE_EXECUTION` and `COMPATIBILITY_TEST` is produced by the tools themselves and is accepted as recorded; it is not re-checked against an independent source. Findings are not
reported on the strength of a rule firing alone.

## Scoring

The numeric score is a **ranking aid, not a probability of failure**; the qualitative severity is authoritative.

```
finding score = clamp( base[severity] + sum(factors), 0, 100 )
base:    CRITICAL 70, HIGH 50, MEDIUM 30, UNVERIFIED 20, LOW 10, INFORMATIONAL 0
factors: +2 per distinct affected file (max +10)        blast radius in code
         +5 a write path (INSERT/UPDATE/DELETE) is affected
         +5 irreversible operation (drop, truncate, narrowing)
         +5 documented table rewrite / strong lock
         +3 per unverified condition (max +9)           uncertainty
         +10 a sandbox run confirmed the incompatibility; -5 a sandbox run confirmed compatibility
overall score = clamp( max(finding scores) + min(10, number of other findings with score >= 30), 0, 100 )
overall severity = highest-ranked severity among findings (UNVERIFIED outranks LOW; no findings = INFORMATIONAL)
```

Each finding lists its `score_factors` so the number can be audited.

## Data facts

Rules that depend on data (NULL counts, duplicates, orphans, row counts) report `UNVERIFIED` unless facts are available. In a sandbox run with synthetic fixture rows the engine
gets those facts and labels the conclusions `SYNTHETIC_DATA_VERIFIED`. Synthetic **row counts are not used to judge table size** for lock or rewrite duration (SS-R008/SS-R009): those findings keep the
"production size unknown" condition.

## Recommendations

Expand-and-contract plans are generated per finding (for example: add the new column, dual-write, backfill in batches, switch reads, then drop in a later release) with rollback
notes and example SQL. They are text. SchemaSentinel does not run them, and the text avoids unsupported claims about lock durations.
