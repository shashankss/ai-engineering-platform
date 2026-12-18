import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { TaskBoard } from "./TaskBoard";

const base = { project_id: "p1", description: null, priority: "normal", assigned_agent: null, openproject_sync_error: null,
  synced_at: null, created_at: "2026-12-18T10:00:00Z", updated_at: "2026-12-18T10:00:00Z" };
const board = {
  openproject_url: "http://localhost:8081/projects/5/work_packages",
  tasks: [
    { ...base, id: "e1", parent_id: null, kind: "epic", title: "Checkout", status: "in_progress", openproject_id: 11, openproject_sync_dirty: false, version: 1 },
    { ...base, id: "s1", parent_id: "e1", kind: "story", title: "Pay by card", status: "new", openproject_id: null, openproject_sync_dirty: true, version: 3 },
    { ...base, id: "t1", parent_id: null, kind: "task", title: "Set up CI", status: "done", openproject_id: 12, openproject_sync_dirty: false, version: 1,
      openproject_sync_error: "Status Closed is not allowed" },
  ],
  dependencies: [{ task_id: "s1", depends_on_task_id: "t1", relation: "blocks", openproject_relation_id: null, openproject_sync_error: null }],
};

let calls: { url: string; init?: RequestInit }[] = [];
beforeEach(() => {
  calls = [];
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
    calls.push({ url, init });
    const body = init?.method === "PATCH" ? { ...board.tasks[1], status: "in_progress", version: 4 } : board;
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } }));
  }));
});

it("renders the hierarchy, sync state and dependencies, and PATCHes status with If-Match", async () => {
  render(<QueryClientProvider client={new QueryClient()}><TaskBoard projectId="p1" /></QueryClientProvider>);
  expect(await screen.findByText("Checkout")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "OP #11" })).toHaveAttribute("href", "http://localhost:8081/work_packages/11");
  expect(screen.getByText("syncing")).toBeInTheDocument();
  expect(screen.getByText("sync error")).toHaveAttribute("title", "Status Closed is not allowed");
  expect(screen.getByText(/after Set up CI/)).toBeInTheDocument();

  await userEvent.selectOptions(screen.getByLabelText("Status of Pay by card"), "in_progress");
  await waitFor(() => expect(calls.some((c) => c.init?.method === "PATCH")).toBe(true));
  const patch = calls.find((c) => c.init?.method === "PATCH");
  expect(patch?.url).toBe("/api/v1/tasks/s1");
  expect(new Headers(patch?.init?.headers).get("If-Match")).toBe("3");
  expect(JSON.parse(String(patch?.init?.body))).toEqual({ status: "in_progress" });

  // Parent options only list items that can have children; a story under an epic is offered.
  const form = screen.getByRole("form", { name: "Add task" });
  await userEvent.selectOptions(within(form).getByLabelText("Parent"), "e1");
  expect(within(form).getByLabelText("Kind")).toHaveValue("story");
});
