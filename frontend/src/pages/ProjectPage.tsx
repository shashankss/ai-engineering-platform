import { useQuery } from "@tanstack/react-query";
import { useParams } from "react-router-dom";
import { api } from "../api/client";
import { Badge } from "../components/Badge";
import { useLiveEvents } from "../hooks/useLiveEvents";

export function ProjectPage() {
  const { id = "" } = useParams();
  const project = useQuery({ queryKey: ["project", id], queryFn: () => api.getProject(id) });
  const timeline = useQuery({ queryKey: ["project", id, "timeline"], queryFn: () => api.timeline(id) });
  const live = useLiveEvents(id);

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
      <section className="card">
        <h2>Epics and tasks</h2>
        <p className="muted">Tasks are created by the Supervisor and synchronised with OpenProject (Phases 2–3).</p>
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
