import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import type { CIStatus, Development, TestRun } from "../api/types";

const CI_LABEL: Record<CIStatus, string> = {
  pending: "CI running",
  success: "CI passed",
  failure: "CI failed",
  neutral: "no CI result",
};

function TestRunChip({ run }: { run: TestRun }) {
  const counts = run.total != null ? ` ${run.total - (run.failed ?? 0)}/${run.total}` : "";
  return (
    <span className={`badge test-${run.status}`} title={run.head_sha ? `commit ${run.head_sha.slice(0, 8)}` : undefined}>
      {run.source} {run.status}{counts}
    </span>
  );
}

/** Development Workspace (Phase 5): linked repository, agent pull requests with CI, sandbox test runs. */
export function DevelopmentPanel({ projectId }: { projectId: string }) {
  const qc = useQueryClient();
  const dev = useQuery({
    queryKey: ["project", projectId, "development"],
    queryFn: () => api.development(projectId),
    refetchInterval: (q) => (q.state.data?.pull_requests.some((p) => p.ci_status === "pending") ? 10000 : 30000),
  });
  const [repo, setRepo] = useState("");
  const link = useMutation({
    mutationFn: () => api.linkRepository(projectId, repo.trim()),
    onSuccess: () => {
      setRepo("");
      void qc.invalidateQueries({ queryKey: ["project", projectId] });
    },
  });
  const unlink = useMutation({
    mutationFn: () => api.unlinkRepository(projectId),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["project", projectId] }),
  });
  const d: Development | undefined = dev.data;
  if (!d) return null;
  return (
    <section className="card" aria-label="Development">
      <div className="page-head">
        <h2>Development</h2>
        {d.repository ? (
          <span>
            <a href={`https://github.com/${d.repository.full_name}`} target="_blank" rel="noreferrer">
              {d.repository.full_name}
            </a>{" "}
            <small className="muted">base {d.repository.default_branch}</small>{" "}
            <button className="link" onClick={() => unlink.mutate()} disabled={unlink.isPending}>Unlink</button>
          </span>
        ) : null}
      </div>
      {!d.github_configured && <p className="muted small">GitHub is not configured on the platform (GITHUB_TOKEN).</p>}
      {!d.tools_configured && <p className="muted small">Agent tools are not configured (MCP gateway secrets).</p>}
      {!d.repository && (
        <form
          className="inline-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (repo.trim()) link.mutate();
          }}
        >
          <label>
            GitHub repository
            <input value={repo} onChange={(e) => setRepo(e.target.value)} placeholder="owner/name" aria-label="GitHub repository" />
          </label>
          <button type="submit" disabled={link.isPending || !repo.trim()}>Link repository</button>
        </form>
      )}
      {link.error && <p className="error">{(link.error as Error).message}</p>}

      <h3>Pull requests</h3>
      {d.pull_requests.length === 0 ? (
        <p className="muted">No pull requests yet. The Engineering Agent opens one per task; agents never merge.</p>
      ) : (
        <table className="grid">
          <thead>
            <tr><th>PR</th><th>Task</th><th>Branch</th><th>State</th><th>CI</th><th>Test runs</th></tr>
          </thead>
          <tbody>
            {d.pull_requests.map((pr) => (
              <tr key={pr.id}>
                <td>{pr.url ? <a href={pr.url} target="_blank" rel="noreferrer">#{pr.number}</a> : `#${pr.number}`}</td>
                <td>{pr.task_title ?? "—"}</td>
                <td><code className="small">{pr.head_branch}</code></td>
                <td><span className={`badge pr-${pr.state}`}>{pr.state}</span></td>
                <td><span className={`badge ci-${pr.ci_status}`}>{CI_LABEL[pr.ci_status]}</span></td>
                <td>{pr.test_runs.map((r) => <TestRunChip key={r.id} run={r} />)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {d.sandbox_test_runs.length > 0 && (
        <>
          <h3>Sandbox test runs</h3>
          <p>{d.sandbox_test_runs.map((r) => <TestRunChip key={r.id} run={r} />)}</p>
        </>
      )}

      {d.workspaces.length > 0 && (
        <details>
          <summary>Workspaces ({d.workspaces.filter((w) => w.status === "active").length} active)</summary>
          <ul className="small">
            {d.workspaces.map((w) => (
              <li key={w.id}><code>{w.branch}</code> · {w.status}{w.destroyed_at ? ` ${new Date(w.destroyed_at).toLocaleString()}` : ""}</li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
