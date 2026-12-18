import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { auth } from "../api/client";
import { App } from "../App";
import { AuthProvider } from "../auth/AuthContext";

function json(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

let sso = { enabled: true, provider: "Contoso Entra" };
let seenToken: string | null = null;

beforeEach(() => {
  sessionStorage.clear();
  auth.set(null); // the client keeps the token in memory between tests
  seenToken = null;
  sso = { enabled: true, provider: "Contoso Entra" };
  vi.stubGlobal("fetch", vi.fn((url: string, init?: RequestInit) => {
    if (url.startsWith("/api/v1/events/stream")) return new Promise(() => {});
    if (url === "/api/v1/auth/oidc/config") return json(sso);
    if (url === "/api/v1/auth/me") {
      seenToken = new Headers(init?.headers).get("Authorization");
      return json({ id: "u1", email: "ada@example.com", display_name: "Ada", role: "approver" });
    }
    if (url === "/api/v1/analytics/overview") return json({ projects_by_status: {}, projects_by_health: {}, pending_approvals: 0, blocked_tasks: 0, active_executions: 0 });
    if (url.startsWith("/api/v1/projects?")) return json({ items: [], next_cursor: null });
    return json({ title: "Not Found", status: 404 }, 404);
  }));
});

function renderApp() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AuthProvider><MemoryRouter initialEntries={["/login"]}><App /></MemoryRouter></AuthProvider>
    </QueryClientProvider>,
  );
}

it("offers single sign-on when it is configured", async () => {
  window.location.hash = "";
  renderApp();
  const link = await screen.findByRole("link", { name: "Sign in with Contoso Entra" });
  expect(link).toHaveAttribute("href", "/api/v1/auth/oidc/login");
});

it("hides single sign-on when it is not configured", async () => {
  window.location.hash = "";
  sso = { enabled: false, provider: "SSO" };
  renderApp();
  expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: /Sign in with/ })).not.toBeInTheDocument();
});

it("signs in with the token returned by the identity provider and removes it from the URL", async () => {
  window.location.hash = "#sso_token=platform-jwt-123";
  renderApp();
  expect(await screen.findByRole("heading", { name: "Portfolio" })).toBeInTheDocument();
  expect(seenToken).toBe("Bearer platform-jwt-123");
  expect(window.location.hash).toBe("");
});

it("shows why single sign-on failed", async () => {
  window.location.hash = "#sso_error=Single%20sign-on%20failed%3A%20no%20verified%20email";
  renderApp();
  expect(await screen.findByRole("alert")).toHaveTextContent("Single sign-on failed: no verified email");
});
