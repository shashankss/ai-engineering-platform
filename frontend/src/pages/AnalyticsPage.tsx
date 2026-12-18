import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";

const pct = (v: number | null) => (v == null ? "—" : `${Math.round(v * 100)}%`);

/** Analytics: model consumption and cost, and delivery quality (CI, rework, approvals, tool calls). */
export function AnalyticsPage() {
  const [days, setDays] = useState(30);
  const costs = useQuery({ queryKey: ["analytics", "costs", days], queryFn: () => api.costs(days) });
  const delivery = useQuery({ queryKey: ["analytics", "delivery"], queryFn: () => api.delivery() });
  const d = delivery.data;
  const c = costs.data;
  return (
    <>
      <div className="page-head">
        <h1>Analytics</h1>
        <select aria-label="Period" value={days} onChange={(e) => setDays(Number(e.target.value))}>
          <option value={7}>Last 7 days</option>
          <option value={30}>Last 30 days</option>
          <option value={90}>Last 90 days</option>
        </select>
      </div>
      {d && (
        <section className="card" aria-label="Delivery">
          <h2>Delivery</h2>
          <dl className="facts">
            <dt>Tasks</dt><dd>{Object.entries(d.tasks_by_status).map(([k, v]) => `${v} ${k.replace("_", " ")}`).join(" · ") || "—"}</dd>
            <dt>Pull requests</dt><dd>{d.pull_requests.merged} merged · {d.pull_requests.open} open · {d.pull_requests.closed} closed</dd>
            <dt>CI pass rate</dt><dd>{pct(d.ci.pass_rate)} of {d.ci.runs} runs</dd>
            <dt>First-time CI pass</dt><dd>{pct(d.ci.first_time_pass_rate)}</dd>
            <dt>Rework bugs</dt><dd>{d.rework_bugs}</dd>
            <dt>Tool calls</dt><dd>{d.tool_calls.allowed ?? 0} allowed · {d.tool_calls.denied ?? 0} denied</dd>
          </dl>
          {d.approvals.length > 0 && (
            <table className="grid">
              <thead><tr><th>Approval</th><th>Decided</th><th>Median time to decision</th></tr></thead>
              <tbody>{d.approvals.map((a) => (
                <tr key={a.type}><td>{a.type.replace("_", " ")}</td><td>{a.decided}</td><td>{a.median_hours} h</td></tr>
              ))}</tbody>
            </table>
          )}
        </section>
      )}
      {c && (
        <section className="card" aria-label="Model usage">
          <h2>Model usage <small className="muted">{c.total_calls} calls · ${c.total_cost_usd}</small></h2>
          <table className="grid">
            <thead><tr><th>Model</th><th>Calls</th><th>Prompt tokens</th><th>Completion tokens</th><th>Cost</th></tr></thead>
            <tbody>{c.by_model.map((m) => (
              <tr key={m.model}><td><code className="small">{m.model}</code></td><td>{m.calls}</td><td>{m.prompt_tokens}</td><td>{m.completion_tokens}</td><td>${m.cost_usd}</td></tr>
            ))}</tbody>
          </table>
          <div className="split-even">
            <table className="grid">
              <thead><tr><th>Agent</th><th>Calls</th><th>Cost</th></tr></thead>
              <tbody>{c.by_agent.map((a) => <tr key={a.agent}><td>{a.agent}</td><td>{a.calls}</td><td>${a.cost_usd}</td></tr>)}</tbody>
            </table>
            <table className="grid">
              <thead><tr><th>Project</th><th>Calls</th><th>Cost</th></tr></thead>
              <tbody>{c.by_project.map((p) => (
                <tr key={p.project_id}><td><Link to={`/projects/${p.project_id}`}>{p.name}</Link></td><td>{p.calls}</td><td>${p.cost_usd}</td></tr>
              ))}</tbody>
            </table>
          </div>
          {c.daily.length > 0 && (
            <table className="grid">
              <thead><tr><th>Day</th><th>Calls</th><th>Cost</th></tr></thead>
              <tbody>{c.daily.map((x) => <tr key={x.day}><td>{x.day}</td><td>{x.calls}</td><td>${x.cost_usd}</td></tr>)}</tbody>
            </table>
          )}
        </section>
      )}
    </>
  );
}
