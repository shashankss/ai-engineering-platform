import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { Execution, WorkflowRun } from "../api/types";
import { Badge } from "./Badge";

type Actor = "supervisor" | "engineering" | "you" | "platform" | "ci";
interface Step { node: string; label: string; actor: Actor; what: string; optional?: boolean }
interface Phase { key: string; label: string; repeats?: string; steps: Step[] }

const ACTOR_LABEL: Record<Actor, string> = {
  supervisor: "Supervisor agent",
  engineering: "Engineering agent",
  you: "You",
  platform: "Platform",
  ci: "GitHub CI",
};

/** The lifecycle graph's nodes in order, grouped into phases, with who does each step and what it means. */
export const PHASES: Phase[] = [
  {
    key: "requirements", label: "Requirements", steps: [
      { node: "intake", label: "Intake", actor: "platform", what: "Records the requirement and starts the lifecycle." },
      { node: "analyze", label: "Analysis", actor: "supervisor", what: "Reads the requirement: goals, users, scope and open questions." },
      { node: "srs", label: "SRS", actor: "supervisor", what: "Writes the Software Requirements Specification with acceptance criteria." },
      { node: "srs_approval", label: "SRS approval", actor: "you", what: "Review the SRS: approve it, or ask for changes." },
    ],
  },
  {
    key: "planning", label: "Planning", steps: [
      { node: "op_project", label: "Jira", actor: "platform", what: "Sets up the project's label in Jira so tasks can sync." },
      { node: "plan", label: "Plan", actor: "supervisor", what: "Breaks the SRS into epics, stories and tasks (synced to Jira)." },
    ],
  },
  {
    key: "design", label: "Design", steps: [
      { node: "arch", label: "Architecture", actor: "engineering", what: "Designs the components and how they fit together." },
      { node: "schema", label: "Data model", actor: "engineering", what: "Designs the data model." },
      { node: "api", label: "API", actor: "engineering", what: "Writes the API specification." },
      { node: "validate", label: "Supervisor review", actor: "supervisor", what: "Checks the design against the SRS; may send it back for revision." },
      { node: "arch_approval", label: "Architecture approval", actor: "you", what: "Review the architecture, data model and API: approve or ask for changes." },
      { node: "done", label: "Ready for development", actor: "platform", what: "Design approved; development can start." },
    ],
  },
  {
    key: "development", label: "Development", repeats: "repeats for each task", steps: [
      { node: "repo", label: "Repository", actor: "platform", what: "Links the GitHub repository to the project." },
      { node: "pick_task", label: "Next task", actor: "platform", what: "Picks the next task whose dependencies are done." },
      { node: "workspace", label: "Workspace", actor: "platform", what: "Prepares an isolated sandbox with a branch for the task." },
      { node: "implement", label: "Implement", actor: "engineering", what: "Writes the code in the sandbox." },
      { node: "tests", label: "Tests", actor: "engineering", what: "Writes and runs the unit tests." },
      { node: "pr", label: "Pull request", actor: "engineering", what: "Pushes the branch and opens a pull request." },
      { node: "ci", label: "CI", actor: "ci", what: "GitHub Actions runs the tests on the pull request." },
    ],
  },
  {
    key: "quality", label: "Quality and review", repeats: "repeats for each task", steps: [
      { node: "qa", label: "QA", actor: "platform", what: "Checks the CI and test results." },
      { node: "rework", label: "Rework", actor: "platform", what: "Files a bug task for the failure.", optional: true },
      { node: "fix", label: "Fix", actor: "engineering", what: "Fixes the failure and pushes again.", optional: true },
      { node: "review", label: "Supervisor code review", actor: "supervisor", what: "Reviews the code against the acceptance criteria." },
      { node: "security_approval", label: "Security approval", actor: "you", what: "Decide on a security finding from the review.", optional: true },
      { node: "code_approval", label: "Code review approval", actor: "you", what: "Review the pull request, CI and the Supervisor's findings: approve to merge." },
      { node: "escalate", label: "Escalation", actor: "you", what: "The fix limit was reached: decide how to go on.", optional: true },
      { node: "merge", label: "Merge", actor: "platform", what: "Merges the approved pull request (agents never merge)." },
      { node: "task_result", label: "Task done", actor: "platform", what: "Marks the task done, in Jira too." },
      { node: "dev_done", label: "Development round done", actor: "platform", what: "Every task in this round is finished." },
    ],
  },
  {
    key: "release", label: "Release", steps: [
      { node: "release_start", label: "Release check", actor: "platform", what: "Checks that every task is done." },
      { node: "release", label: "Deliverable validation", actor: "supervisor", what: "Validates the deliverable and writes the release notes." },
      { node: "release_approval", label: "Release approval", actor: "you", what: "Approve the release." },
      { node: "deploy_approval", label: "Deployment approval", actor: "you", what: "Approve the deployment." },
      { node: "deploy_prep", label: "Deployment document", actor: "platform", what: "Writes the deployment document." },
      { node: "close", label: "Completed", actor: "platform", what: "The project is complete." },
    ],
  },
];

