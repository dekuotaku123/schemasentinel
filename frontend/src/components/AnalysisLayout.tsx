import { Outlet, useParams, Link } from "react-router-dom";
import { type AnalysisOut, get } from "../lib/api";
import { useAsync } from "../lib/hooks";
import { ACTIVE } from "../lib/jobs";
import { relTime } from "../lib/format";
import { ErrorBox, Notice, Pill, SeverityBadge, Spinner, StatusPill } from "./ui";

export interface AnalysisCtx { analysis: AnalysisOut; reload: () => void }

export default function AnalysisLayout() {
  const { id } = useParams();
  const a = useAsync(() => get<AnalysisOut>(`/analyses/${id}`), [id], {
    poll: (d) => (d && d.jobs.some((j) => ACTIVE.includes(j.status)) ? 1500 : false),
  });
  if (a.loading && !a.data) return <Spinner label="Loading analysis…" />;
  if (a.error && !a.data) return <ErrorBox error={a.error} retry={a.reload} />;
  const an = a.data!;
  const active = an.jobs.find((j) => ACTIVE.includes(j.status));
  return (
    <div>
      <div className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-md border border-line bg-panel px-3 py-2">
        <Link to={`/analyses/${an.id}/risk`} className="text-[14px] font-semibold text-ink no-underline">{an.name}</Link>
        <StatusPill s={an.status} />
        <SeverityBadge s={an.overall_severity} />
        {an.overall_score != null && <span className="text-muted">score {an.overall_score}</span>}
        <span className="text-muted">{an.migration_count} migration file(s)</span>
        {an.repository_path ? <span className="mono max-w-[360px] truncate text-[11px] text-muted" title={an.repository_path}>{an.repository_path}</span> : <Pill>no repository</Pill>}
        <span className="ml-auto text-[12px] text-faint">updated {relTime(an.updated_at)}</span>
      </div>
      {active && <div className="mb-3"><Notice kind="info">A <b>{active.kind}</b> job is {active.status.toLowerCase()}; this page refreshes automatically.</Notice></div>}
      {an.error && an.status === "FAILED" && <div className="mb-3"><ErrorBox error={an.error} /></div>}
      <Outlet context={{ analysis: an, reload: a.reload } satisfies AnalysisCtx} />
    </div>
  );
}
