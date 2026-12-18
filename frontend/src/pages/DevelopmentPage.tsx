import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";

const CI_LABEL: Record<string, string> = { pending: "CI running", success: "CI passed", failure: "CI failed", neutral: "no CI result" };

/** Development Workspace: every agent pull request across projects, with CI and test evidence. */
export function DevelopmentPage() {
  const [state, setState] = useState("");
  const prs = useQuery({ queryKey: ["pull-requests", state], queryFn: () => api.pullRequests(state || undefined), refetchInterval: 15000 });
  return (
    <>
      <div className="page-head">
        <h1>Development Workspace</h1>
        <select aria-label="State" value={state} onChange={(e) => setState(e.target.value)}>
          <option value="">All pull requests</option>
          <option value="open">Open</option>
          <option value="merged">Merged</option>
          <option value="closed">Closed</option>
        </select>
      </div>
      <section className="card">
        {prs.data?.length === 0 && <p className="muted">No pull requests yet. Each task's PR appears here once the Engineering Agent opens it.</p>}
        {prs.data && prs.data.length > 0 && (
          <table className="grid">
            <thead><tr><th>Project</th><th>PR</th><th>Task</th><th>Branch</th><th>State</th><th>CI</th><th>Tests</th></tr></thead>
            <tbody>
              {prs.data.map((pr) => (
                <tr key={pr.id}>
                  <td>{pr.project_id ? <Link to={`/projects/${pr.project_id}`}>{pr.project_name}</Link> : "—"}</td>
                  <td>{pr.url ? <a href={pr.url} target="_blank" rel="noreferrer">#{pr.number}</a> : `#${pr.number}`}</td>
                  <td>{pr.task_title ?? "—"}</td>
                  <td><code className="small">{pr.head_branch}</code></td>
                  <td><span className={`badge pr-${pr.state}`}>{pr.state}</span></td>
                  <td><span className={`badge ci-${pr.ci_status}`}>{CI_LABEL[pr.ci_status]}</span></td>
                  <td className="small">{pr.test_runs.length ? pr.test_runs.map((r) => `${r.source} ${r.status}`).join(", ") : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}
