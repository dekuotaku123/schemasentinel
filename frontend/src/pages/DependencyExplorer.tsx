import { useMemo, useState } from "react";
import { useOutletContext } from "react-router-dom";
import { Background, Controls, type Edge, MarkerType, type Node, ReactFlow } from "@xyflow/react";
import { type DepGraph, type DepRow, get } from "../lib/api";
import { useAsync } from "../lib/hooks";
import { useJob } from "../lib/jobs";
import type { AnalysisCtx } from "../components/AnalysisLayout";
import { Button, Empty, ErrorBox, Notice, PageHeader, Panel, Pill, Spinner, StatusPill, Table, Td } from "../components/ui";

const LAYER_LABEL: Record<string, string> = { database: "Database", table: "Table", column: "Column", model: "Application model", repository_function: "Repository function", service_function: "Service function" };
const LAYER_COLOR: Record<string, string> = { database: "#2e6bb3", table: "#2c8653", column: "#7a7266", model: "#7650c4", repository_function: "#a77d0c", service_function: "#e0592a" };
const X_GAP = 270;
const Y_GAP = 44;

function layout(g: DepGraph): Record<string, { x: number; y: number }> {
  const idx: Record<string, number> = {};
  const layers = g.layers.map((l) => g.nodes.filter((n) => n.layer === l).sort((a, b) => a.label.localeCompare(b.label)));
  layers.forEach((ls) => ls.forEach((n, i) => (idx[n.id] = i)));
  const neighbours: Record<string, string[]> = {};
  g.edges.forEach((e) => { (neighbours[e.source] ??= []).push(e.target); (neighbours[e.target] ??= []).push(e.source); });
  const layerOf: Record<string, number> = {};
  layers.forEach((ls, li) => ls.forEach((n) => (layerOf[n.id] = li)));
  for (let pass = 0; pass < 3; pass++) {
    layers.forEach((ls, li) => {
      if (li === 0) return;
      const score = (id: string) => { const ns = (neighbours[id] ?? []).filter((x) => layerOf[x] < li); return ns.length ? ns.reduce((s, x) => s + idx[x], 0) / ns.length : idx[id]; };
      ls.sort((a, b) => score(a.id) - score(b.id) || a.label.localeCompare(b.label));
      ls.forEach((n, i) => (idx[n.id] = i));
    });
  }
  const pos: Record<string, { x: number; y: number }> = {};
  layers.forEach((ls, li) => ls.forEach((n, i) => (pos[n.id] = { x: li * X_GAP, y: i * Y_GAP })));
  return pos;
}

