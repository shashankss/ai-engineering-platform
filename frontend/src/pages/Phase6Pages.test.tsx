import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type React from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { auth } from "../api/client";
import { AuthProvider } from "../auth/AuthContext";
import { AnalyticsPage } from "./AnalyticsPage";
import { ApprovalsPage } from "./ApprovalsPage";
import { DevelopmentPage } from "./DevelopmentPage";

function json(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const base = { project_id: "p1", project_name: "Team To-do", workflow_run_id: "r1", status: "pending", requested_by: "supervisor-agent", decided_by: null, decision_comment: null, due_at: "2026-12-21T10:00:00Z", decided_at: null, created_at: "2026-12-18T10:00:00Z" };
const prContext = { task: "T-1.1.1 Task schema", pr_number: 7, pr_url: "https://github.com/owner/app/pull/7", head_sha: "a".repeat(40), ci_status: "success", rework: 1, code_review_artifact_id: "cr1", supervisor_verdict: "approve", findings: 1 };
const approvals: Record<string, Record<string, unknown>> = {
  c1: { ...base, id: "c1", type: "code_review", context: prContext },
  s1: { ...base, id: "s1", type: "security", context: { ...prContext, security_findings: [{ severity: "critical", area: "security", description: "Hard-coded secret", suggestion: "Use env" }] } },
  i1: { ...base, id: "i1", type: "intervention", requested_by: "platform", context: { ...prContext, reason: "QA still fails after 3 fix attempts", last_feedback: "assert 1 == 2" } },
  rel: { ...base, id: "rel", type: "release", context: { deliverable_artifact_id: "d1", supervisor_verdict: "not_ready", gaps: ["FR-2"] } },
};
let role = "approver";
let calls: { method: string; url: string; body?: string }[] = [];

beforeEach(() => {
  calls = [];
  role = "approver";
  sessionStorage.clear();
  auth.set("t");
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
    calls.push({ method: init?.method ?? "GET", url, body: init?.body as string | undefined });
    if (url === "/api/v1/auth/me") return json({ id: "u1", email: "a@b.c", display_name: "Ada", role });
    if (url.startsWith("/api/v1/approvals?")) return json(Object.values(approvals));
    const m = /^\/api\/v1\/approvals\/(\w+)$/.exec(url);
    if (m) return json(approvals[m[1] ?? ""]);
    if (url.endsWith("/decision")) return json({ ...approvals.c1, status: "approved" });
    if (url === "/api/v1/artifacts/cr1/content") return json({ code_review: { verdict: "approve", summary: "Solid change.", findings: [{ severity: "low", area: "tests", file: "tests/test_models.py", description: "One more edge case" }], acceptance_coverage: { "AC-1": "covered", "AC-2": "partial" } } });
    if (url === "/api/v1/artifacts/d1/content") return json({ deliverable: { verdict: "not_ready", summary: "FR-2 missing.", requirement_coverage: { "FR-1": "covered", "FR-2": "missing" }, gaps: ["FR-2: assignment not delivered"], release_notes: "## Release 1" } });
    if (url.startsWith("/api/v1/analytics/costs")) return json({ days: 30, total_calls: 42, total_cost_usd: "0.0000", by_model: [{ model: "z-ai/glm-5.3:free", calls: 42, prompt_tokens: 9000, completion_tokens: 3000, cost_usd: "0.0000" }], by_agent: [{ agent: "engineering-agent", calls: 30, cost_usd: "0.0000" }], by_project: [{ project_id: "p1", name: "Team To-do", calls: 42, cost_usd: "0.0000" }], daily: [{ day: "2026-12-18", calls: 42, cost_usd: "0.0000" }] });
    if (url.startsWith("/api/v1/analytics/delivery")) return json({ project_id: null, tasks_by_status: { done: 2, blocked: 1 }, rework_bugs: 2, pull_requests: { total: 3, open: 0, merged: 2, closed: 1 }, ci: { runs: 5, pass_rate: 0.6, first_time_pass_rate: 0.5 }, approvals: [{ type: "code_review", decided: 2, median_hours: 1.5 }], tool_calls: { allowed: 120, denied: 3 } });
    if (url.startsWith("/api/v1/pull-requests")) return json([{ id: "pr1", task_id: "t1", task_title: "Task schema", project_id: "p1", project_name: "Team To-do", number: 7, url: "https://github.com/owner/app/pull/7", title: "T-1.1.1", head_branch: "ai/team-to-do/t-1-1-1", base_branch: "main", head_sha: "a".repeat(40), state: "merged", ci_status: "success", created_at: "", test_runs: [{ id: "x", task_id: "t1", source: "ci", head_sha: null, status: "passed", total: 3, failed: 0, created_at: "" }] }]);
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

it("shows a code review approval with the PR, CI and the Supervisor's review, and approves it", async () => {
  const user = userEvent.setup();
  renderAt("/approvals?id=c1", <ApprovalsPage />);
  expect(await screen.findByRole("link", { name: "#7" })).toHaveAttribute("href", "https://github.com/owner/app/pull/7");
  expect(await screen.findByText("Solid change.")).toBeInTheDocument();
  expect(screen.getByText("AC-2 partial")).toBeInTheDocument();
  expect(screen.getByText(/Approving merges the pull request/)).toBeInTheDocument();
  expect(screen.getByText(/expires/)).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Approve" }));
  expect(calls.find((c) => c.url.endsWith("/decision"))?.body).toContain('"decision":"approve"');
});

it("security approvals need an admin", async () => {
  renderAt("/approvals?id=s1", <ApprovalsPage />);
  expect(await screen.findByText(/Hard-coded secret/)).toBeInTheDocument();
  expect(screen.getByText("Only an admin can decide this approval.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
});

it("an admin can decide a security approval; escalations explain why", async () => {
  role = "admin";
  renderAt("/approvals?id=s1", <ApprovalsPage />);
  expect(await screen.findByRole("button", { name: "Approve" })).toBeInTheDocument();
});

it("shows the escalation reason and the deliverable report", async () => {
  const { unmount } = renderAt("/approvals?id=i1", <ApprovalsPage />);
  expect(await screen.findByText(/QA still fails after 3 fix attempts/)).toBeInTheDocument();
  unmount();
  renderAt("/approvals?id=rel", <ApprovalsPage />);
  expect(await screen.findByText("FR-2 missing.")).toBeInTheDocument();
  expect(screen.getByText("FR-2: assignment not delivered")).toBeInTheDocument();
});

it("analytics shows delivery quality and model usage", async () => {
  renderAt("/analytics", <AnalyticsPage />);
  expect(await screen.findByText("50%")).toBeInTheDocument();
  expect(screen.getByText("60% of 5 runs")).toBeInTheDocument();
  expect(screen.getByText("120 allowed · 3 denied")).toBeInTheDocument();
  expect(await screen.findByText("z-ai/glm-5.3:free")).toBeInTheDocument();
  expect(screen.getByText("1.5 h")).toBeInTheDocument();
});

it("development workspace lists pull requests across projects", async () => {
  renderAt("/development", <DevelopmentPage />);
  expect(await screen.findByRole("link", { name: "Team To-do" })).toHaveAttribute("href", "/projects/p1");
  expect(screen.getByText("CI passed")).toBeInTheDocument();
  expect(screen.getByText("ci passed")).toBeInTheDocument();
});
