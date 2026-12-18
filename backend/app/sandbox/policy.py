"""Execution safety policy for the sandbox.

This module is deliberately independent of SQLGlot / the migration parser: it has its own
PostgreSQL-aware lexer and an allowlist-first decision procedure.  SQLGlot is a convenience
parser, not a security boundary.

Verdicts
--------
ALLOW          the statement matches an allowed form and no denied construct was found
BLOCK          a known-dangerous construct (COPY ... PROGRAM, ALTER SYSTEM, role administration, ...)
MANUAL_REVIEW  not recognised, or procedural / privileged and therefore never auto-executed

Anything that is not positively recognised is NOT executed.  The runner additionally sends every
statement through ``cursor.execute(sql, prepare=True)``, which PostgreSQL rejects when the text
contains more than one command, so a lexer/server disagreement fails closed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

MAX_STATEMENT_BYTES = 262_144
MAX_STATEMENTS = 5_000


class Verdict(str, Enum):
    ALLOW = "ALLOW"
    BLOCK = "BLOCK"
    MANUAL_REVIEW = "MANUAL_REVIEW"


# ---------------------------------------------------------------------------------------------------------------
# lexer
# ---------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Tok:
    kind: str  # WORD | QIDENT | STRING | NUMBER | PUNCT | PARAM | META
    text: str  # WORD lowercased; QIDENT unquoted content; STRING raw body
    pos: int
    line: int


class LexError(ValueError):
    pass


_ID_START = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
_ID_CONT = _ID_START | set("0123456789$")


def _is_id_start(c: str) -> bool:
    return c in _ID_START or ord(c) > 127


def _is_id_cont(c: str) -> bool:
    return c in _ID_CONT or ord(c) > 127


def lex(sql: str) -> list[Tok]:
    """Tokenise PostgreSQL text.  Raises LexError on unterminated strings / comments / quoted identifiers."""
    toks: list[Tok] = []
    i, n, line = 0, len(sql), 1
    at_line_start = True
    while i < n:
        c = sql[i]
        if c == "\n":
            line += 1
            i += 1
            at_line_start = True
            continue
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "\\" and at_line_start:  # psql meta-command (never valid server SQL)
            j = sql.find("\n", i)
            j = n if j < 0 else j
            toks.append(Tok("META", sql[i:j], i, line))
            i = j
            continue
        at_line_start = False
        if c == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == "/" and sql.startswith("/*", i):
            depth, j = 1, i + 2
            while j < n and depth:
                if sql.startswith("/*", j):
                    depth, j = depth + 1, j + 2
                elif sql.startswith("*/", j):
                    depth, j = depth - 1, j + 2
                else:
                    if sql[j] == "\n":
                        line += 1
                    j += 1
            if depth:
                raise LexError("unterminated /* comment")
            i = j
            continue
        if c == "'":
            j = _scan_quoted(sql, i, "'", backslash=False)
            toks.append(Tok("STRING", sql[i + 1:j - 1], i, line))
            line += sql.count("\n", i, j)
            i = j
            continue
        if c == '"':
            j = _scan_quoted(sql, i, '"', backslash=False)
            toks.append(Tok("QIDENT", sql[i + 1:j - 1].replace('""', '"').lower(), i, line))
            line += sql.count("\n", i, j)
            i = j
            continue
        if c == "$":
            if i + 1 < n and sql[i + 1].isdigit():
                j = i + 1
                while j < n and sql[j].isdigit():
                    j += 1
                toks.append(Tok("PARAM", sql[i:j], i, line))
                i = j
                continue
            j = i + 1
            if j < n and _is_id_start(sql[j]) and sql[j] != "$":
                while j < n and (_is_id_cont(sql[j]) and sql[j] != "$"):
                    j += 1
            if j < n and sql[j] == "$":
                tag = sql[i:j + 1]
                end = sql.find(tag, j + 1)
                if end < 0:
                    raise LexError(f"unterminated dollar-quoted string {tag}")
                toks.append(Tok("STRING", sql[j + 1:end], i, line))
                line += sql.count("\n", i, end + len(tag))
                i = end + len(tag)
                continue
            toks.append(Tok("PUNCT", "$", i, line))
            i += 1
            continue
        if _is_id_start(c):
            j = i + 1
            while j < n and _is_id_cont(sql[j]):
                j += 1
            word = sql[i:j]
            lw = word.lower()
            # string prefixes: E'..' (backslash escapes), U&'..', B'..', X'..', N'..'
            if j < n and sql[j] == "'" and lw in ("e", "b", "x", "n"):
                k = _scan_quoted(sql, j, "'", backslash=(lw == "e"))
                toks.append(Tok("STRING", sql[j + 1:k - 1], i, line))
                line += sql.count("\n", i, k)
                i = k
                continue
            if lw == "u" and sql.startswith("&", j) and j + 1 < n and sql[j + 1] in "'\"":
                q = sql[j + 1]
                k = _scan_quoted(sql, j + 1, q, backslash=False)
                toks.append(Tok("STRING" if q == "'" else "QIDENT", sql[j + 2:k - 1], i, line))
                i = k
                continue
            toks.append(Tok("WORD", lw, i, line))
            i = j
            continue
        if c.isdigit() or (c == "." and i + 1 < n and sql[i + 1].isdigit()):
            j = i + 1
            while j < n and (sql[j].isalnum() or sql[j] in "._"):
                j += 1
            toks.append(Tok("NUMBER", sql[i:j], i, line))
            i = j
            continue
        toks.append(Tok("PUNCT", c, i, line))
        i += 1
    return toks


def _scan_quoted(sql: str, i: int, q: str, *, backslash: bool) -> int:
    """Index just past the closing quote of a quoted token starting at sql[i]."""
    j, n = i + 1, len(sql)
    while j < n:
        c = sql[j]
        if backslash and c == "\\":
            j += 2
            continue
        if c == q:
            if j + 1 < n and sql[j + 1] == q:
                j += 2
                continue
            return j + 1
        j += 1
    raise LexError(f"unterminated {q}-quoted token")


@dataclass
class RawStatement:
    text: str
    line_start: int
    tokens: list[Tok]


def split_statements(sql: str) -> list[RawStatement]:
    """Split on top-level semicolons using the policy lexer (not the migration parser)."""
    toks = lex(sql)
    out: list[RawStatement] = []
    cur: list[Tok] = []
    start_pos = 0
    for t in toks:
        if t.kind == "PUNCT" and t.text == ";":
            if cur:
                out.append(RawStatement(sql[cur[0].pos:t.pos].strip(), cur[0].line, cur))
            cur = []
            continue
        cur.append(t)
    if cur:
        out.append(RawStatement(sql[cur[0].pos:].strip(), cur[0].line, cur))
    del start_pos
    return out


# ---------------------------------------------------------------------------------------------------------------
# policy
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class PolicyDecision:
    verdict: Verdict
    category: str
    reason: str
    matched: list[str] = field(default_factory=list)

    @property
    def allowed(self) -> bool:
        return self.verdict == Verdict.ALLOW

    def as_dict(self) -> dict:
        return {"verdict": self.verdict.value, "category": self.category, "reason": self.reason, "matched": self.matched}


# Leading-keyword sequences that are *always blocked*, with a category.
BLOCKED_PREFIXES: list[tuple[tuple[str, ...], str, str]] = [
    (("alter", "system"), "ALTER_SYSTEM", "ALTER SYSTEM changes server configuration"),
    (("copy",), "COPY", "COPY can read/write server files or run programs (COPY ... PROGRAM)"),
    (("create", "role"), "ROLE_ADMIN", "role administration"), (("alter", "role"), "ROLE_ADMIN", "role administration"),
    (("drop", "role"), "ROLE_ADMIN", "role administration"), (("create", "user"), "ROLE_ADMIN", "role administration"),
    (("alter", "user"), "ROLE_ADMIN", "role administration"), (("drop", "user"), "ROLE_ADMIN", "role administration"),
    (("create", "group"), "ROLE_ADMIN", "role administration"), (("alter", "group"), "ROLE_ADMIN", "role administration"),
    (("drop", "group"), "ROLE_ADMIN", "role administration"),
    (("create", "database"), "DATABASE_ADMIN", "database administration"), (("drop", "database"), "DATABASE_ADMIN", "database administration"),
    (("alter", "database"), "DATABASE_ADMIN", "database administration"),
    (("create", "tablespace"), "TABLESPACE", "filesystem-backed object"), (("alter", "tablespace"), "TABLESPACE", "filesystem-backed object"),
    (("drop", "tablespace"), "TABLESPACE", "filesystem-backed object"),
    (("grant",), "PRIVILEGES", "privilege changes are not executed automatically"), (("revoke",), "PRIVILEGES", "privilege changes are not executed automatically"),
    (("reassign", "owned"), "ROLE_ADMIN", "ownership reassignment"), (("drop", "owned"), "ROLE_ADMIN", "role administration"),
    (("alter", "default", "privileges"), "PRIVILEGES", "privilege defaults"),
    (("set", "role"), "ROLE_SWITCH", "switching role could escape least privilege"),
    (("set", "session", "authorization"), "ROLE_SWITCH", "switching role could escape least privilege"),
    (("set", "local", "role"), "ROLE_SWITCH", "switching role could escape least privilege"),
    (("reset", "role"), "ROLE_SWITCH", "role switching"), (("reset", "session", "authorization"), "ROLE_SWITCH", "role switching"),
    (("create", "server"), "EXTERNAL_ACCESS", "foreign server / external connection"), (("create", "foreign"), "EXTERNAL_ACCESS", "foreign data wrapper / table"),
    (("create", "user", "mapping"), "EXTERNAL_ACCESS", "foreign user mapping"), (("import", "foreign"), "EXTERNAL_ACCESS", "foreign schema import"),
    (("create", "subscription"), "EXTERNAL_ACCESS", "logical replication connection"), (("alter", "subscription"), "EXTERNAL_ACCESS", "logical replication"),
    (("create", "publication"), "REPLICATION", "logical replication"),
    (("load",), "LOAD_LIBRARY", "LOAD executes shared libraries"),
    (("security", "label"), "SECURITY_LABEL", "security labels"),
    (("create", "language"), "LANGUAGE", "procedural language installation"), (("create", "access", "method"), "LANGUAGE", "access method"),
    (("create", "event", "trigger"), "EVENT_TRIGGER", "event triggers run arbitrary code on DDL"),
    (("create", "transform"), "LANGUAGE", "transforms"),
]
# Leading sequences that need a human (procedural / privileged / unusual).
MANUAL_PREFIXES: list[tuple[tuple[str, ...], str, str]] = [
    (("do",), "PROCEDURAL_BLOCK", "anonymous code block (DO) can run arbitrary procedural code"),
    (("create", "function"), "PROCEDURAL_BLOCK", "function bodies can contain arbitrary code"), (("create", "or", "replace", "function"), "PROCEDURAL_BLOCK", "function bodies can contain arbitrary code"),
    (("create", "procedure"), "PROCEDURAL_BLOCK", "procedure bodies can contain arbitrary code"), (("create", "or", "replace", "procedure"), "PROCEDURAL_BLOCK", "procedure bodies"),
    (("create", "trigger"), "PROCEDURAL_BLOCK", "triggers execute functions"), (("create", "or", "replace", "trigger"), "PROCEDURAL_BLOCK", "triggers execute functions"),
    (("create", "constraint", "trigger"), "PROCEDURAL_BLOCK", "triggers execute functions"),
    (("call",), "PROCEDURAL_BLOCK", "CALL runs a stored procedure"), (("execute",), "PROCEDURAL_BLOCK", "EXECUTE of prepared/dynamic statement"),
    (("prepare",), "PROCEDURAL_BLOCK", "prepared statements"), (("explain",), "UNRECOGNISED", "EXPLAIN [ANALYZE] may execute the inner statement"),
    (("create", "extension"), "EXTENSION", "CREATE EXTENSION loads extension code"), (("alter", "extension"), "EXTENSION", "extension management"),
    (("drop", "extension"), "EXTENSION", "extension management"),
    (("vacuum",), "MAINTENANCE", "maintenance commands are not auto-executed"), (("reindex",), "MAINTENANCE", "maintenance commands are not auto-executed"),
    (("cluster",), "MAINTENANCE", "maintenance commands are not auto-executed"), (("refresh", "materialized"), "MAINTENANCE", "maintenance"),
    (("listen",), "UNRECOGNISED", "LISTEN/NOTIFY"), (("notify",), "UNRECOGNISED", "LISTEN/NOTIFY"), (("lock",), "UNRECOGNISED", "explicit LOCK"),
    (("discard",), "UNRECOGNISED", "DISCARD"), (("create", "rule"), "UNRECOGNISED", "rewrite rules"), (("create", "policy"), "UNRECOGNISED", "row security policies"),
]
ALLOWED_PREFIXES: list[tuple[str, ...]] = [
    ("create", "table"), ("create", "unlogged", "table"), ("create", "temp", "table"), ("create", "temporary", "table"),
    ("create", "index"), ("create", "unique", "index"), ("create", "schema"),
    ("create", "view"), ("create", "or", "replace", "view"), ("create", "materialized", "view"), ("create", "recursive", "view"), ("create", "temp", "view"),
    ("create", "type"), ("create", "sequence"), ("create", "domain"),
    ("alter", "table"), ("alter", "type"), ("alter", "index"), ("alter", "sequence"), ("alter", "view"), ("alter", "materialized", "view"),
    ("alter", "schema"), ("alter", "domain"),
    ("drop", "table"), ("drop", "index"), ("drop", "type"), ("drop", "view"), ("drop", "sequence"), ("drop", "schema"), ("drop", "materialized", "view"),
    ("drop", "domain"),
    ("insert",), ("update",), ("delete",), ("truncate",), ("merge",), ("comment", "on"), ("analyze",),
    ("begin",), ("start", "transaction"), ("commit",), ("end",), ("rollback",), ("savepoint",), ("release",),
    ("select",), ("with",), ("values",), ("table",),
]
ALLOWED_SET_VARS = {"search_path", "lock_timeout", "statement_timeout", "idle_in_transaction_session_timeout", "client_min_messages", "timezone", "time",
                    "datestyle", "intervalstyle", "client_encoding", "check_function_bodies", "row_security", "default_tablespace_never"}
# Identifier tokens (also matched when quoted or schema-qualified) that must never appear anywhere in an auto-executed statement.
DENIED_NAMES: dict[str, str] = {
    **{n: "FILESYSTEM" for n in ("pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file", "pg_ls_logdir", "pg_ls_waldir", "pg_ls_tmpdir",
                                 "pg_ls_archive_statusdir", "pg_file_write", "pg_file_rename", "pg_file_unlink", "pg_file_sync", "pg_logdir_ls",
                                 "lo_import", "lo_export", "lo_from_bytea", "lo_put", "lo_get", "lo_creat", "lo_create", "lo_open", "lo_unlink",
                                 "pg_current_logfile", "pg_hba_file_rules", "pg_ident_file_mappings", "pg_file_settings", "pg_tablespace_location")},
    **{n: "EXTERNAL_ACCESS" for n in ("dblink", "dblink_connect", "dblink_connect_u", "dblink_exec", "dblink_send_query", "dblink_open", "dblink_fetch",
                                       "dblink_get_result", "postgres_fdw_handler", "file_fdw_handler", "pg_replication_origin_create",
                                       "pg_create_logical_replication_slot", "pg_create_physical_replication_slot", "pg_logical_slot_get_changes")},
    **{n: "DYNAMIC_SQL" for n in ("query_to_xml", "query_to_xml_and_xmlschema", "query_to_xmlschema", "table_to_xml", "cursor_to_xml", "cursor_to_xmlschema",
                                   "database_to_xml", "schema_to_xml", "xpath_table")},
    **{n: "SERVER_CONTROL" for n in ("pg_terminate_backend", "pg_cancel_backend", "pg_reload_conf", "pg_rotate_logfile", "pg_promote", "pg_switch_wal",
                                      "pg_create_restore_point", "pg_backup_start", "pg_backup_stop", "pg_start_backup", "pg_stop_backup", "pg_wal_replay_pause",
                                      "pg_wal_replay_resume", "set_config", "pg_advisory_lock", "pg_advisory_xact_lock", "pg_advisory_lock_shared",
                                      "pg_try_advisory_lock", "pg_export_snapshot", "pg_import_system_collations", "pg_replication_slot_advance",
                                      "pg_drop_replication_slot", "pg_stat_reset", "pg_stat_reset_shared", "pg_stat_statements_reset", "pg_read_server_files",
                                      "pg_write_server_files", "pg_execute_server_program", "pg_checkpoint", "pg_log_backend_memory_contexts")},
    **{n: "RESOURCE_ABUSE" for n in ("pg_sleep", "pg_sleep_for", "pg_sleep_until", "generate_series_unbounded_never")},
    **{n: "CREDENTIAL_ACCESS" for n in ("pg_authid", "pg_shadow", "pg_auth_members", "pg_user_mapping", "pg_user_mappings", "pg_subscription",
                                          "pg_largeobject", "pg_largeobject_metadata")},
}
ALWAYS_BLOCK_SEQUENCES: list[tuple[tuple[str, ...], str, str]] = [
    (("owner", "to"), "ROLE_ADMIN", "OWNER TO changes ownership (role administration)"),
    (("set", "tablespace"), "TABLESPACE", "moves data to a filesystem-backed tablespace"),
]
MANUAL_SEQUENCES: list[tuple[tuple[str, ...], str]] = [
    (("security", "definer"), "SECURITY DEFINER"), (("security", "invoker"), "SECURITY INVOKER clause"),
    (("authorization",), "AUTHORIZATION clause"), (("tablespace",), "TABLESPACE clause"),
    (("row", "level", "security"), "row level security change"),
]
_AUTO_EXEC_STMT_WORDS = {"alter", "create", "drop"}  # statements where the sequences above are meaningful


def _words(toks: list[Tok]) -> list[str]:
    return [t.text for t in toks if t.kind == "WORD"]


def _lead(toks: list[Tok], k: int = 4) -> list[str]:
    out: list[str] = []
    for t in toks:
        if t.kind != "WORD":
            break
        out.append(t.text)
        if len(out) >= k:
            break
    return out


def evaluate_statement(sql: str, *, allowed_extensions: frozenset[str] = frozenset()) -> PolicyDecision:
    """Decide whether one statement may be auto-executed in the sandbox."""
    if len(sql.encode("utf-8", "replace")) > MAX_STATEMENT_BYTES:
        return PolicyDecision(Verdict.MANUAL_REVIEW, "TOO_LARGE", f"statement exceeds {MAX_STATEMENT_BYTES} bytes")
    try:
        parts = split_statements(sql)
    except LexError as ex:
        return PolicyDecision(Verdict.BLOCK, "MALFORMED", f"policy lexer rejected the text: {ex}")
    if not parts:
        return PolicyDecision(Verdict.MANUAL_REVIEW, "EMPTY", "empty statement")
    if len(parts) > 1:
        return PolicyDecision(Verdict.BLOCK, "MULTIPLE_STATEMENTS", f"{len(parts)} statements found where exactly one is expected")
    toks = parts[0].tokens
    if any(t.kind == "META" for t in toks):
        return PolicyDecision(Verdict.BLOCK, "PSQL_META", "psql meta-command (backslash) is not SQL", [t.text[:40] for t in toks if t.kind == "META"])
    if not toks or toks[0].kind != "WORD":
        return PolicyDecision(Verdict.MANUAL_REVIEW, "UNRECOGNISED", "statement does not start with a recognised keyword")
    lead = _lead(toks)

    # 1. denied identifiers / functions anywhere (also catches quoted + schema-qualified spellings)
    hits = sorted({t.text for t in toks if t.kind in ("WORD", "QIDENT") and t.text in DENIED_NAMES})
    if hits:
        cats = sorted({DENIED_NAMES[h] for h in hits})
        return PolicyDecision(Verdict.BLOCK, cats[0], f"references denied object(s): {', '.join(hits)}", hits)

    # 2. blocked statement forms
    for prefix, cat, why in BLOCKED_PREFIXES:
        if tuple(lead[:len(prefix)]) == prefix:
            return PolicyDecision(Verdict.BLOCK, cat, why, [" ".join(prefix).upper()])
    words = _words(toks)

    # 3. extensions: blocked unless explicitly allowed
    if lead[:2] == ["create", "extension"]:
        rest = [t for t in toks[2:] if t.kind in ("WORD", "QIDENT")]
        rest = [t for t in rest if t.text not in ("if", "not", "exists")]
        name = rest[0].text if rest else ""
        if name and name in allowed_extensions:
            others = [t.text for t in rest[1:] if t.text in ("from", "cascade")]
            if not others:
                return PolicyDecision(Verdict.ALLOW, "EXTENSION_ALLOWED", f"extension {name!r} is explicitly allowed for this sandbox", [name])
        return PolicyDecision(Verdict.BLOCK, "EXTENSION", f"CREATE EXTENSION {name!r} is not allowed unless explicitly enabled for the sandbox", [name])

    # 4. SET: only allow-listed variables
    if lead[:1] == ["set"] or lead[:2] == ["reset", "all"] or lead[:1] == ["reset"]:
        idx = 1
        if lead[:2] in (["set", "local"], ["set", "session"]):
            idx = 2
        var = toks[idx].text if idx < len(toks) and toks[idx].kind in ("WORD", "QIDENT") else ""
        if lead[:1] == ["set"] and var in ALLOWED_SET_VARS and not _sets_dangerous_value(toks):
            return PolicyDecision(Verdict.ALLOW, "SET", f"SET {var} is allowed")
        return PolicyDecision(Verdict.MANUAL_REVIEW, "SET", f"SET/RESET of {var or '?'} is not on the allowlist")

    # 5. manual-review forms
    for prefix, cat, why in MANUAL_PREFIXES:
        if tuple(lead[:len(prefix)]) == prefix:
            return PolicyDecision(Verdict.MANUAL_REVIEW, cat, why, [" ".join(prefix).upper()])

    # 6. allowlist
    if not any(tuple(lead[:len(p)]) == p for p in ALLOWED_PREFIXES):
        return PolicyDecision(Verdict.MANUAL_REVIEW, "UNRECOGNISED", f"'{' '.join(lead[:3]).upper()}' is not an allowlisted statement form")

    # 7. extra scrutiny of allowed forms
    if lead[0] in _AUTO_EXEC_STMT_WORDS:
        for seq, cat, why in ALWAYS_BLOCK_SEQUENCES:
            if _has_subseq(words, seq):
                return PolicyDecision(Verdict.BLOCK, cat, why, [" ".join(seq).upper()])
        for seq, why in MANUAL_SEQUENCES:
            if _has_subseq(words, seq):
                return PolicyDecision(Verdict.MANUAL_REVIEW, "PRIVILEGED_CLAUSE", why, [" ".join(seq).upper()])
    if lead[:2] == ["create", "type"] and not (_has_seq(words, "as", "enum") or _has_seq(words, "as", "range") or _has_seq(words, "as", "(")
                                                 or any(t.text == "(" for t in toks[3:5])):
        return PolicyDecision(Verdict.MANUAL_REVIEW, "UNRECOGNISED", "only CREATE TYPE ... AS ENUM / RANGE / composite is auto-executed")
    if lead[:1] in (["select"], ["with"], ["values"], ["table"]) and "into" in words and lead[:1] == ["select"]:
        pass  # SELECT ... INTO creates a table in the sandbox database only: allowed
    if lead[0] == "analyze" and len(words) > 1 and words[1] in ("verbose",):
        pass
    return PolicyDecision(Verdict.ALLOW, "ALLOWED_FORM", f"matches allowlisted form {' '.join(lead[:2]).upper()}")


def _has_seq(words: list[str], a: str, b: str) -> bool:
    return any(words[i] == a and words[i + 1] == b for i in range(len(words) - 1))


def _has_subseq(words: list[str], seq: tuple[str, ...]) -> bool:
    k = len(seq)
    return any(tuple(words[i:i + k]) == seq for i in range(len(words) - k + 1))


_TIMEOUT_VARS = {"statement_timeout", "lock_timeout", "idle_in_transaction_session_timeout"}
MAX_SET_TIMEOUT_MS = 60_000  # a migration may tighten a timeout or keep it short, never lift or disable it
_UNIT_MS = {"": 1.0, "us": 0.001, "ms": 1.0, "s": 1000.0, "min": 60_000.0, "h": 3_600_000.0, "d": 86_400_000.0}


def _sets_dangerous_value(toks: list[Tok]) -> bool:
    """True when a SET would disable or raise a timeout (0, DEFAULT, an expression, an unparsable value, or more than MAX_SET_TIMEOUT_MS).
    Other allow-listed variables are not value-checked."""
    i = 2 if len(toks) > 2 and toks[1].text in ("local", "session") else 1
    if i >= len(toks) or toks[i].text not in _TIMEOUT_VARS:
        return False
    j = i + 1
    if j < len(toks) and toks[j].text in ("=", "to"):
        j += 1
    vals = [t for t in toks[j:] if not (t.kind == "PUNCT" and t.text == ";")]
    if len(vals) != 1:
        return True
    v = vals[0]
    if v.kind == "NUMBER":
        try:
            ms = float(v.text)
        except ValueError:
            return True
    elif v.kind == "STRING":
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]*)\s*", v.text)
        if not m or m.group(2).lower() not in _UNIT_MS:
            return True
        ms = float(m.group(1)) * _UNIT_MS[m.group(2).lower()]
    else:
        return True
    return not (0 < ms <= MAX_SET_TIMEOUT_MS)


def evaluate_script(statements: list[str], *, allowed_extensions: frozenset[str] = frozenset()) -> list[PolicyDecision]:
    if len(statements) > MAX_STATEMENTS:
        return [PolicyDecision(Verdict.MANUAL_REVIEW, "TOO_MANY", f"more than {MAX_STATEMENTS} statements")] * len(statements)
    return [evaluate_statement(s, allowed_extensions=allowed_extensions) for s in statements]
