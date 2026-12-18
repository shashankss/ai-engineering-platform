import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import type { Approval, ApprovalDecision, Srs } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { Badge } from "../components/Badge";
import { ArchitectureBundle } from "../components/ArchitectureView";
import { GOVERNANCE_TYPES, GovernanceView, requiredRole } from "../components/GovernanceView";
import { SrsView } from "../components/SrsView";

/** Approval Center. Agents request approvals; only approvers (people) decide them. */
export function ApprovalsPage() {
  const [params, setParams] = useSearchParams();
  const [filter, setFilter] = useState<"pending" | "">("pending");
  const list = useQuery({ queryKey: ["approvals", filter], queryFn: () => api.approvals({ status: filter }) });
  const selectedId = params.get("id") ?? list.data?.[0]?.id ?? null;
  return (
    <>
      <div className="page-head">
        <h1>Approval Center</h1>
        <select aria-label="Filter" value={filter} onChange={(e) => setFilter(e.target.value as "pending" | "")}>
          <option value="pending">Pending</option>
          <option value="">All</option>
        </select>
      </div>
      <div className="split">
        <section className="card list">
          {list.isLoading && <p>Loading…</p>}
          {list.data?.length === 0 && <p className="muted">Nothing waiting for a decision.</p>}
          <ul className="approval-list">
            {list.data?.map((a) => (
              <li key={a.id} className={a.id === selectedId ? "selected" : ""}>
                <button className="link" onClick={() => setParams({ id: a.id })}>
                  <b>{a.type.toUpperCase()}</b> · {a.project_name ?? a.project_id.slice(0, 8)}
                  {a.context.revision ? ` · rev ${a.context.revision}` : ""}
                </button>
                <Badge value={a.status} />
              </li>
            ))}
          </ul>
        </section>
        {selectedId ? <ApprovalDetail id={selectedId} /> : <section className="card"><p className="muted">Select an approval.</p></section>}
      </div>
    </>
  );
}

function ApprovalDetail({ id }: { id: string }) {
  const { user } = useAuth();
  const qc = useQueryClient();
  const approval = useQuery({ queryKey: ["approvals", "one", id], queryFn: () => api.approval(id) });
  const isArch = approval.data?.type === "architecture";
  const isGovernance = GOVERNANCE_TYPES.has(approval.data?.type ?? "");
  const srsId = isArch || isGovernance ? undefined : approval.data?.context.srs_artifact_id;
  const srs = useQuery({
    queryKey: ["artifact", srsId],
    queryFn: () => api.artifactContent<{ srs: Srs }>(srsId ?? ""),
    enabled: !!srsId,
    staleTime: Infinity,
  });
  const [comment, setComment] = useState("");
  const decide = useMutation({
    mutationFn: (d: ApprovalDecision) => api.decide(id, d, comment),
    onSuccess: () => {
      setComment("");
      void qc.invalidateQueries({ queryKey: ["approvals"] });
    },
  });
  if (approval.isLoading || !approval.data) return <section className="card"><p>Loading…</p></section>;
  const a: Approval = approval.data;
  const needed = requiredRole(a.type);
  const canDecide = a.status === "pending" && (user?.role === "admin" || (needed === "approver" && user?.role === "approver"));
  return (
    <section className="card detail" aria-label="Approval detail">
      <div className="page-head">
        <h2>{a.type.toUpperCase()} approval <Badge value={a.status} /></h2>
        <Link to={`/projects/${a.project_id}`}>{a.project_name ?? "Project"}</Link>
      </div>
      <p className="muted small">
        Requested by {a.requested_by} · {new Date(a.created_at).toLocaleString()}
        {typeof a.context.revisions_left === "number" && ` · ${a.context.revisions_left} change requests left`}
        {a.due_at && a.status === "pending" && ` · expires ${new Date(a.due_at).toLocaleString()}`}
      </p>
      {isGovernance ? <GovernanceView a={a} /> : isArch ? (
        <ArchitectureBundle ids={{
          architecture: a.context.architecture_artifact_id, schema: a.context.schema_artifact_id,
          api: a.context.api_artifact_id, review: a.context.review_artifact_id,
        }} />
      ) : srs.data ? <SrsView srs={srs.data.srs} /> : srsId && <p className="muted">Loading document…</p>}
      {a.status !== "pending" && (
        <p>Decided {a.decided_at && new Date(a.decided_at).toLocaleString()}{a.decision_comment && <>: “{a.decision_comment}”</>}</p>
      )}
      {canDecide && (
        <div className="decision">
          <label htmlFor="comment">Comment (required to request changes)</label>
          <textarea id="comment" rows={3} value={comment} onChange={(e) => setComment(e.target.value)} />
          <div className="buttons">
            <button onClick={() => decide.mutate("approve")} disabled={decide.isPending}>Approve</button>
            <button className="secondary" onClick={() => decide.mutate("request_changes")} disabled={decide.isPending || !comment.trim()}>
              Request changes
            </button>
            <button className="danger" onClick={() => decide.mutate("reject")} disabled={decide.isPending}>Reject</button>
          </div>
          {decide.error && <p className="error">{(decide.error as Error).message}</p>}
        </div>
      )}
      {a.status === "pending" && !canDecide && (
        <p className="muted">{needed === "admin" ? "Only an admin can decide this approval." : "Only approvers can decide."}</p>
      )}
    </section>
  );
}
