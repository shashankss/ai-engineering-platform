import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { api, ApiError } from "../api/client";
import { Badge } from "../components/Badge";

export function PortfolioPage() {
  const overview = useQuery({ queryKey: ["overview"], queryFn: api.overview });
  const projects = useQuery({ queryKey: ["projects"], queryFn: () => api.listProjects() });
  const [showNew, setShowNew] = useState(false);
  const o = overview.data;
  const active = o ? Object.entries(o.projects_by_status)
    .filter(([s]) => !["completed", "cancelled"].includes(s)).reduce((a, [, n]) => a + n, 0) : 0;

  return (
    <>
      <div className="page-head">
        <h1>Portfolio</h1>
        <button onClick={() => setShowNew((v) => !v)}>{showNew ? "Close" : "New project"}</button>
      </div>
      {showNew && <NewProjectForm onDone={() => setShowNew(false)} />}
      <section className="tiles" aria-label="Portfolio summary">
        <Tile label="Active projects" value={active} />
        <Tile label="Completed" value={o?.projects_by_status.completed ?? 0} />
        <Tile label="Pending approvals" value={o?.pending_approvals ?? 0} />
        <Tile label="Blocked tasks" value={o?.blocked_tasks ?? 0} />
        <Tile label="Agent executions running" value={o?.active_executions ?? 0} />
      </section>
      <section className="card">
        <h2>Projects</h2>
        {projects.isLoading && <p>Loading…</p>}
        {projects.error && <p className="error">Could not load projects.</p>}
        {projects.data && projects.data.items.length === 0 && <p className="muted">No projects yet. Submit a requirement to start one.</p>}
        {projects.data && projects.data.items.length > 0 && (
          <table>
            <thead><tr><th>Name</th><th>Status</th><th>Health</th><th>Budget</th><th>Spent</th><th>Created</th></tr></thead>
            <tbody>
              {projects.data.items.map((p) => (
                <tr key={p.id}>
                  <td><Link to={`/projects/${p.id}`}>{p.name}</Link></td>
                  <td><Badge value={p.status} /></td>
                  <td><Badge value={p.health} kind="health" /></td>
                  <td>{p.budget_usd ? `$${p.budget_usd}` : "—"}</td>
                  <td>${p.spent_usd}</td>
                  <td>{new Date(p.created_at).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}

function Tile({ label, value }: { label: string; value: number }) {
  return <div className="tile"><div className="tile-value">{value}</div><div className="tile-label">{label}</div></div>;
}

function NewProjectForm({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [req, setReq] = useState("");
  const [budget, setBudget] = useState("");
  const [key] = useState(() => crypto.randomUUID());
  const m = useMutation({
    mutationFn: () => api.createProject({ name, requirement_text: req, ...(budget ? { budget_usd: budget } : {}) }, key),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["projects"] }); onDone(); },
  });
  const submit = (e: FormEvent) => { e.preventDefault(); m.mutate(); };
  return (
    <form className="card form" onSubmit={submit}>
      <h2>Submit a software requirement</h2>
      <label>Project name<input value={name} onChange={(e) => setName(e.target.value)} minLength={3} maxLength={120} required /></label>
      <label>Requirement<textarea value={req} onChange={(e) => setReq(e.target.value)} rows={8} minLength={20} required
        placeholder="Describe what should be built, who uses it and any constraints." /></label>
      <label>Budget (USD, optional)<input type="number" min="1" step="0.01" value={budget} onChange={(e) => setBudget(e.target.value)} /></label>
      {m.error && <p role="alert" className="error">{m.error instanceof ApiError ? m.error.message : "Failed"}</p>}
      <button type="submit" disabled={m.isPending}>{m.isPending ? "Submitting…" : "Create project"}</button>
    </form>
  );
}
