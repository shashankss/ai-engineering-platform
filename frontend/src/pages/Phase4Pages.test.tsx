import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type React from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { auth } from "../api/client";
import { AuthProvider } from "../auth/AuthContext";
import { ApprovalsPage } from "./ApprovalsPage";
import { HistoryPage } from "./HistoryPage";

function json(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const approval = {
  id: "a2", project_id: "p1", project_name: "Team To-do", workflow_run_id: "r1", type: "architecture", status: "pending",
  requested_by: "supervisor-agent", decided_by: null, decision_comment: null, due_at: null, decided_at: null,
  created_at: "2026-12-18T10:00:00Z",
  context: { architecture_artifact_id: "x1", schema_artifact_id: "x2", api_artifact_id: "x3", review_artifact_id: "x4", supervisor_verdict: "revise", findings: 1, revision: 3, revisions_left: 3 },
};
const artifacts: Record<string, unknown> = {
  x1: { arch: { overview: "Modular monolith.", style: "modular monolith", components: [{ name: "api", responsibility: "HTTP API", technology: "FastAPI" }], decisions: [{ id: "ADR-1", title: "Monolith", decision: "One service", rationale: "Small team" }], diagram_mermaid: "flowchart LR\n a --> b" } },
  x2: { schema_design: { entities: [{ name: "Task", fields: [{ name: "id", type: "uuid" }] }] } },
  x3: { api_design: { base_path: "/api/v1", endpoints: [{ method: "POST", path: "/tasks", summary: "Create task", requirement_ids: ["FR-1"] }] } },
  x4: { review: { verdict: "revise", summary: "Mostly fine.", findings: [{ severity: "high", area: "security", description: "No rate limiting", suggestion: "Add limits" }], requirement_coverage: { "FR-1": "covered", "NFR-1": "partial" } } },
};
let calls: { method: string; url: string; body?: string }[] = [];

beforeEach(() => {
  calls = [];
  sessionStorage.clear();
  auth.set("t");
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
    calls.push({ method: init?.method ?? "GET", url, body: init?.body as string | undefined });
    if (url.startsWith("/api/v1/events/stream")) return new Promise(() => {});
    if (url === "/api/v1/auth/me") return json({ id: "u1", email: "a@b.c", display_name: "Ada", role: "approver" });
    if (url.startsWith("/api/v1/approvals?")) return json([approval]);
    if (url === "/api/v1/approvals/a2") return json(approval);
    if (url === "/api/v1/approvals/a2/decision") return json({ ...approval, status: "approved" });
    const m = /^\/api\/v1\/artifacts\/(\w+)\/content$/.exec(url);
    if (m) return json(artifacts[m[1] ?? ""]);
    if (url === "/api/v1/agents") return json([]);
    if (url.startsWith("/api/v1/executions?")) return json([
      { id: "e1", project_id: "p1", task_id: null, agent_id: "g", agent_name: "engineering-agent", skill: "architecture.design", workflow_node: "arch", status: "succeeded", attempt: 1, model: "m:free", prompt_tokens: 1000, completion_tokens: 500, cost_usd: "0.00", started_at: "2026-12-18T10:00:00Z", finished_at: "2026-12-18T10:02:05Z", error_class: null, error_message: null, created_at: "" },
      { id: "e2", project_id: "p1", task_id: null, agent_id: "g", agent_name: "engineering-agent", skill: "schema.design", workflow_node: "schema", status: "failed", attempt: 1, model: "m:free", prompt_tokens: 10, completion_tokens: 0, cost_usd: "0.00", started_at: null, finished_at: null, error_class: "AgentTaskLost", error_message: "lost", created_at: "" },
    ]);
    if (url === "/api/v1/executions/e1") return json({ ...{ id: "e1" }, llm_calls: [], a2a_tasks: [], artifacts: [{ id: "x1", project_id: "p1", kind: "architecture", name: "Architecture (revision 1)", version: 1, sha256: "abcdef0123456789", size_bytes: 2048, content_type: "application/json", created_at: "" }] });
    return json({ title: "Not Found", status: 404 }, 404);
  }));
});

function renderAt(path: string, element: React.ReactElement) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthProvider><MemoryRouter initialEntries={[path]}><Routes><Route path="*" element={element} /></Routes></MemoryRouter></AuthProvider>
    </QueryClientProvider>,
  );
}

it("reviews an architecture approval with the Supervisor's findings and approves it", async () => {
  renderAt("/approvals", <ApprovalsPage />);
  const detail = await screen.findByRole("region", { name: "Approval detail" });
  const review = await within(detail).findByRole("article", { name: "Supervisor review" });
  expect(within(review).getByText(/No rate limiting/)).toBeInTheDocument();
  expect(within(review).getByText(/NFR-1 \(partial\)/)).toBeInTheDocument();
  expect(await within(detail).findByText("HTTP API")).toBeInTheDocument();
  expect(within(detail).getByText("Task")).toBeInTheDocument();
  expect(within(detail).getByText("/tasks")).toBeInTheDocument();
  expect(within(detail).getByText("ADR-1")).toBeInTheDocument();
  await userEvent.click(within(detail).getByRole("button", { name: "Approve" }));
  expect(JSON.parse(calls.find((c) => c.url === "/api/v1/approvals/a2/decision")?.body ?? "{}")).toEqual({ decision: "approve", comment: null });
});

it("shows execution history totals and the artifacts an execution produced", async () => {
  renderAt("/history", <HistoryPage />);
  expect(await screen.findByText("1,510")).toBeInTheDocument();
  expect(screen.getByText("Failed").previousSibling).toHaveTextContent("1");
  expect(screen.getByText("AgentTaskLost")).toBeInTheDocument();
  expect(screen.getByText("2m 5s")).toBeInTheDocument();
  const [first] = screen.getAllByRole("button", { name: "Details" });
  if (!first) throw new Error("no rows");
  await userEvent.click(first);
  expect(await screen.findByText("Architecture (revision 1)", { exact: false })).toBeInTheDocument();
});
