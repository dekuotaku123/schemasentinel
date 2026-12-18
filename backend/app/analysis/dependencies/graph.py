"""Dependency graph over analysis results: tables -> columns -> code locations -> functions -> callers."""

from __future__ import annotations

from collections import defaultdict, deque

from pydantic import BaseModel, Field

from app.analysis.dependencies.models import CodeDependency, RepoAnalysis


class GraphNode(BaseModel):
    id: str
    kind: str  # table | column | function | file
    label: str
    meta: dict = Field(default_factory=dict)


class GraphEdge(BaseModel):
    source: str
    target: str
    kind: str  # reads | writes | defines | contains | calls | references
    confidence: str = "DIRECT"
    meta: dict = Field(default_factory=dict)


class DependencyGraph(BaseModel):
    nodes: list[GraphNode] = Field(default_factory=list)
    edges: list[GraphEdge] = Field(default_factory=list)


class ImpactedFunction(BaseModel):
    function_id: str
    file: str
    qualname: str
    line: int
    distance: int  # 0 = direct dependency, N = transitive caller depth
    via: list[str] = Field(default_factory=list)  # call path function ids (callee first)
    dependencies: list[str] = Field(default_factory=list)  # dep_ids (only for distance 0)
    confidence: str = "DIRECT"


def _kind(op: str) -> str:
    return {"SELECT": "reads", "INSERT": "writes", "UPDATE": "writes", "DELETE": "writes", "MODEL_DEFINITION": "defines",
            "FOREIGN_KEY": "references"}.get(op, "references")


def build_graph(analysis: RepoAnalysis) -> DependencyGraph:
    nodes: dict[str, GraphNode] = {}
    edges: dict[tuple[str, str, str], GraphEdge] = {}

    def node(i: str, kind: str, label: str, **meta: object) -> None:
        nodes.setdefault(i, GraphNode(id=i, kind=kind, label=label, meta=dict(meta)))

    for f in analysis.functions:
        node(f"fn:{f.function_id}", "function", f.qualname, file=f.file, line=f.line)
    for d in analysis.dependencies:
        if not d.table:
            continue
        t = f"table:{d.schema_name}.{d.table}"
        node(t, "table", f"{d.schema_name}.{d.table}")
        src = f"fn:{d.function_id}" if d.function_id else f"file:{d.file}"
        if d.function_id and src not in nodes:
            node(src, "function", d.function or "?", file=d.file, line=d.line)
        if not d.function_id:
            node(src, "file", d.file)
        targets = [t]
        for c in d.columns:
            if c == "*":
                continue
            cid = f"column:{d.schema_name}.{d.table}.{c}"
            node(cid, "column", f"{d.table}.{c}")
            edges.setdefault((t, cid, "contains"), GraphEdge(source=t, target=cid, kind="contains"))
            targets.append(cid)
        for tg in targets:
            k = (src, tg, _kind(d.operation))
            if k not in edges:
                edges[k] = GraphEdge(source=src, target=tg, kind=k[2], confidence=d.confidence, meta={"deps": [d.dep_id]})
            else:
                edges[k].meta["deps"].append(d.dep_id)
                if d.confidence == "DIRECT":
                    edges[k].confidence = "DIRECT"
    for e in analysis.call_edges:
        edges[(f"fn:{e.caller}", f"fn:{e.callee}", "calls")] = GraphEdge(
            source=f"fn:{e.caller}", target=f"fn:{e.callee}", kind="calls", confidence="INFERRED" if e.resolution == "UNIQUE_NAME" else "DIRECT",
            meta={"resolution": e.resolution, "line": e.line})
    return DependencyGraph(nodes=list(nodes.values()), edges=list(edges.values()))


def impacted_functions(analysis: RepoAnalysis, deps: list[CodeDependency], max_depth: int = 6) -> list[ImpactedFunction]:
    """Functions containing the given dependencies, plus their transitive callers (breadth-first)."""
    finfo = {f.function_id: f for f in analysis.functions}
    callers: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for e in analysis.call_edges:
        callers[e.callee].append((e.caller, e.resolution))
    direct: dict[str, list[str]] = defaultdict(list)
    for d in deps:
        if d.function_id and d.function_id in finfo:
            direct[d.function_id].append(d.dep_id)
    out: dict[str, ImpactedFunction] = {}
    q: deque[str] = deque()
    for fid, ids in direct.items():
        f = finfo[fid]
        out[fid] = ImpactedFunction(function_id=fid, file=f.file, qualname=f.qualname, line=f.line, distance=0, dependencies=sorted(set(ids)),
                                    via=[fid])
        q.append(fid)
    while q:
        cur = q.popleft()
        base = out[cur]
        if base.distance >= max_depth:
            continue
        for caller, res in callers.get(cur, []):
            if caller in out or caller not in finfo:
                continue
            f = finfo[caller]
            out[caller] = ImpactedFunction(function_id=caller, file=f.file, qualname=f.qualname, line=f.line, distance=base.distance + 1,
                                           via=[*base.via, caller], confidence="INFERRED" if (res == "UNIQUE_NAME" or base.confidence == "INFERRED") else "DIRECT")
            q.append(caller)
    return sorted(out.values(), key=lambda x: (x.distance, x.file, x.line))


