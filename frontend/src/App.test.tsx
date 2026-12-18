import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { App } from "./App";
import { AuthProvider } from "./auth/AuthContext";

function json(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const routes: Record<string, () => Promise<Response>> = {
  "POST /api/v1/auth/login": () => json({ access_token: "t", token_type: "bearer", expires_in: 3600 }),
  "GET /api/v1/auth/me": () => json({ id: "u1", email: "a@b.c", display_name: "Ada", role: "admin" }),
  "GET /api/v1/analytics/overview": () => json({ projects_by_status: { draft: 2, completed: 1 }, projects_by_health: {}, pending_approvals: 3, blocked_tasks: 0, active_executions: 0 }),
  "GET /api/v1/projects?": () => json({ items: [{ id: "p1", slug: "todo", name: "Todo App", description: null, status: "draft", health: "green", owner_id: "u1", openproject_id: null, budget_usd: "25.00", spent_usd: "0.00", version: 1, created_at: "2026-12-18T10:00:00Z", updated_at: "2026-12-18T10:00:00Z" }], next_cursor: null }),
};

beforeEach(() => {
  sessionStorage.clear();
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
    if (url.startsWith("/api/v1/events/stream")) return new Promise(() => {}); // SSE stays open
    const handler = routes[`${init?.method ?? "GET"} ${url}`];
    return handler ? handler() : json({ title: "Not Found", status: 404 }, 404);
  }));
});

function renderApp() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthProvider><MemoryRouter initialEntries={["/"]}><App /></MemoryRouter></AuthProvider>
    </QueryClientProvider>,
  );
}

it("redirects to login, signs in, and shows the portfolio", async () => {
  renderApp();
  await userEvent.type(await screen.findByLabelText("Email"), "a@b.c");
  await userEvent.type(screen.getByLabelText("Password"), "pw");
  await userEvent.click(screen.getByRole("button", { name: "Sign in" }));

  expect(await screen.findByRole("heading", { name: "Portfolio" })).toBeInTheDocument();
  expect(await screen.findByRole("link", { name: "Todo App" })).toBeInTheDocument();
  expect(screen.getByText("Pending approvals").previousSibling).toHaveTextContent("3");
  expect(screen.getByText("Active projects").previousSibling).toHaveTextContent("2");
  for (const label of ["Agent Control Center", "Development", "Approvals", "Execution History", "Analytics"]) {
    expect(screen.getByRole("link", { name: label })).toBeInTheDocument();
  }
  expect(sessionStorage.getItem("aiep.token")).toBe("t");
});
