import type { Approval, CodeReview, Coverage, DeliverableReport, ReviewFinding } from "../api/types";
import { useArtifact } from "./ArchitectureView";

/** Minimum role per approval type (mirrors the platform's rule: security and deployment need an admin). */
export const REQUIRED_ROLE: Record<string, "approver" | "admin"> = { security: "admin", deployment: "admin" };
export const requiredRole = (type: string) => REQUIRED_ROLE[type] ?? "approver";
export const GOVERNANCE_TYPES = new Set(["code_review", "security", "intervention", "release", "deployment"]);

function Findings({ items }: { items: ReviewFinding[] }) {
  if (items.length === 0) return null;
  return (
    <ul className="ac-list">
      {items.map((f, i) => (
        <li key={i}>
          <span className={`badge sev-${f.severity}`}>{f.severity}</span> <b>{f.area}</b>
          {f.file && <code className="small"> {f.file}</code>}: {f.description}
          {f.suggestion && <div className="muted small">Suggestion: {f.suggestion}</div>}
        </li>
      ))}
    </ul>
  );
}

function CoverageList({ title, items }: { title: string; items: Record<string, Coverage> }) {
  const entries = Object.entries(items);
  if (entries.length === 0) return null;
  return (
    <p className="small">
      {title}:{" "}
      {entries.map(([k, v]) => <span key={k} className={`badge cov-${v}`}>{k} {v}</span>)}
    </p>
  );
}

function PullRequestFacts({ a }: { a: Approval }) {
  const c = a.context as Record<string, string | number | undefined>;
  return (
    <dl className="facts">
      <dt>Task</dt><dd>{String(c.task ?? "—")}</dd>
      <dt>Pull request</dt>
      <dd>{c.pr_url ? <a href={String(c.pr_url)} target="_blank" rel="noreferrer">#{c.pr_number}</a> : `#${c.pr_number}`}</dd>
      <dt>Commit</dt><dd><code className="small">{String(c.head_sha ?? "").slice(0, 10)}</code></dd>
      <dt>CI</dt><dd><span className={`badge ci-${c.ci_status}`}>{String(c.ci_status ?? "—")}</span></dd>
      <dt>Fix rounds</dt><dd>{String(c.rework ?? 0)}</dd>
    </dl>
  );
}

/** What a person needs to decide a Phase 6 approval: the PR and the Supervisor's review, the escalation
 * reason, or the deliverable report. */
export function GovernanceView({ a }: { a: Approval }) {
  const c = a.context as Record<string, unknown>;
  const review = useArtifact<{ code_review: CodeReview }>(c.code_review_artifact_id as string | undefined);
  const report = useArtifact<{ deliverable: DeliverableReport }>(c.deliverable_artifact_id as string | undefined);
  if (a.type === "code_review" || a.type === "security") {
    const r = review.data?.code_review;
    return (
      <article className="srs" aria-label="Pull request review">
        <PullRequestFacts a={a} />
        {a.type === "security" && (
          <>
            <h4>Security findings</h4>
            <Findings items={(c.security_findings as ReviewFinding[] | undefined) ?? []} />
          </>
        )}
        {r && (
          <>
            <h3>Supervisor review <span className={`badge verdict-${r.verdict}`}>{r.verdict.replace("_", " ")}</span></h3>
            <p>{r.summary}</p>
            <Findings items={r.findings} />
            <CoverageList title="Acceptance criteria" items={r.acceptance_coverage} />
          </>
        )}
        <p className="muted small">Approving merges the pull request (squash) at this commit. Agents cannot merge.</p>
      </article>
    );
  }
  if (a.type === "intervention") {
    return (
      <article className="srs" aria-label="Escalation">
        <p className="error"><b>Why you are asked:</b> {String(c.reason ?? "")}</p>
        {c.pr_number != null && <PullRequestFacts a={a} />}
        {typeof c.last_feedback === "string" && c.last_feedback && (
          <details>
            <summary>Last failure / feedback</summary>
            <pre className="code">{c.last_feedback}</pre>
          </details>
        )}
        <p className="muted small">Approve: try again. Request changes: give the agent directions. Reject: stop work on this task.</p>
      </article>
    );
  }
  if (a.type === "release") {
    const r = report.data?.deliverable;
    return (
      <article className="srs" aria-label="Release review">
        {r ? (
          <>
            <h3>Deliverable <span className={`badge verdict-${r.verdict === "ready" ? "accept" : "revise"}`}>{r.verdict.replace("_", " ")}</span></h3>
            <p>{r.summary}</p>
            <CoverageList title="Requirements" items={r.requirement_coverage} />
            {r.gaps.length > 0 && (<><h4>Gaps</h4><ul>{r.gaps.map((g) => <li key={g}>{g}</li>)}</ul></>)}
            {r.release_notes && (<><h4>Release notes</h4><pre className="code">{r.release_notes}</pre></>)}
          </>
        ) : <p className="muted">Loading the deliverable report…</p>}
      </article>
    );
  }
  if (a.type === "deployment") {
    return (
      <article className="srs" aria-label="Deployment">
        <p>{String(c.note ?? "")}</p>
        <p className="small">{String(c.pull_requests ?? 0)} merged pull requests in this release.</p>
      </article>
    );
  }
  return null;
}