export default function DependencyExplorer() {
  const { analysis: a, reload } = useOutletContext<AnalysisCtx>();
  const [table, setTable] = useState("");
  const [selected, setSelected] = useState<string>();
  const hasDeps = a.stages.dependencies;
  const job = useJob(() => { reload(); g.reload(); });
  const g = useAsync(() => (hasDeps ? get<DepGraph>(`/analyses/${a.id}/dependency-graph${table ? `?table=${encodeURIComponent(table)}` : ""}`) : Promise.resolve(undefined)), [a.id, hasDeps, table, a.updated_at]);
  const node = g.data?.nodes.find((n) => n.id === selected);
  const refs = useAsync(async () => {
    if (!node) return undefined;
    if (node.layer === "column") return get<{ items: DepRow[]; total: number }>(`/analyses/${a.id}/dependencies?table=${encodeURIComponent(node.table ?? "")}&column=${encodeURIComponent(node.column ?? "")}&limit=200`);
    if (node.layer === "table") return get<{ items: DepRow[]; total: number }>(`/analyses/${a.id}/dependencies?table=${encodeURIComponent(node.label)}&limit=200`);
    if (node.layer.endsWith("function") && node.file) return get<{ items: DepRow[]; total: number }>(`/analyses/${a.id}/dependencies?file=${encodeURIComponent(node.file)}&limit=200`);
    return undefined;
  }, [node?.id]);
  const tables = useMemo(() => (g.data ? g.data.nodes.filter((n) => n.layer === "table").map((n) => n.label).sort() : []), [g.data]);

  const { nodes, edges } = useMemo(() => {
    if (!g.data) return { nodes: [] as Node[], edges: [] as Edge[] };
    const pos = layout(g.data);
    const near = new Set<string>();
    if (selected) { near.add(selected); g.data.edges.forEach((e) => { if (e.source === selected || e.target === selected) { near.add(e.source); near.add(e.target); } }); }
    const ns: Node[] = g.data.nodes.map((n) => ({
      id: n.id, position: pos[n.id], data: { label: n.label }, draggable: false,
      style: { background: "#fcfaf4", color: "#1f1c18", border: `1px solid ${LAYER_COLOR[n.layer]}`, borderRadius: 4, fontSize: 11, padding: "3px 8px", width: 220, opacity: selected && !near.has(n.id) ? 0.25 : 1,
        boxShadow: n.id === selected ? `0 0 0 2px ${LAYER_COLOR[n.layer]}` : undefined },
      sourcePosition: "right" as never, targetPosition: "left" as never,
    }));
    const es: Edge[] = g.data.edges.map((e, i) => {
      const inferred = e.confidence !== "DIRECT";
      const on = !selected || e.source === selected || e.target === selected;
      return { id: `${i}`, source: e.source, target: e.target, label: ["contains", "mapped_attr", "mapped_by"].includes(e.kind) ? undefined : e.kind, labelStyle: { fontSize: 9, fill: "#5f584d" }, labelBgStyle: { fill: "#f4f0e6" },
        style: { stroke: e.confidence === "UNRESOLVED" ? "#7650c4" : inferred ? "#a77d0c" : "#958b7b", strokeDasharray: inferred ? "5 4" : undefined, strokeWidth: selected && on ? 1.8 : 1, opacity: on ? 1 : 0.15 },
        markerEnd: { type: MarkerType.ArrowClosed, width: 12, height: 12, color: inferred ? "#a77d0c" : "#958b7b" } };
    });
    return { nodes: ns, edges: es };
  }, [g.data, selected]);

  if (!a.repository_path) return <Empty title="This analysis has no repository" hint="Create the analysis with a repository path to map application dependencies." />;
  return (
    <div>
      <PageHeader title="Dependency explorer" subtitle="Static (AST) analysis of the repository: nothing was imported or executed."
        actions={<Button variant="primary" busy={job.running} onClick={() => job.start(`/analyses/${a.id}/dependencies`)}>{hasDeps ? "Re-scan repository" : "Scan repository"}</Button>} />
      {job.error && <div className="mb-3"><ErrorBox error={job.error} /></div>}
      {job.job?.status === "FAILED" && <div className="mb-3"><ErrorBox error={job.job.error ?? "scan failed"} /></div>}
      {!hasDeps ? <Empty title="Dependencies have not been analysed" hint="Scan the repository to map tables and columns to application models, repository functions and their callers." /> : g.loading ? <Spinner /> : g.error ? <ErrorBox error={g.error} retry={g.reload} /> : g.data!.nodes.length <= 1 ? (
        <Empty title="No database dependencies were found" hint="The scan completed but found no code that touches database objects (Python only is analysed)." />
      ) : (
        <div className="grid gap-4 xl:grid-cols-[1fr_560px]">
          <Panel title="Database → Table → Column → Model → Repository function → Service function" pad={false}
            actions={<select aria-label="Table filter" className="rounded border border-line2 bg-panel px-2 py-1 text-[12px]" value={table} onChange={(e) => { setTable(e.target.value); setSelected(undefined); }}><option value="">all tables</option>{tables.map((t) => <option key={t}>{t}</option>)}</select>}>
            <div className="flex flex-wrap gap-3 border-b border-line px-3 py-1.5 text-[11px] text-muted">
              {g.data!.layers.map((l) => <span key={l} className="flex items-center gap-1"><i className="inline-block size-2 rounded-sm" style={{ background: LAYER_COLOR[l] }} />{LAYER_LABEL[l]}</span>)}
              <span className="ml-auto flex items-center gap-3"><span><b className="text-faint">───</b> confirmed (statically resolved)</span><span><b className="text-sev-medium">- - -</b> inferred (heuristic)</span></span>
            </div>
            <div style={{ height: "68vh" }}>
              <ReactFlow nodes={nodes} edges={edges} fitView minZoom={0.2} nodesDraggable={false} nodesConnectable={false} proOptions={{ hideAttribution: true }}
                onNodeClick={(_, n) => setSelected(n.id)} onPaneClick={() => setSelected(undefined)}>
                <Background color="#d8cfbd" gap={24} /><Controls showInteractive={false} />
              </ReactFlow>
            </div>
            {g.data!.truncated && <div className="border-t border-line p-2 text-sev-medium">The graph was truncated; filter by table to see everything.</div>}
          </Panel>
          <Panel title={node ? `${LAYER_LABEL[node.layer]}: ${node.label}` : "References"}>
            {!node ? <p className="text-muted">Select a table, column or function in the graph to see every discovered application reference. Edges are <b>confirmed</b> when resolved statically and <b>inferred</b> when they rely on heuristics (instance attribute types, name-based call resolution).</p> : (
              <div className="space-y-2">
                {node.file && <div className="mono text-[12px]">{node.file}{node.line ? `:${node.line}` : ""}</div>}
                {refs.loading ? <Spinner /> : refs.error ? <ErrorBox error={refs.error} /> : !refs.data ? <p className="text-muted">Relationship node; select a column, table or function for code references.</p> : refs.data.items.length === 0 ? <p className="text-muted">No references recorded.</p> : (
                  <>
                    <div className="text-muted">{refs.data.total} reference(s)</div>
                    <Table head={["Location", "Use", "Confidence"]} dense>
                      {refs.data.items.map((d) => (
                        <tr key={d.dep_id}><Td mono>{d.file}:{d.line}<div className="text-muted">{d.function ?? "<module>"}</div></Td><Td>{d.kind}<div className="mono max-w-[180px] truncate text-[11px] text-faint" title={d.snippet}>{d.snippet}</div></Td>
                          <Td><StatusPill s={d.confidence} />{d.confidence !== "DIRECT" && <div className="mt-1"><Pill t={d.confidence === "UNRESOLVED" ? "unv" : "warn"}>{d.confidence === "UNRESOLVED" ? "unresolved" : "inferred"}</Pill></div>}</Td></tr>
                      ))}
                    </Table>
                  </>
                )}
              </div>
            )}
          </Panel>
        </div>
      )}
      {hasDeps && <div className="mt-3"><Notice kind="info">Dynamic SQL and attribute-type inference cannot always be resolved statically: such dependencies are shown as inferred or unresolved, never silently dropped.</Notice></div>}
    </div>
  );
}

