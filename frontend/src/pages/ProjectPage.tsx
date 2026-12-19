import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router-dom";
import { api } from "../api/client";
import type { ProjectDetail } from "../api/types";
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
          <JiraStatus jira={p.jira} onSync={() => sync.mutate()} syncing={sync.isPending} />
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

function JiraStatus({ jira, onSync, syncing }: {
  jira: ProjectDetail["jira"];
  onSync: () => void; syncing: boolean;
}) {
  if (!jira.enabled) return <small className="muted">Jira sync not configured</small>;
  return (
    <span className="op-status">
      {jira.error ? <span className="error" title={jira.error}>Jira: sync error</span>
        : jira.sync_pending ? <span className="muted">Jira: sync pending…</span>
        : jira.url ? <a href={jira.url} target="_blank" rel="noreferrer">Open in Jira{jira.label ? ` (${jira.label})` : ""}</a>
        : <span className="muted">Jira: not linked</span>}
      {jira.synced_at && <small className="muted"> · synced {new Date(jira.synced_at).toLocaleTimeString()}</small>}
      <button className="secondary" onClick={onSync} disabled={syncing}>Sync now</button>
    </span>
  );
}
