import type {
  Dependency, Page, PortfolioOverview, Priority, Problem, Project, ProjectDetail, Task, TaskBoard, TaskKind, TaskStatus,
  TimelineEvent, User,
} from "./types";

export class ApiError extends Error {
  constructor(public status: number, public problem: Problem | null) {
    super(problem?.detail ?? problem?.title ?? `HTTP ${status}`);
  }
}

let token: string | null = sessionStorage.getItem("aiep.token");
let onUnauthorized: () => void = () => {};

export const auth = {
  get token() { return token; },
  set(t: string | null) {
    token = t;
    if (t) sessionStorage.setItem("aiep.token", t);
    else sessionStorage.removeItem("aiep.token");
  },
  onUnauthorized(cb: () => void) { onUnauthorized = cb; },
};

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const res = await fetch(`/api/v1${path}`, { ...init, headers });
  if (!res.ok) {
    const problem = (await res.json().catch(() => null)) as Problem | null;
    if (res.status === 401 && token) { auth.set(null); onUnauthorized(); }
    throw new ApiError(res.status, problem);
  }
  return (res.status === 204 ? undefined : await res.json()) as T;
}

export const api = {
  login: (email: string, password: string) =>
    request<{ access_token: string; expires_in: number }>("/auth/login", {
      method: "POST", body: JSON.stringify({ email, password }),
    }),
  me: () => request<User>("/auth/me"),
  listProjects: (params: { cursor?: string; status?: string } = {}) => {
    const q = new URLSearchParams(Object.entries(params).filter(([, v]) => v) as [string, string][]);
    return request<Page<Project>>(`/projects?${q}`);
  },
  getProject: (id: string) => request<ProjectDetail>(`/projects/${id}`),
  timeline: (id: string) => request<Page<TimelineEvent>>(`/projects/${id}/timeline`),
  createProject: (body: { name: string; requirement_text: string; budget_usd?: string }, idempotencyKey: string) =>
    request<Project>("/projects", {
      method: "POST", body: JSON.stringify(body), headers: { "Idempotency-Key": idempotencyKey },
    }),
  overview: () => request<PortfolioOverview>("/analytics/overview"),
  tasks: (projectId: string) => request<TaskBoard>(`/projects/${projectId}/tasks`),
  createTask: (projectId: string, body: { kind: TaskKind; title: string; parent_id?: string | null; priority?: Priority }) =>
    request<Task>(`/projects/${projectId}/tasks`, { method: "POST", body: JSON.stringify(body) }),
  updateTask: (task: Pick<Task, "id" | "version">, body: { status?: TaskStatus; priority?: Priority; title?: string }) =>
    request<Task>(`/tasks/${task.id}`, { method: "PATCH", body: JSON.stringify(body), headers: { "If-Match": String(task.version) } }),
  addDependency: (taskId: string, dependsOn: string, relation: "blocks" | "follows" = "blocks") =>
    request<Dependency>(`/tasks/${taskId}/dependencies`, { method: "POST", body: JSON.stringify({ depends_on_task_id: dependsOn, relation }) }),
  syncNow: (projectId: string) => request<{ status: string }>(`/projects/${projectId}/openproject/sync`, { method: "POST" }),
};
