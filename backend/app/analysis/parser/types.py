"""PostgreSQL type normalization and type-change classification.

Normalized names follow ``format_type()`` output so statically derived and
catalog-derived schemas are comparable.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Literal

import sqlglot
from sqlglot import exp

logging.getLogger("sqlglot").setLevel(logging.ERROR)

_SERIAL = {"SERIAL": "integer", "BIGSERIAL": "bigint", "SMALLSERIAL": "smallint"}

_SIMPLE = {
    "TEXT": "text",
    "INT": "integer",
    "SMALLINT": "smallint",
    "BIGINT": "bigint",
    "TINYINT": "smallint",
    "BOOLEAN": "boolean",
    "DATE": "date",
    "UUID": "uuid",
    "JSON": "json",
    "JSONB": "jsonb",
    "BINARY": "bytea",
    "VARBINARY": "bytea",
    "BLOB": "bytea",
    "BIT": "bit",
    "VARBIT": "bit varying",
    "FLOAT": "double precision",
    "DOUBLE": "double precision",
    "REAL": "real",
    "INTERVAL": "interval",
    "MONEY": "money",
    "INET": "inet",
    "CIDR": "cidr",
    "XML": "xml",
    "NAME": "name",
    "OID": "oid",
    "TSVECTOR": "tsvector",
    "TSQUERY": "tsquery",
    "HSTORE": "hstore",
    "GEOMETRY": "geometry",
    "GEOGRAPHY": "geography",
}


def _params(dt: exp.DataType) -> list[str]:
    out = []
    for p in dt.expressions or []:
        if isinstance(p, exp.DataTypeParam):
            out.append(p.this.sql("postgres") if p.this is not None else "")
        elif isinstance(p, exp.DataType):
            continue
        else:
            out.append(p.sql("postgres"))
    return out


def is_serial(dt: exp.DataType) -> bool:
    return dt.this is not None and getattr(dt.this, "name", "") in _SERIAL


def canonical_type(dt: exp.DataType) -> str:
    """Return the PostgreSQL ``format_type`` style spelling of a SQLGlot DataType."""
    name = getattr(dt.this, "name", str(dt.this))
    params = _params(dt)
    if name in _SERIAL:
        return _SERIAL[name]
    if name == "ARRAY":
        inner = dt.expressions[0] if dt.expressions else None
        base = canonical_type(inner) if isinstance(inner, exp.DataType) else "unknown"
        return f"{base}[]"
    if name == "VARCHAR":
        return f"character varying({params[0]})" if params else "character varying"
    if name in ("CHAR", "NCHAR", "BPCHAR"):
        return f"character({params[0] if params else '1'})" if name != "BPCHAR" or params else "bpchar"
    if name in ("DECIMAL", "NUMERIC", "BIGDECIMAL"):
        return f"numeric({','.join(params)})" if params else "numeric"
    if name == "TIMESTAMP":
        return f"timestamp({params[0]}) without time zone" if params else "timestamp without time zone"
    if name in ("TIMESTAMPTZ", "TIMESTAMPLTZ"):
        return f"timestamp({params[0]}) with time zone" if params else "timestamp with time zone"
    if name == "TIME":
        return "time without time zone"
    if name == "TIMETZ":
        return "time with time zone"
    if name == "USERDEFINED":
        kind = dt.args.get("kind")
        text = kind.sql("postgres") if kind is not None else "unknown"
        text = text.strip('"')
        return text[7:] if text.lower().startswith("public.") else text
    if name == "ENUM":
        return "enum"
    if name in _SIMPLE:
        return _SIMPLE[name]
    return dt.sql("postgres").lower()


def normalize_type_string(type_sql: str) -> str:
    """Normalize a textual type such as ``VARCHAR(255)`` or ``timestamptz``."""
    try:
        tree = sqlglot.parse_one(f"CREATE TABLE _t (c {type_sql})", dialect="postgres")
        dt = tree.this.expressions[0].args["kind"]
        return canonical_type(dt)
    except Exception:  # noqa: BLE001
        s = type_sql.strip().lower()
        return s.removeprefix("public.")


@dataclass(frozen=True)
class TypeChangeInfo:
    kind: Literal["SAME", "WIDENING", "NARROWING", "CONVERSION", "UNKNOWN"]
    rewrite: Literal["NO_REWRITE_DOCUMENTED", "MAY_REWRITE"]
    explanation: str


_PARAM_RE = re.compile(r"^(?P<base>[a-z ]+?)(?:\((?P<p>[0-9, ]+)\))?(?P<arr>\[\])?(?P<tail> with(?:out)? time zone)?$")


def _parse(t: str) -> tuple[str, tuple[int, ...], bool]:
    m = _PARAM_RE.match(t.strip().lower())
    if not m:
        return t.strip().lower(), (), t.endswith("[]")
    base = (m.group("base") + (m.group("tail") or "")).strip()
    params = tuple(int(x) for x in m.group("p").replace(" ", "").split(",")) if m.group("p") else ()
    return base, params, bool(m.group("arr"))


_INT_ORDER = {"smallint": 1, "integer": 2, "bigint": 3}
_STRINGY = {"character varying", "text", "character", "bpchar"}


def classify_type_change(old: str, new: str) -> TypeChangeInfo:
    """Classify a column type change using documented PostgreSQL behaviour only.

    The classification never claims data compatibility: widening is a property of
    the types, narrowing/conversion may fail or lose data depending on stored rows.
    """
    if old == new:
        return TypeChangeInfo("SAME", "NO_REWRITE_DOCUMENTED", "type unchanged")
    ob, op, oa = _parse(old)
    nb, np_, na = _parse(new)
    if oa != na:
        return TypeChangeInfo("CONVERSION", "MAY_REWRITE", "array/non-array conversion")
    if ob == "character varying" and nb == "character varying":
        if not np_:
            return TypeChangeInfo("WIDENING", "NO_REWRITE_DOCUMENTED", "length limit removed")
        if not op:
            return TypeChangeInfo("NARROWING", "MAY_REWRITE", "adds a length limit to unbounded varchar")
        if np_[0] > op[0]:
            return TypeChangeInfo("WIDENING", "NO_REWRITE_DOCUMENTED", f"varchar length {op[0]} -> {np_[0]}")
        return TypeChangeInfo("NARROWING", "MAY_REWRITE", f"varchar length {op[0]} -> {np_[0]}")
    if ob == "character varying" and nb == "text":
        return TypeChangeInfo("WIDENING", "NO_REWRITE_DOCUMENTED", "varchar -> text")
    if ob == "text" and nb == "character varying":
        if np_:
            return TypeChangeInfo("NARROWING", "MAY_REWRITE", f"text -> varchar({np_[0]}) can truncate/fail")
        return TypeChangeInfo("WIDENING", "NO_REWRITE_DOCUMENTED", "text -> unbounded varchar")
    if ob in _INT_ORDER and nb in _INT_ORDER:
        if _INT_ORDER[nb] > _INT_ORDER[ob]:
            return TypeChangeInfo("WIDENING", "MAY_REWRITE", f"{ob} -> {nb}")
        return TypeChangeInfo("NARROWING", "MAY_REWRITE", f"{ob} -> {nb} may overflow")
    if ob == "numeric" and nb == "numeric":
        if not np_:
            return TypeChangeInfo("WIDENING", "NO_REWRITE_DOCUMENTED", "numeric precision/scale removed")
        if not op:
            return TypeChangeInfo("NARROWING", "MAY_REWRITE", "adds precision to unconstrained numeric")
        p0, s0 = op[0], (op[1] if len(op) > 1 else 0)
        p1, s1 = np_[0], (np_[1] if len(np_) > 1 else 0)
        if s1 == s0 and p1 >= p0:
            return TypeChangeInfo("WIDENING", "NO_REWRITE_DOCUMENTED", f"numeric({p0},{s0}) -> numeric({p1},{s1})")
        if s1 >= s0 and (p1 - s1) >= (p0 - s0):
            return TypeChangeInfo("WIDENING", "MAY_REWRITE", f"numeric({p0},{s0}) -> numeric({p1},{s1})")
        return TypeChangeInfo("NARROWING", "MAY_REWRITE", f"numeric({p0},{s0}) -> numeric({p1},{s1})")
    if ob in _INT_ORDER and nb == "numeric":
        return TypeChangeInfo("WIDENING", "MAY_REWRITE", f"{ob} -> numeric")
    if ob == "numeric" and nb in _INT_ORDER:
        return TypeChangeInfo("NARROWING", "MAY_REWRITE", "numeric -> integer rounds and may overflow")
    if ob in ("real", "double precision") and nb in _INT_ORDER:
        return TypeChangeInfo("NARROWING", "MAY_REWRITE", "floating point -> integer rounds")
    if ob == "real" and nb == "double precision":
        return TypeChangeInfo("WIDENING", "MAY_REWRITE", "real -> double precision")
    if ob == "double precision" and nb == "real":
        return TypeChangeInfo("NARROWING", "MAY_REWRITE", "double precision -> real loses precision")
    if {ob, nb} <= {"timestamp without time zone", "timestamp with time zone"}:
        return TypeChangeInfo("CONVERSION", "MAY_REWRITE", "timestamp <-> timestamptz changes time zone semantics")
    if ob in _STRINGY and nb not in _STRINGY:
        return TypeChangeInfo("CONVERSION", "MAY_REWRITE", f"{ob} -> {nb} requires parsing values (USING may be required)")
    if ob not in _STRINGY and nb in _STRINGY:
        return TypeChangeInfo("CONVERSION", "MAY_REWRITE", f"{ob} -> {nb} text rendering of values")
    return TypeChangeInfo("UNKNOWN", "MAY_REWRITE", f"{old} -> {new}: no documented classification")
