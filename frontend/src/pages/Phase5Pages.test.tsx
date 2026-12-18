import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type React from "react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { auth } from "../api/client";
import { AuthProvider } from "../auth/AuthContext";
import { DevelopmentPanel } from "../components/DevelopmentPanel";
import { WorkflowPanel } from "../components/WorkflowPanel";
import { HistoryPage } from "./HistoryPage";

function json(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const pr = {
  id: "pr1", task_id: "t1", task_title: "Task schema", number: 7, url: "https://github.com/owner/app/pull/7", title: "T-1.1.1: Task schema",
  head_branch: "ai/team-to-do/t-1-1-1-task-schema-0a1b2c", base_branch: "main", head_sha: "a".repeat(40), state: "open", ci_status: "success",
  created_at: "2026-12-18T10:00:00Z",
  test_runs: [{ id: "r1", task_id: "t1", source: "ci", head_sha: "a".repeat(40), status: "passed", total: 4, failed: 0, created_at: "" }],
};
let linked = false;
let calls: { method: string; url: string; body?: string }[] = [];

beforeEach(() => {
  calls = [];
  linked = false;
  sessionStorage.clear();
  auth.set("t");
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
    calls.push({ method: init?.method ?? "GET", url, body: init?.body as string | undefined });
    if (url === "/api/v1/auth/me") return json({ id: "u1", email: "a@b.c", display_name: "Ada", role: "member" });
    if (url === "/api/v1/projects/p1/development") return json({
      repository: linked ? { id: "g1", project_id: "p1", full_name: "owner/app", default_branch: "main", github_repo_id: 1, created_at: "" } : null,
      github_configured: true, tools_configured: true,
      pull_requests: linked ? [pr] : [], workspaces: [], sandbox_test_runs: linked ? [{ id: "s1", task_id: "t1", source: "sandbox", head_sha: null, status: "passed", total: 2, failed: 0, created_at: "" }] : [],
    });
    if (url === "/api/v1/projects/p1/repository" && init?.method === "PUT") {
      const body = JSON.parse(String(init.body)) as { full_name: string };
      if (body.full_name === "nobody/missing") return json({ title: "Bad Request", status: 400, detail: "Repository nobody/missing not found or the GitHub token has no access to it" }, 400);
      linked = true;
      return json({ id: "g1", project_id: "p1", full_name: body.full_name, default_branch: "main", github_repo_id: 1, created_at: "" });
    }
    if (url === "/api/v1/projects/p1/workflow") return json({
      id: "w1", project_id: "p1", graph_name: "lifecycle", status: "interrupted", current_node: "ci_wait",
      pending_interrupt: { kind: "ci", pull_request_id: "pr1", number: 7 }, outcome: null, error: null, attempts: 3,
      started_at: null, finished_at: null, created_at: "", updated_at: "",
    });
    if (url === "/api/v1/agents") return json([]);
    if (url.startsWith("/api/v1/executions?")) return json([
      { id: "e9", project_id: "p1", task_id: "t1", agent_id: "g", agent_name: "engineering-agent", skill: "code.implement", workflow_node: "implement", status: "succeeded", attempt: 1, model: "m:free", prompt_tokens: 100, completion_tokens: 50, cost_usd: "0.00", started_at: "2026-12-18T10:00:00Z", finished_at: "2026-12-18T10:03:00Z", error_class: null, error_message: null, created_at: "" },
    ]);
    if (url === "/api/v1/executions/e9") return json({
      id: "e9", llm_calls: [], a2a_tasks: [], artifacts: [],
      tool_invocations: [
        { id: "i1", server: "fs", tool: "write_file", decision: "allowed", reason: null, args_redacted: { path: "app/models.py", content: { bytes: 120, sha256: "ab" } }, exit_code: 0, duration_ms: 4, result_summary: null, error: null, workspace_key: "ws", created_at: "" },
        { id: "i2", server: "terminal", tool: "run_command", decision: "denied", reason: "command 'curl' is not allowed", args_redacted: { argv: ["curl", "x"] }, exit_code: null, duration_ms: null, result_summary: null, error: null, workspace_key: "ws", created_at: "" },
      ],
    });
    return json({ title: "Not Found", status: 404 }, 404);
  }));
});

function renderAt(element: React.ReactElement) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthProvider><MemoryRouter initialEntries={["/"]}><Routes><Route path="*" element={element} /></Routes></MemoryRouter></AuthProvider>
    </QueryClientProvider>,
  );
}

it("links a repository, shows a validation error, then lists the agent's pull request with CI", async () => {
  const user = userEvent.setup();
  renderAt(<DevelopmentPanel projectId="p1" />);
  const input = await screen.findByLabelText("GitHub repository");
  await user.type(input, "nobody/missing");
  await user.click(screen.getByRole("button", { name: "Link repository" }));
  expect(await screen.findByText(/not found or the GitHub token has no access/)).toBeInTheDocument();
  await user.clear(input);
  await user.type(input, "owner/app");
  await user.click(screen.getByRole("button", { name: "Link repository" }));
  expect(await screen.findByRole("link", { name: "owner/app" })).toHaveAttribute("href", "https://github.com/owner/app");
  const row = (await screen.findByRole("link", { name: "#7" })).closest("tr") as HTMLElement;
  expect(within(row).getByText("Task schema")).toBeInTheDocument();
  expect(within(row).getByText("CI passed")).toBeInTheDocument();
  expect(within(row).getByText(/ci passed 4\/4/)).toBeInTheDocument();
  expect(screen.getByText(/sandbox passed 2\/2/)).toBeInTheDocument();
  expect(calls.find((c) => c.method === "PUT")?.body).toBe(JSON.stringify({ full_name: "nobody/missing" }));
});

it("shows the workflow waiting for CI on the pull request", async () => {
  renderAt(<WorkflowPanel projectId="p1" />);
  expect(await screen.findByText(/Waiting for CI on pull request #7/)).toBeInTheDocument();
  expect(screen.getByText("CI").closest("li")).toHaveClass("now");
  expect(screen.getByText("Pull request").closest("li")).toHaveClass("done");
});

it("lists tool calls with denials in the execution details", async () => {
  const user = userEvent.setup();
  renderAt(<HistoryPage />);
  const row = (await screen.findByText("code.implement")).closest("tr") as HTMLElement;
  await user.click(within(row).getByRole("button", { name: "Details" }));
  expect(await screen.findByText("Tool calls")).toBeInTheDocument();
  expect(screen.getByText("fs.write_file")).toBeInTheDocument();
  expect(screen.getByText(/denied: command 'curl' is not allowed/)).toBeInTheDocument();
  expect(screen.queryByText(/return a/)).not.toBeInTheDocument();
});
