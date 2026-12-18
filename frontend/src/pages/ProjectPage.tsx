import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router-dom";
import { api } from "../api/client";
import { Badge } from "../components/Badge";
import { DevelopmentPanel } from "../components/DevelopmentPanel";
import { ProjectDocuments } from "../components/ProjectDocuments";
import { TaskBoard } from "../components/TaskBoard";
import { WorkflowPanel } from "../components/WorkflowPanel";
import { useLiveEvents } from "../hooks/useLiveEvents";

export function ProjectPage() {
  const { id = "" } = useParams();
  const project = useQuery({ queryKey: ["project", id], queryFn: () => api.getProject(id) });
  const timeline = useQuery({ queryKey: ["project", id, "timeline"], queryFn: () => api.timeline(id) });
  const live = useLiveEvents(id);
  const qc = useQueryClient();
  const sync = useMutation({
    mutationFn: () => api.syncNow(id),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["project", id] }),
  });

  if (project.isLoading) return <p>Loading…</p>;
  if (project.error || !project.data) return <p className="error">Project not found.</p>;
  const p = project.data;
  return (
    <>
      <div className="page-head">
        <h1>{p.name} <Badge value={p.status} /> <Badge value={p.health} kind="health" /></h1>
      </div>
      <section className="tiles">
        <div className="tile"><div className="tile-value">{p.summary.pending_approvals}</div><div className="tile-label">Pending approvals</div></div>
        <div className="tile"><div className="tile-value">{p.summary.active_executions}</div><div className="tile-label">Active executions</div></div>
        <div className="tile"><div className="tile-value">${p.spent_usd}</div><div className="tile-label">Spent of {p.budget_usd ? `$${p.budget_usd}` : "no budget"}</div></div>
      </section>
      <section className="card">
        <h2>Requirement {p.latest_requirement && <small>rev {p.latest_requirement.revision} · {p.latest_requirement.status}</small>}</h2>
        <pre className="requirement">{p.latest_requirement?.raw_text ?? "—"}</pre>
      </section>
      <WorkflowPanel projectId={id} />
      <DevelopmentPanel projectId={id} />
      <ProjectDocuments projectId={id} />
      <section className="card">
        <div className="page-head">
          <h2>Epics and tasks</h2>
          <OpenProjectStatus op={p.openproject} onSync={() => sync.mutate()} syncing={sync.isPending} />
        </div>
        <TaskBoard projectId={id} />
      </section>
      <section className="card">
        <h2>Activity <small>live: {live.status}</small></h2>
        <ul className="timeline">
          {timeline.data?.items.map((e) => (
            <li key={e.event_id}><code>{e.event_type}</code> by {e.actor_type}:{e.actor_id.slice(0, 8)} · {new Date(e.occurred_at).toLocaleString()}</li>
          ))}
        </ul>
      </section>
    </>
  );
}

function OpenProjectStatus({ op, onSync, syncing }: {
  op: { enabled: boolean; url: string | null; synced_at: string | null; sync_pending: boolean; error: string | null };
  onSync: () => void; syncing: boolean;
}) {
  if (!op.enabled) return <small className="muted">OpenProject sync not configured</small>;
  return (
    <span className="op-status">
      {op.error ? <span className="error" title={op.error}>OpenProject: sync error</span>
        : op.sync_pending ? <span className="muted">OpenProject: sync pending…</span>
        : op.url ? <a href={op.url} target="_blank" rel="noreferrer">Open in OpenProject</a>
        : <span className="muted">OpenProject: not linked</span>}
      {op.synced_at && <small className="muted"> · synced {new Date(op.synced_at).toLocaleTimeString()}</small>}
      <button className="secondary" onClick={onSync} disabled={syncing}>Sync now</button>
    </span>
  );
}
