import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { auth } from "../api/client";
import { ARCHITECTURE_REVIEW, ProjectDocuments } from "./ProjectDocuments";

function json(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
}

const meta = (id: string, kind: string, name: string, version = 1) => ({
  id, project_id: "p1", kind, name, version, sha256: "", size_bytes: 1, content_type: "application/json", created_at: "",
});

const content: Record<string, unknown> = {
  srs: { srs: { title: "FAQ bot", summary: "s", functional_requirements: [], non_functional_requirements: [],
    acceptance_criteria: [], assumptions: [], open_questions: [] } },
  arch: { arch: { overview: "One process serves the chat page.", style: "monolith",
    components: [{ name: "Bot", responsibility: "Answers questions", technology: "Python" }] } },
  areview: { review: { verdict: "approve", summary: "Covers every requirement.", findings: [], requirement_coverage: {} } },
  // Newer documents of kind "review" that are not the architecture review (Phase 6): these used to blank the page
  creview: { code_review: { verdict: "approve" }, pr_id: "x" },
  deliv: { deliverable: { ready: true } },
};

beforeEach(() => {
  sessionStorage.clear();
  auth.set("t");
  vi.stubGlobal("fetch", vi.fn((url: string) => {
    if (url === "/api/v1/projects/p1/artifacts") {
      return json([
        meta("srs", "srs", "SRS"),
        meta("arch", "architecture", "Architecture"),
        meta("areview", "review", ARCHITECTURE_REVIEW, 1),
        meta("creview", "review", "Code review: T-1.1.1 Bot (round 1)", 5),
        meta("deliv", "review", "Deliverable validation and release notes", 6),
      ]);
    }
    const m = /^\/api\/v1\/artifacts\/(\w+)\/content$/.exec(url);
    if (m && m[1] && m[1] in content) return json(content[m[1]]);
    return json({ title: "Not Found", status: 404 }, 404);
  }));
});

test("the architecture tab shows the architecture review, not a newer code review", async () => {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ProjectDocuments projectId="p1" />
    </QueryClientProvider>,
  );
  await userEvent.click(await screen.findByRole("tab", { name: /Architecture v1/ }));
  expect(await screen.findByText("Covers every requirement.")).toBeInTheDocument();
  expect(screen.getByText("One process serves the chat page.")).toBeInTheDocument();
  const calls = (fetch as unknown as { mock: { calls: string[][] } }).mock.calls.map((c) => c[0]);
  expect(calls).not.toContain("/api/v1/artifacts/creview/content");
});
