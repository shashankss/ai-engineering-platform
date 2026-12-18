import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import type { ExecutionStatus } from "../api/types";
import { ExecutionRow } from "./AgentsPage";

const STATUSES: ("" | ExecutionStatus)[] = ["", "running", "waiting", "succeeded", "failed", "cancelled"];

/** Execution History: every agent execution with its A2A messages, artifacts, LLM calls, duration and cost. */
export function HistoryPage() {
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents });
  const [status, setStatus] = useState<"" | ExecutionStatus>("");
  const [agent, setAgent] = useState("");
  const executions = useQuery({
    queryKey: ["executions", "history", status, agent],
    queryFn: () => api.executions({ status, agent }),
    refetchInterval: 10000,
  });
  const [open, setOpen] = useState<string | null>(null);
  const rows = executions.data ?? [];
  const tokens = rows.reduce((n, e) => n + e.prompt_tokens + e.completion_tokens, 0);
  const cost = rows.reduce((n, e) => n + Number(e.cost_usd), 0);
  const failed = rows.filter((e) => e.status === "failed").length;
  return (
    <>
      <div className="page-head">
        <h1>Execution History</h1>
        <span className="filters">
          <select aria-label="Agent" value={agent} onChange={(e) => setAgent(e.target.value)}>
            <option value="">All agents</option>
            {agents.data?.map((a) => <option key={a.id} value={a.name}>{a.name}</option>)}
          </select>
          <select aria-label="Status" value={status} onChange={(e) => setStatus(e.target.value as "" | ExecutionStatus)}>
            {STATUSES.map((s) => <option key={s} value={s}>{s || "All statuses"}</option>)}
          </select>
        </span>
      </div>
      <section className="tiles">
        <div className="tile"><div className="tile-value">{rows.length}</div><div className="tile-label">Executions</div></div>
        <div className="tile"><div className="tile-value">{failed}</div><div className="tile-label">Failed</div></div>
        <div className="tile"><div className="tile-value">{tokens.toLocaleString()}</div><div className="tile-label">Tokens</div></div>
        <div className="tile"><div className="tile-value">${cost.toFixed(2)}</div><div className="tile-label">Cost</div></div>
      </section>
      <section className="card">
        <table className="grid executions">
          <thead>
            <tr><th>Started</th><th>Agent · skill</th><th>Status</th><th>Model</th><th>Tokens</th><th>Cost</th><th>Duration</th><th /></tr>
          </thead>
          <tbody>
            {rows.map((e) => <ExecutionRow key={e.id} e={e} open={open === e.id} onToggle={() => setOpen(open === e.id ? null : e.id)} />)}
          </tbody>
        </table>
        {rows.length === 0 && !executions.isLoading && <p className="muted">No executions match.</p>}
      </section>
    </>
  );
}
