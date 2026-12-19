import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { auth } from "../api/client";
import { formatDuration, PHASES, WorkflowPanel } from "./WorkflowPanel";

function json(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const exec = (over: Record<string, unknown>) => ({
  id: "e1", project_id: "p1", task_id: null, agent_id: "g1", agent_name: "supervisor-agent", skill: "srs.generate",
  workflow_node: "srs", status: "running", attempt: 1, model: "z-ai/glm-5.3:free", prompt_tokens: 0, completion_tokens: 0,
  cost_usd: "0.00", started_at: new Date(Date.now() - 125_000).toISOString(), finished_at: null,
  error_class: null, error_message: null, created_at: "", ...over,
});

let workflow: Record<string, unknown>;
let executions: unknown[];

beforeEach(() => {
  sessionStorage.clear();
  auth.set("t");
  workflow = {
    id: "w1", project_id: "p1", graph_name: "lifecycle", status: "interrupted", current_node: "srs_wait",
    pending_interrupt: { kind: "a2a", skill: "srs.generate" }, outcome: null, error: null, attempts: 1,
    started_at: null, finished_at: null, created_at: "", updated_at: new Date().toISOString(),
  };
  executions = [
    exec({}),
    exec({ id: "e0", skill: "requirements.analyze", workflow_node: "analyze", status: "succeeded",
      started_at: "2026-12-19T05:50:41Z", finished_at: "2026-12-19T05:51:46Z" }),
  ];
  vi.stubGlobal("fetch", vi.fn((url: string) => {
    if (url === "/api/v1/projects/p1/workflow") return json(workflow);
    if (url.startsWith("/api/v1/executions?")) return json(executions);
    if (url === "/api/v1/executions/e1") return json({ ...exec({}), llm_calls: [{ id: "l1" }, { id: "l2" }], a2a_tasks: [], artifacts: [] });
    return json({ title: "Not Found", status: 404 }, 404);
  }));
});

function renderPanel() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter><WorkflowPanel projectId="p1" /></MemoryRouter>
    </QueryClientProvider>,
  );
}

it("shows who is working on the current step, with model, elapsed time and model calls", async () => {
  renderPanel();
  expect(await screen.findByText("Now: SRS")).toBeInTheDocument();
  expect(await screen.findByText(/supervisor-agent: Writes the Software Requirements Specification/)).toBeInTheDocument();
  expect(screen.getByText(/running 2m \d+s/)).toBeInTheDocument();
  expect(await screen.findByText(/2 model calls/)).toBeInTheDocument();
  expect(screen.getByText(/z-ai\/glm-5.3:free/)).toBeInTheDocument();
});

it("groups steps into phases, expands the active one and marks step states", async () => {
  renderPanel();
  await screen.findByText("Now: SRS");
  const requirements = screen.getByRole("button", { name: /Requirements/ });
  expect(requirements).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("button", { name: /Design/ })).toHaveAttribute("aria-expanded", "false");
  expect(within(requirements).getByText("2/4")).toBeInTheDocument();
  const srs = screen.getByText("SRS", { selector: ".wf-step-name" }).closest("li");
  expect(srs).toHaveClass("now");
  expect(srs).toHaveAttribute("aria-current", "step");
  const analysis = screen.getByText("Analysis").closest("li") as HTMLElement;
  expect(analysis).toHaveClass("done");
  expect(await within(analysis).findByText(/1m 5s/)).toBeInTheDocument();
  expect(screen.getByText("SRS approval").closest("li")).toHaveClass("todo");
  // the Design phase is collapsed until opened
  expect(screen.queryByText("Data model")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: /Design/ }));
  expect(screen.getByText("Data model")).toBeInTheDocument();
});

it("asks the user to act when waiting for an approval", async () => {
  workflow = { ...workflow, current_node: "srs_approval", pending_interrupt: { kind: "approval", type: "srs", approval_id: "a1" } };
  executions = [exec({ status: "succeeded", finished_at: new Date().toISOString() })];
  renderPanel();
  expect(await screen.findByRole("link", { name: "review the SRS approval" })).toHaveAttribute("href", "/approvals?id=a1");
  expect(screen.getByText("SRS approval").closest("li")).toHaveClass("waiting");
  expect(screen.getByText(/waiting \d+s/)).toBeInTheDocument();
});

it("marks optional steps that never ran as not needed", async () => {
  workflow = { ...workflow, status: "interrupted", current_node: "code_approval", pending_interrupt: { kind: "approval", type: "code_review", approval_id: "a2" } };
  executions = [];
  renderPanel();
  await screen.findByText("Now: Code review approval");
  const fix = screen.getByText("Fix").closest("li") as HTMLElement;
  expect(fix).toHaveClass("passed");
  expect(within(fix).getByText("Not needed.")).toBeInTheDocument();
  expect(screen.getByText("Merge").closest("li")).toHaveClass("todo");
});

it("shows a stopped step and retry when the run failed", async () => {
  workflow = { ...workflow, status: "failed", current_node: "plan", pending_interrupt: null, error: "SkillFailed: invalid WorkPlan" };
  renderPanel();
  expect(await screen.findByText("Stopped at: Plan")).toBeInTheDocument();
  expect(screen.getByText("Plan", { selector: ".wf-step-name" }).closest("li")).toHaveClass("failed");
  expect(screen.getByRole("button", { name: "Retry from last step" })).toBeInTheDocument();
});

it("covers every lifecycle node exactly once", () => {
  const nodes = PHASES.flatMap((p) => p.steps.map((s) => s.node));
  expect(new Set(nodes).size).toBe(nodes.length);
  expect(nodes).toContain("ci");
  expect(nodes.at(-1)).toBe("close");
});

it("formats durations", () => {
  expect(formatDuration(4_000)).toBe("4s");
  expect(formatDuration(125_000)).toBe("2m 5s");
  expect(formatDuration(3_725_000)).toBe("1h 2m");
});
