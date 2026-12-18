import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { Badge } from "./Badge";

const STAGES: { node: string; label: string }[] = [
  { node: "intake", label: "Intake" },
  { node: "analyze", label: "Analysis" },
  { node: "srs", label: "SRS" },
  { node: "srs_approval", label: "SRS approval" },
  { node: "op_project", label: "OpenProject" },
  { node: "plan", label: "Plan" },
  { node: "arch", label: "Architecture" },
  { node: "schema", label: "Data model" },
  { node: "api", label: "API" },
  { node: "validate", label: "Supervisor review" },
  { node: "arch_approval", label: "Architecture approval" },
  { node: "done", label: "Ready for development" },
  { node: "repo", label: "Repository" },
  { node: "pick_task", label: "Next task" },
  { node: "workspace", label: "Workspace" },
  { node: "implement", label: "Implement" },
  { node: "tests", label: "Tests" },
  { node: "pr", label: "Pull request" },
  { node: "ci", label: "CI" },
  { node: "qa", label: "QA" },
  { node: "rework", label: "Rework" },
  { node: "fix", label: "Fix" },
  { node: "review", label: "Supervisor code review" },
  { node: "security_approval", label: "Security approval" },
  { node: "code_approval", label: "Code review approval" },
  { node: "escalate", label: "Escalation" },
  { node: "merge", label: "Merge" },
  { node: "task_result", label: "Task done" },
  { node: "dev_done", label: "Development round done" },
  { node: "release_start", label: "Release check" },
  { node: "release", label: "Deliverable validation" },
  { node: "release_approval", label: "Release approval" },
  { node: "deploy_approval", label: "Deployment approval" },
  { node: "deploy_prep", label: "Deployment document" },
  { node: "close", label: "Completed" },
];
const stageOf = (node: string | null) => (node ?? "").replace(/_wait$/, "");

/** Lifecycle workflow status: stage progress, what it waits for, errors and retry. */
export function WorkflowPanel({ projectId }: { projectId: string }) {
  const qc = useQueryClient();
  const wf = useQuery({
    queryKey: ["project", projectId, "workflow"],
    queryFn: () => api.workflow(projectId),
    refetchInterval: (q) => (q.state.data && ["queued", "running"].includes(q.state.data.status) ? 3000 : false),
  });
  const retry = useMutation({
    mutationFn: () => api.retryWorkflow(projectId),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["project", projectId] }),
  });
  const run = wf.data;
  if (wf.isLoading) return null;
  if (!run) {
    return (
      <section className="card">
        <div className="page-head">
          <h2>Lifecycle workflow</h2>
          <button onClick={() => retry.mutate()} disabled={retry.isPending}>Start workflow</button>
        </div>
        <p className="muted">Not started.</p>
      </section>
    );
  }
  const current = run.status === "completed" ? STAGES.length - 1 : STAGES.findIndex((s) => s.node === stageOf(run.current_node));
  return (
    <section className="card" aria-label="Lifecycle workflow">
      <div className="page-head">
        <h2>Lifecycle workflow <Badge value={run.status} /> {run.outcome && <small className="muted">{run.outcome.replace(/_/g, " ")}</small>}</h2>
        {run.status === "failed" && (
          <button onClick={() => retry.mutate()} disabled={retry.isPending}>Retry from last step</button>
        )}
      </div>
      <ol className="stages">
        {STAGES.map((s, i) => (
          <li key={s.node} className={i < current || run.status === "completed" ? "done" : i === current ? `now ${run.status}` : ""}>
            {s.label}
          </li>
        ))}
      </ol>
      {run.status === "interrupted" && run.pending_interrupt?.approval_id && (
        <p>Waiting for a human decision: <Link to={`/approvals?id=${run.pending_interrupt.approval_id}`}>review the {run.pending_interrupt.type?.toUpperCase()} approval</Link></p>
      )}
      {run.status === "interrupted" && run.pending_interrupt?.kind === "a2a" && (
        <p>Waiting for an agent: <code>{run.pending_interrupt.skill}</code> (resumes when the agent reports back)</p>
      )}
      {run.status === "interrupted" && run.pending_interrupt?.kind === "repository" && (
        <p>Waiting for a GitHub repository: link one in the Development section below.</p>
      )}
      {run.status === "interrupted" && run.pending_interrupt?.kind === "ci" && (
        <p>Waiting for CI on pull request #{run.pending_interrupt.number} (resumes when GitHub reports the result)</p>
      )}
      {run.status === "failed" && run.error && <p className="error">{run.error}</p>}
      {retry.error && <p className="error">{(retry.error as Error).message}</p>}
      <small className="muted">attempts {run.attempts}{run.finished_at && ` · finished ${new Date(run.finished_at).toLocaleString()}`}</small>
    </section>
  );
}