LAYERS = ["database", "table", "column", "model", "repository_function", "service_function"]


def build_layered_graph(analysis: RepoAnalysis, *, table: str | None = None, max_nodes: int = 600, caller_depth: int = 3) -> dict:
    """Database -> Table -> Column -> Application model -> Repository function -> Service function (callers), for visualisation.

    Edge `confidence`: DIRECT (statically resolved), INFERRED (heuristic: instance-attribute types, name-based call resolution) or UNRESOLVED.
    Only relationships that were actually discovered are produced; nothing is added to fill the layers.
    """
    nodes: dict[str, dict] = {}
    edges: dict[tuple[str, str, str], dict] = {}

    def node(i: str, layer: str, label: str, **meta: object) -> None:
        if i not in nodes:
            nodes[i] = {"id": i, "layer": layer, "label": label, **meta}

    def edge(a: str, b: str, kind: str, conf: str = "DIRECT", **meta: object) -> None:
        k = (a, b, kind)
        if k not in edges:
            edges[k] = {"source": a, "target": b, "kind": kind, "confidence": conf, **meta}
        elif conf == "DIRECT":
            edges[k]["confidence"] = "DIRECT"

    deps = [d for d in analysis.dependencies if d.table and (table is None or d.table == table) and d.operation != "MODEL_DEFINITION"]
    node("db", "database", "Database")
    models_by_table: dict[str, list] = {}
    for m in analysis.models:
        if m.table:
            models_by_table.setdefault(m.table, []).append(m)
    tables = {d.table for d in deps} | ({t for t in models_by_table if table is None or t == table})
    for t in sorted(tables):
        tid = f"table:{t}"
        node(tid, "table", t)
        edge("db", tid, "contains")
        for m in models_by_table.get(t, []):
            mid = f"model:{m.file}::{m.class_name}"
            node(mid, "model", m.class_name, file=m.file, line=m.line)
            edge(tid, mid, "mapped_by", "DIRECT" if m.resolved else "INFERRED")
            for c in m.columns:
                cid = f"column:{t}.{c.column}"
                node(cid, "column", f"{t}.{c.column}", table=t, column=c.column)
                edge(tid, cid, "contains")
                edge(cid, mid, "mapped_attr", "DIRECT" if c.resolved else "INFERRED", attr=c.attr)
    direct_fns: dict[str, dict] = {}
    for d in deps:
        if len(nodes) >= max_nodes:
            break
        fid = d.function_id or f"{d.file}::<module>"
        fnid = f"fn:{fid}"
        node(fnid, "repository_function", d.function or "<module>", file=d.file, line=d.line)
        direct_fns[fid] = nodes[fnid]
        tid = f"table:{d.table}"
        node(tid, "table", d.table)
        edge("db", tid, "contains")
        cols = [c for c in d.columns if c != "*"]
        for c in cols:
            cid = f"column:{d.table}.{c}"
            node(cid, "column", f"{d.table}.{c}", table=d.table, column=c)
            edge(tid, cid, "contains")
            edge(cid, fnid, d.operation.lower(), d.confidence, dep_ids=[d.dep_id])
        if not cols:
            edge(tid, fnid, d.operation.lower(), d.confidence, dep_ids=[d.dep_id])
        if d.model_class:
            for m in models_by_table.get(d.table, []):
                if m.class_name == d.model_class:
                    edge(f"model:{m.file}::{m.class_name}", fnid, "used_by", d.confidence)
    callers: dict[str, list] = {}
    for e in analysis.call_edges:
        callers.setdefault(e.callee, []).append(e)
    frontier = list(direct_fns)
    seen = set(frontier)
    for _depth in range(caller_depth):
        nxt = []
        for callee in frontier:
            for e in callers.get(callee, []):
                if len(nodes) >= max_nodes:
                    break
                caller = e.caller
                cid = f"fn:{caller}"
                if caller not in seen:
                    seen.add(caller)
                    nxt.append(caller)
                    fi = next((f for f in analysis.functions if f.function_id == caller), None)
                    node(cid, "service_function", fi.qualname if fi else caller.split("::")[-1], file=fi.file if fi else None, line=fi.line if fi else None)
                if cid in nodes:
                    edge(f"fn:{callee}", cid, "called_by", "INFERRED" if e.resolution == "UNIQUE_NAME" else "DIRECT", line=e.line, resolution=e.resolution)
        frontier = nxt
    return {"layers": LAYERS, "nodes": list(nodes.values()), "edges": list(edges.values()), "truncated": len(nodes) >= max_nodes}