const STEPS = PHASES.flatMap((p) => p.steps);
const stageOf = (node: string | null) => (node ?? "").replace(/_wait$/, "");
const ACTIVE: WorkflowRun["status"][] = ["queued", "running", "interrupted"];

export function formatDuration(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

type StepState = "done" | "now" | "failed" | "waiting" | "passed" | "todo";

/** Lifecycle workflow: phases and steps as a tree, what is happening now, who does it, and for how long. */
export function WorkflowPanel({ projectId }: { projectId: string }) {
  const qc = useQueryClient();
  const wf = useQuery({
    queryKey: ["project", projectId, "workflow"],
    queryFn: () => api.workflow(projectId),
    refetchInterval: (q) => (q.state.data && ACTIVE.includes(q.state.data.status) ? 3000 : false),
  });
  const run = wf.data;
  const live = !!run && ACTIVE.includes(run.status);
  const execs = useQuery({
    queryKey: ["project", projectId, "workflow-executions"],
    queryFn: () => api.executions({ project_id: projectId }),
    enabled: !!run,
    refetchInterval: live ? 5000 : false,
  });
  const retry = useMutation({
    mutationFn: () => api.retryWorkflow(projectId),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["project", projectId] }),
  });
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!live) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [live]);
  const [open, setOpen] = useState<Record<string, boolean>>({});

  const executions = Array.isArray(execs.data) ? execs.data : [];
  const currentNode = stageOf(run?.current_node ?? null);
  const currentExec = executions.find((e) => e.workflow_node === currentNode && ["queued", "running", "waiting"].includes(e.status))
    ?? executions.find((e) => e.workflow_node === currentNode);
  const detail = useQuery({
    queryKey: ["execution", currentExec?.id],
    queryFn: () => api.execution(currentExec?.id ?? ""),
    enabled: live && !!currentExec,
    refetchInterval: live ? 5000 : false,
  });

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

  const completed = run.status === "completed";
  const currentIdx = completed ? STEPS.length : STEPS.findIndex((s) => s.node === currentNode);
  const ran = new Set(executions.map((e) => e.workflow_node));
  const stateOf = (node: string): StepState => {
    const i = STEPS.findIndex((s) => s.node === node);
    if (completed || i < currentIdx) return STEPS[i]?.optional && !ran.has(node) ? "passed" : "done";
    if (i === currentIdx) {
      if (run.status === "failed" || run.status === "cancelled") return "failed";
      const needsYou = !!run.pending_interrupt?.approval_id || run.pending_interrupt?.kind === "repository";
      return run.status === "interrupted" && needsYou ? "waiting" : "now";
    }
    return "todo";
  };
  const phaseState = (p: Phase): StepState => {
    const states = p.steps.map((s) => stateOf(s.node));
    const active = states.find((s) => s === "now" || s === "waiting" || s === "failed");
    if (active) return active;
    if (states.every((s) => s === "done" || s === "passed")) return "done";
    return "todo";
  };

  /** Time spent per step, from the agent executions that ran it (all attempts). */
  const spent = (node: string) => {
    const mine = executions.filter((e) => e.workflow_node === node && e.started_at && e.finished_at);
    if (!mine.length) return null;
    const ms = mine.reduce((sum, e) => sum + (Date.parse(e.finished_at ?? "") - Date.parse(e.started_at ?? "")), 0);
    const attempts = Math.max(...mine.map((e) => e.attempt));
    return `${formatDuration(ms)}${attempts > 1 ? ` · ${attempts} tries` : ""}`;
  };

  const currentStep = STEPS[currentIdx];
  const doneCount = STEPS.filter((s) => ["done", "passed"].includes(stateOf(s.node))).length;

  return (
    <section className="card" aria-label="Lifecycle workflow">
      <div className="page-head">
        <h2>Lifecycle workflow <Badge value={run.status} /> {run.outcome && <small className="muted">{run.outcome.replace(/_/g, " ")}</small>}</h2>
        {run.status === "failed" && (
          <button onClick={() => retry.mutate()} disabled={retry.isPending}>Retry from last step</button>
        )}
      </div>
      <div className="wf-progress" role="progressbar" aria-label="Workflow progress" aria-valuemin={0} aria-valuemax={STEPS.length} aria-valuenow={doneCount}>
        <span style={{ width: `${(100 * doneCount) / STEPS.length}%` }} />
      </div>

      {currentStep && !completed && (
        <NowBox step={currentStep} run={run} exec={currentExec} llmCalls={detail.data?.llm_calls?.length}
          lastTool={detail.data?.tool_invocations?.at(-1)?.tool} toolCalls={detail.data?.tool_invocations?.length} now={now} />
      )}
      {completed && <p className="wf-now done">All steps finished.</p>}

      <ol className="wf-tree">
        {PHASES.map((p) => {
          const ps = phaseState(p);
          const expanded = open[p.key] ?? (ps === "now" || ps === "waiting" || ps === "failed");
          const finished = p.steps.filter((s) => ["done", "passed"].includes(stateOf(s.node))).length;
          return (
            <li key={p.key} className={`wf-phase ${ps}`}>
              <button type="button" className="wf-phase-head" aria-expanded={expanded}
                onClick={() => setOpen((o) => ({ ...o, [p.key]: !expanded }))}>
                <StateIcon state={ps} />
                <span className="wf-phase-name">{p.label}</span>
                <small className="muted">{finished}/{p.steps.length}{p.repeats ? ` · ${p.repeats}` : ""}</small>
                <span className="wf-caret" aria-hidden>{expanded ? "▾" : "▸"}</span>
              </button>
              {expanded && (
                <ol className="wf-steps">
                  {p.steps.map((s) => {
                    const st = stateOf(s.node);
                    const took = st === "done" ? spent(s.node) : null;
                    return (
                      <li key={s.node} className={`wf-step ${st}`} aria-current={st === "now" || st === "waiting" ? "step" : undefined}>
                        <StateIcon state={st} />
                        <div>
                          <span className="wf-step-name">{s.label}</span>
                          <span className={`wf-actor ${s.actor}`}>{ACTOR_LABEL[s.actor]}</span>
                          {s.optional && <small className="muted"> only if needed</small>}
                          {took && <small className="muted"> · {took}</small>}
                          <div className="wf-what">{st === "passed" ? "Not needed." : s.what}</div>
                        </div>
                      </li>
                    );
                  })}
                </ol>
              )}
            </li>
          );
        })}
      </ol>

      {run.status === "failed" && run.error && <p className="error">{run.error}</p>}
      {retry.error && <p className="error">{(retry.error as Error).message}</p>}
      <small className="muted">attempts {run.attempts}{run.finished_at && ` · finished ${new Date(run.finished_at).toLocaleString()}`}</small>
    </section>
  );
}

