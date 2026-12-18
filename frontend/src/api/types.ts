// Mirrors backend/app/domain/schemas.py. Phase 1 follow-up: generate from /api/v1/openapi.json.
export type ProjectStatus =
  | "draft" | "planning" | "architecture" | "development" | "qa" | "release" | "completed" | "cancelled" | "blocked";
export type ProjectHealth = "green" | "amber" | "red";
export type UserRole = "admin" | "approver" | "member" | "viewer";

export interface User { id: string; email: string; display_name: string; role: UserRole }

export interface Project {
  id: string; slug: string; name: string; description: string | null;
  status: ProjectStatus; health: ProjectHealth; owner_id: string; openproject_id: number | null;
  budget_usd: string | null; spent_usd: string; version: number; created_at: string; updated_at: string;
}

export interface ProjectDetail extends Project {
  summary: { tasks_by_status: Record<string, number>; pending_approvals: number; active_executions: number };
  latest_requirement: { id: string; revision: number; raw_text: string; status: string; created_at: string } | null;
}

export interface Page<T> { items: T[]; next_cursor: string | null }

export interface TimelineEvent {
  event_id: string; event_type: string; occurred_at: string; actor_type: string; actor_id: string;
  entity_type: string; entity_id: string | null; data: Record<string, unknown>;
}

export interface PortfolioOverview {
  projects_by_status: Record<string, number>; projects_by_health: Record<string, number>;
  pending_approvals: number; blocked_tasks: number; active_executions: number;
}

export interface EventEnvelope {
  event_id: string; event_type: string; version: number; occurred_at: string;
  actor: { type: string; id: string }; project_id: string | null;
  entity: { type: string; id: string | null }; trace_id: string | null; data: Record<string, unknown>;
}

export interface Problem { type: string; title: string; status: number; detail?: string; errors?: unknown[] }
