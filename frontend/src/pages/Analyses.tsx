import { useState } from "react";
import { Link } from "react-router-dom";
import { Trash2 } from "lucide-react";
import { type AnalysisOut, type Page, del, get } from "../lib/api";
import { useAsync } from "../lib/hooks";
import { fmtTime } from "../lib/format";
import { Button, Empty, ErrorBox, PageHeader, Panel, SeverityBadge, Spinner, StatusPill, Table, Td } from "../components/ui";

const PAGE = 25;
export default function Analyses() {
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState("");
  const [err, setErr] = useState<string>();
  const q = useAsync(() => get<Page<AnalysisOut>>(`/analyses?limit=${PAGE}&offset=${offset}${status ? `&status=${status}` : ""}`), [offset, status]);
  const remove = async (a: AnalysisOut) => {
    if (!window.confirm(`Delete analysis "${a.name}" and all its findings, tests and events?`)) return;
    try { await del(`/analyses/${a.id}`); setErr(undefined); q.reload(); } catch (e) { setErr((e as Error).message); }
  };
  return (
    <div>
      <PageHeader title="Analyses" subtitle="Select an analysis to open its migration, dependency, risk, compatibility, investigation and report pages."
        actions={<Link to="/new" className="rounded border border-accent/60 bg-accent/15 px-2.5 py-1 text-[12px] font-medium text-accent no-underline">New analysis</Link>} />
      <div className="mb-3 flex items-center gap-2">
        <label className="text-muted" htmlFor="st">Status</label>
        <select id="st" value={status} onChange={(e) => { setOffset(0); setStatus(e.target.value); }} className="rounded border border-line2 bg-panel px-2 py-1">
          <option value="">all</option>
          {["CREATED", "PARSED", "DEPENDENCIES_ANALYZED", "ASSESSED", "TESTED", "INVESTIGATED", "FAILED"].map((s) => <option key={s}>{s}</option>)}
        </select>
      </div>
      {err && <div className="mb-3"><ErrorBox error={err} /></div>}
      {q.loading ? <Spinner /> : q.error ? <ErrorBox error={q.error} retry={q.reload} /> : q.data!.items.length === 0 ? <Empty title="No analyses match" hint="Create one with “New analysis”." /> : (
        <Panel pad={false}>
          <Table head={["Name", "Status", "Severity", "Migrations", "Repository", "Created", ""]}>
            {q.data!.items.map((a) => (
              <tr key={a.id} className="hover:bg-panel2/50">
                <Td><Link to={`/analyses/${a.id}/risk`}>{a.name}</Link></Td><Td><StatusPill s={a.status} /></Td><Td><SeverityBadge s={a.overall_severity} /></Td>
                <Td>{a.migration_count}</Td><Td mono className="max-w-[260px] truncate text-muted">{a.repository_path ?? "–"}</Td><Td className="text-muted">{fmtTime(a.created_at)}</Td>
                <Td><Button variant="ghost" title="Delete analysis" onClick={() => remove(a)}><Trash2 className="size-3.5" /></Button></Td>
              </tr>
            ))}
          </Table>
          <div className="flex items-center justify-between border-t border-line px-3 py-2 text-muted">
            <span>{q.data!.total} total</span>
            <span className="flex gap-2"><Button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</Button><Button disabled={offset + PAGE >= q.data!.total} onClick={() => setOffset(offset + PAGE)}>Next</Button></span>
          </div>
        </Panel>
      )}
    </div>
  );
}
