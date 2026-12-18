import type React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { auth } from "../api/client";
import { AuthProvider } from "../auth/AuthContext";
import { WorkflowPanel } from "../components/WorkflowPanel";
import { AgentsPage } from "./AgentsPage";
import { ApprovalsPage } from "./ApprovalsPage";

function json(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const approval = {
  id: "a1", project_id: "p1", project_name: "Team To-do", workflow_run_id: "r1", type: "srs", status: "pending",
  requested_by: "supervisor-agent", decided_by: null, decision_comment: null, due_at: null, decided_at: null,
  created_at: "2026-12-18T10:00:00Z", context: { srs_artifact_id: "s1", revision: 1, revisions_left: 3 },
};
const srs = {
  srs: {
    title: "Team To-do", summary: "Shared task lists.", functional_requirements: [{ id: "FR-1", statement: "The system shall create tasks.", priority: "must" }],
    non_functional_requirements: [], acceptance_criteria: [{ id: "AC-1", given: "a member", when: "adding", then: "listed", requirement_ids: ["FR-1"] }],
    assumptions: ["Web only"], open_questions: ["Email or Slack?"],
  },
};

let calls: { method: string; url: string; body?: string }[] = [];
let role = "approver";

beforeEach(() => {
  calls = [];
  sessionStorage.clear();
  auth.set("t");
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    calls.push({ method, url, body: init?.body as string | undefined });
    if (url.startsWith("/api/v1/events/stream")) return new Promise(() => {});
    if (url === "/api/v1/auth/me") return json({ id: "u1", email: "a@b.c", display_name: "Ada", role });
    if (url.startsWith("/api/v1/approvals?")) return json([approval]);
    if (url === "/api/v1/approvals/a1") return json(approval);
    if (url === "/api/v1/approvals/a1/decision") return json({ ...approval, status: "changes_requested" });
    if (url === "/api/v1/artifacts/s1/content") return json(srs);
    if (url === "/api/v1/agents") return json([{ id: "g1", name: "supervisor-agent", role: "supervisor", card_url: "http://s", default_model: "z-ai/glm-5.3:free", enabled: true, last_seen_at: null, skills: ["srs.generate"], description: "Supervisor", version: "0.1.0", active_executions: 1, failed_last_24h: 0, circuit: "closed" }]);
    if (url.startsWith("/api/v1/executions?")) return json([{ id: "e1", project_id: "p1", task_id: null, agent_id: "g1", agent_name: "supervisor-agent", skill: "srs.generate", workflow_node: "srs", status: "failed", attempt: 2, model: "z-ai/glm-5.3:free", prompt_tokens: 300, completion_tokens: 200, cost_usd: "0.00", started_at: "2026-12-18T10:00:00Z", finished_at: "2026-12-18T10:00:30Z", error_class: "StructuredOutputError", error_message: "invalid SRS", created_at: "2026-12-18T10:00:00Z" }]);
    if (url === "/api/v1/projects/p1/workflow") return json({ id: "r1", project_id: "p1", graph_name: "lifecycle", status: "failed", current_node: "plan", pending_interrupt: null, outcome: null, error: "SkillFailed: invalid WorkPlan", attempts: 1, started_at: null, finished_at: null, created_at: "", updated_at: "" });
    if (url === "/api/v1/projects/p1/workflow/retry") return json({ status: "queued" });
    return json({ title: "Not Found", status: 404 }, 404);
  }));
});

function renderAt(path: string, element: React.ReactElement) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthProvider>
        <MemoryRouter initialEntries={[path]}>
          <Routes><Route path="*" element={element} /></Routes>
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

it("shows the SRS and sends a change request with a comment", async () => {
  renderAt("/approvals", <ApprovalsPage />);
  const detail = await screen.findByRole("region", { name: "Approval detail" });
  expect(await within(detail).findByText("The system shall create tasks.")).toBeInTheDocument();
  expect(within(detail).getByText("Email or Slack?")).toBeInTheDocument();
  const requestChanges = within(detail).getByRole("button", { name: "Request changes" });
  expect(requestChanges).toBeDisabled(); // a comment is required
  await userEvent.type(within(detail).getByLabelText(/Comment/), "Add due dates");
  await userEvent.click(requestChanges);
  const sent = calls.find((c) => c.url === "/api/v1/approvals/a1/decision");
  expect(JSON.parse(sent?.body ?? "{}")).toEqual({ decision: "request_changes", comment: "Add due dates" });
});

it("hides decision buttons from non-approvers", async () => {
  role = "member";
  renderAt("/approvals", <ApprovalsPage />);
  expect(await screen.findByText("Only approvers can decide.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  role = "approver";
});

it("lists agents with model and executions with errors", async () => {
  renderAt("/agents", <AgentsPage />);
  expect(await screen.findByText("z-ai/glm-5.3:free", { selector: "dd code" })).toBeInTheDocument();
  expect(await screen.findByText("StructuredOutputError")).toBeInTheDocument();
  expect(screen.getByText("30s")).toBeInTheDocument();
});

it("offers retry for a failed workflow", async () => {
  renderAt("/projects/p1", <WorkflowPanel projectId="p1" />);
  expect(await screen.findByText("SkillFailed: invalid WorkPlan")).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Retry from last step" }));
  expect(calls.some((c) => c.method === "POST" && c.url === "/api/v1/projects/p1/workflow/retry")).toBe(true);
});
