import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { Execution } from "../api/types";
import { Badge } from "../components/Badge";

/** Agent Control Center v1: registered agents (from their A2A Agent Cards) and recent executions. */
export function AgentsPage() {
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents, refetchInterval: 15000 });
  const executions = useQuery({ queryKey: ["executions"], queryFn: () => api.executions(), refetchInterval: 5000 });
  const [open, setOpen] = useState<string | null>(null);
  return (
    <>
      <h1>Agent Control Center</h1>
      <section className="agents">
        {agents.data?.length === 0 && <p className="muted">No agents discovered yet (check AGENT_REGISTRY_URLS).</p>}
        {agents.data?.map((a) => (
          <div key={a.id} className="card agent">
            <div className="page-head">
              <h2>{a.name} <small className="muted">{a.role} · v{a.version}</small></h2>
              <span>
                <Badge value={a.enabled ? "enabled" : "disabled"} />{" "}
                <span className={`badge circuit-${a.circuit}`} title="Circuit breaker">circuit {a.circuit.replace("_", " ")}</span>
              </span>
            </div>
            <p className="small">{a.description}</p>
            <dl className="facts">
              <dt>Model</dt><dd><code>{a.default_model ?? "—"}</code></dd>
              <dt>Active</dt><dd>{a.active_executions}</dd>
              <dt>Failed (24 h)</dt><dd className={a.failed_last_24h ? "error" : ""}>{a.failed_last_24h}</dd>
              <dt>Last seen</dt><dd>{a.last_seen_at ? new Date(a.last_seen_at).toLocaleTimeString() : "—"}</dd>
            </dl>
            <div className="skills">{a.skills.map((s) => <code key={s}>{s}</code>)}</div>
          </div>
        ))}
      </section>
      <section className="card">
        <h2>Executions</h2>
        <table className="grid executions">
          <thead>
            <tr><th>Started</th><th>Agent · skill</th><th>Status</th><th>Model</th><th>Tokens</th><th>Cost</th><th>Duration</th><th /></tr>
          </thead>
          <tbody>
            {executions.data?.map((e) => (
              <ExecutionRow key={e.id} e={e} open={open === e.id} onToggle={() => setOpen(open === e.id ? null : e.id)} />
            ))}
          </tbody>
        </table>
        {executions.data?.length === 0 && <p className="muted">No executions yet.</p>}
      </section>
    </>
  );
}

function duration(e: Execution): string {
  if (!e.started_at) return "—";
  const end = e.finished_at ? new Date(e.finished_at).getTime() : Date.now();
  const s = Math.round((end - new Date(e.started_at).getTime()) / 1000);
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
}

export function ExecutionRow({ e, open, onToggle }: { e: Execution; open: boolean; onToggle: () => void }) {
  const detail = useQuery({ queryKey: ["executions", e.id], queryFn: () => api.execution(e.id), enabled: open });
  return (
    <>
      <tr>
        <td>{e.started_at ? new Date(e.started_at).toLocaleString() : "—"}</td>
        <td>{e.agent_name} · <code>{e.skill}</code> <small className="muted">#{e.attempt}</small><br />
          <Link className="small" to={`/projects/${e.project_id}`}>project</Link></td>
        <td><Badge value={e.status} />{e.error_class && <div className="error small" title={e.error_message ?? ""}>{e.error_class}</div>}</td>
        <td><code className="small">{e.model ?? "—"}</code></td>
        <td>{e.prompt_tokens + e.completion_tokens}</td>
        <td>${e.cost_usd}</td>
        <td>{duration(e)}</td>
        <td><button className="link" onClick={onToggle}>{open ? "Hide" : "Details"}</button></td>
      </tr>
      {open && (
        <tr className="detail-row">
          <td colSpan={8}>
            {e.error_message && <p className="error">{e.error_message}</p>}
            {detail.data && (
              <>
                <h4>LLM calls</h4>
                <ul>{detail.data.llm_calls.map((c) => (
                  <li key={c.id}><code>{c.model}</code> {c.provider && `via ${c.provider}`} · {c.prompt_tokens}+{c.completion_tokens} tokens · ${c.cost_usd ?? "?"} · {c.latency_ms} ms · {c.status}</li>
                ))}</ul>
                {detail.data.artifacts.length > 0 && (
                  <>
                    <h4>Artifacts</h4>
                    <ul>{detail.data.artifacts.map((a) => (
                      <li key={a.id}><code>{a.kind}</code> {a.name} · {a.size_bytes} bytes · <code className="small">{a.sha256.slice(0, 12)}</code></li>
                    ))}</ul>
                  </>
                )}
                {(detail.data.tool_invocations?.length ?? 0) > 0 && (
                  <>
                    <h4>Tool calls</h4>
                    <ul className="tool-calls">{detail.data.tool_invocations?.map((t) => (
                      <li key={t.id} className={t.decision === "denied" ? "denied" : ""}>
                        <code>{t.server}.{t.tool}</code>{" "}
                        {t.decision === "denied"
                          ? <span className="error">denied: {t.reason}</span>
                          : <span className="muted">exit {t.exit_code ?? "…"} · {t.duration_ms ?? "?"} ms</span>}
                        {t.args_redacted && <code className="small"> {JSON.stringify(t.args_redacted).slice(0, 160)}</code>}
                        {t.error && <div className="error small">{t.error}</div>}
                      </li>
                    ))}</ul>
                  </>
                )}
                <h4>A2A</h4>
                <ul>{detail.data.a2a_tasks.map((t) => (
                  <li key={t.id}>task <code>{t.remote_task_id.slice(0, 13)}</code> at {t.agent_url} · {t.state}
                    <ul>{t.messages.map((m) => <li key={m.message_id}>{m.direction} ({m.role}): <code>{JSON.stringify(m.parts_summary)}</code></li>)}</ul>
                  </li>
                ))}</ul>
              </>
            )}
          </td>
        </tr>
      )}
    </>
  );
}
