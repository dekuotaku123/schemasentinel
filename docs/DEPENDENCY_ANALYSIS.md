# Application dependency analysis

The analyzer answers: *which code reads or writes which table and column?* It works on **Python source only** and uses `ast`. Nothing from the analysed
repository is imported or executed, and no database is contacted.

## Scanner

`scan_repository` walks the chosen directory (which must be inside a configured repository root), skipping default-excluded directories
(virtualenvs, `node_modules`, `.git`, caches), `.gitignore` patterns, user `exclude_patterns` and a `.schemasentinel.json` file (`{"exclude": [...]}`) at the repository root.
Limits: 1 MB per file, 5,000 files, 100 MB total. Skips are recorded with their reason. Symlinked config files are ignored.

## What is resolved

| Construct | Result |
|---|---|
| SQLAlchemy declarative models (1.x `Column`, 2.x `Mapped`/`mapped_column`), mixins, `__table_args__`, Core `Table` | `ModelDef` with table, columns, types, nullability, foreign keys |
| `text("...")`, `execute`, `executemany`, `exec_driver_sql`, `fetch*`, `read_sql*` with a literal or a module constant | SQL parsed; tables and columns extracted, with roles (select, where, join, order, write) |
| `select(User.email)`, `query(User)`, `update`/`delete`/`insert`, `filter_by`, `.values(...)`, `User(email=...)`, `User.email` | ORM references |
| Attribute access on variables whose model type is inferable (annotation or assignment) | References marked `INFERRED` |
| Calls between functions and methods | Conservative name/type call graph used for *transitive callers* (always `INFERRED`) |

## What is not resolved (reported as `UNRESOLVED`)

f-strings and concatenation that build SQL, SQL passed as a function argument (`run(session, sql)`), table names from variables, string formatting,
reflection, dynamic attribute access, query builders other than SQLAlchemy, and any non-Python source. Unresolved SQL on a table makes findings on that table
`UNVERIFIED` rather than `LOW`; it is counted and listed (SS-R015). The demo repository deliberately avoids dynamic SQL so that scenarios are decisive; the
`tests/fixtures/repos/dynamic` fixture exercises the unresolved path.

## Confidence

| Confidence | Meaning |
|---|---|
| `DIRECT` | Resolved statically from a literal or declared model |
| `INFERRED` | Relies on a heuristic (instance attribute type, name-based call resolution) |
| `UNRESOLVED` | Could not be determined; shown, never dropped |

## Layered graph

`GET /analyses/{id}/dependency-graph` returns Database -> Table -> Column -> Application model -> Repository function -> Service function. Only relationships that
were found are present (nothing is added to fill layers). Edges carry `confidence`; the UI draws `DIRECT` solid and the others dashed. Selecting a node lists every reference
with file, line, function, snippet and confidence. Graphs larger than 600 nodes are truncated and say so.

## Accuracy limits

Heuristic edges can be wrong in both directions (a missed caller; a name collision). Findings built only on `INFERRED` references are labelled so, and the sandbox
`PREPARE` check (when run) is an independent confirmation for literal SQL: for the demo, the static references and the database's own errors agree (`crosscheck: MATCH`).