function StateIcon({ state }: { state: StepState }) {
  const icon = { done: "✓", now: "", failed: "✕", waiting: "⏸", passed: "–", todo: "○" }[state];
  return <span className={`wf-icon ${state}`} aria-label={state}>{icon}</span>;
}

/** What is happening right now: who works on which step, for how long, and what they last did. */
function NowBox({ step, run, exec, llmCalls, toolCalls, lastTool, now }: {
  step: Step; run: WorkflowRun; exec?: Execution; llmCalls?: number; toolCalls?: number; lastTool?: string; now: number;
}) {
  const pending = run.pending_interrupt;
  const since = exec?.started_at ?? run.updated_at;
  const elapsed = since ? formatDuration(now - Date.parse(since)) : null;
  const failed = run.status === "failed" || run.status === "cancelled";
  const waitingOnYou = run.status === "interrupted" && (!!pending?.approval_id || pending?.kind === "repository");
  return (
    <div className={`wf-now ${failed ? "failed" : waitingOnYou ? "waiting" : "now"}`}>
      <div className="wf-now-head">
        <strong>{failed ? `Stopped at: ${step.label}` : `Now: ${step.label}`}</strong>
        {elapsed && !failed && <span className="muted">{waitingOnYou ? `waiting ${elapsed}` : `running ${elapsed}`}</span>}
      </div>
      <div>{exec?.agent_name ?? ACTOR_LABEL[step.actor]}: {step.what}</div>
      {exec && (
        <div className="muted wf-now-meta">
          <code>{exec.skill}</code>
          {exec.model && <> · {exec.model}</>}
          {exec.attempt > 1 && <> · attempt {exec.attempt}</>}
          {llmCalls !== undefined && <> · {llmCalls} model call{llmCalls === 1 ? "" : "s"}</>}
          {toolCalls ? <> · {toolCalls} tool call{toolCalls === 1 ? "" : "s"}{lastTool && <>, last <code>{lastTool}</code></>}</> : null}
          {" · "}<Link to="/history">details</Link>
        </div>
      )}
      {run.status === "interrupted" && pending?.approval_id && (
        <p>Waiting for a human decision: <Link to={`/approvals?id=${pending.approval_id}`}>review the {pending.type?.toUpperCase()} approval</Link></p>
      )}
      {run.status === "interrupted" && pending?.kind === "a2a" && (
        <p className="muted">Waiting for an agent: <code>{pending.skill}</code> (resumes when the agent reports back). Free models can take a few minutes per step.</p>
      )}
      {run.status === "interrupted" && pending?.kind === "repository" && (
        <p>Waiting for a GitHub repository: link one in the Development section below.</p>
      )}
      {run.status === "interrupted" && pending?.kind === "ci" && (
        <p>Waiting for CI on pull request #{pending.number} (resumes when GitHub reports the result)</p>
      )}
    </div>
  );
}
