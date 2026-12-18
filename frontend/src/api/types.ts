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

export type TaskKind = "epic" | "story" | "task" | "bug" | "rework";
export type TaskStatus = "new" | "ready" | "in_progress" | "in_review" | "blocked" | "done" | "cancelled";
export type Priority = "low" | "normal" | "high" | "critical";
export const TASK_STATUSES: TaskStatus[] = ["new", "ready", "in_progress", "in_review", "blocked", "done", "cancelled"];
export const PRIORITIES: Priority[] = ["low", "normal", "high", "critical"];

export interface Task {
  id: string; project_id: string; parent_id: string | null; kind: TaskKind; title: string;
  description: string | null; status: TaskStatus; priority: Priority; assigned_agent: string | null;
  openproject_id: number | null; openproject_sync_dirty: boolean; openproject_sync_error: string | null;
  synced_at: string | null; version: number; created_at: string; updated_at: string;
}

export interface Dependency {
  task_id: string; depends_on_task_id: string; relation: "blocks" | "follows";
  openproject_relation_id: number | null; openproject_sync_error: string | null;
}

export interface TaskBoard { tasks: Task[]; dependencies: Dependency[]; openproject_url: string | null }

export interface ProjectDetail extends Project {
  summary: { tasks_by_status: Record<string, number>; pending_approvals: number; active_executions: number };
  openproject: { enabled: boolean; project_id: number | null; url: string | null; synced_at: string | null; sync_pending: boolean; error: string | null };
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

// ---------------------------------------------------------------- Phase 3: workflow, approvals, agents, artifacts
export type WorkflowStatus = "queued" | "running" | "interrupted" | "completed" | "failed" | "cancelled";
export interface WorkflowRun {
  id: string; project_id: string; graph_name: string; status: WorkflowStatus; current_node: string | null;
  pending_interrupt: {
    kind?: string; approval_id?: string; type?: string; a2a_task_id?: string; skill?: string; node?: string;
    pull_request_id?: string; number?: number;
  } | null; outcome: string | null;
  error: string | null; attempts: number; started_at: string | null; finished_at: string | null;
  created_at: string; updated_at: string;
}

export type ApprovalStatus = "pending" | "approved" | "changes_requested" | "rejected" | "expired" | "cancelled";
export type ApprovalDecision = "approve" | "request_changes" | "reject";
export interface Approval {
  id: string; project_id: string; project_name: string | null; workflow_run_id: string | null; type: string;
  status: ApprovalStatus; requested_by: string; decided_by: string | null; decision_comment: string | null;
  context: Record<string, unknown> & {
    srs_artifact_id?: string; revision?: number; title?: string; summary?: string; revisions_left?: number;
    architecture_artifact_id?: string; schema_artifact_id?: string; api_artifact_id?: string; review_artifact_id?: string;
    supervisor_verdict?: string; findings?: number;
  };
  due_at: string | null; decided_at: string | null; created_at: string;
}

export interface Agent {
  id: string; name: string; role: string; card_url: string; default_model: string | null; enabled: boolean;
  last_seen_at: string | null; skills: string[]; description: string | null; version: string | null;
  active_executions: number; failed_last_24h: number; circuit: "closed" | "open" | "half_open";
}

export type ExecutionStatus = "queued" | "running" | "waiting" | "succeeded" | "failed" | "cancelled";
export interface Execution {
  id: string; project_id: string; task_id: string | null; agent_id: string; agent_name: string | null; skill: string;
  workflow_node: string | null; status: ExecutionStatus; attempt: number; model: string | null;
  prompt_tokens: number; completion_tokens: number; cost_usd: string; started_at: string | null;
  finished_at: string | null; error_class: string | null; error_message: string | null; created_at: string;
}
export interface LLMCall {
  id: string; model: string; provider: string | null; prompt_tokens: number; completion_tokens: number;
  cost_usd: string | null; latency_ms: number | null; status: string; created_at: string;
}
export interface A2AMessageRef { message_id: string; direction: string; role: string; parts_summary: Record<string, unknown>; created_at: string }
export interface A2ATaskRef { id: string; remote_task_id: string; agent_url: string; state: string; last_event_at: string | null; messages: A2AMessageRef[] }
export interface ToolInvocation {
  id: string; server: string; tool: string; decision: "allowed" | "denied"; reason: string | null;
  args_redacted: Record<string, unknown> | null; exit_code: number | null; duration_ms: number | null;
  result_summary: string | null; error: string | null; workspace_key: string | null; created_at: string;
}
export interface ExecutionDetail extends Execution {
  llm_calls: LLMCall[]; a2a_tasks: A2ATaskRef[]; artifacts: Artifact[]; tool_invocations?: ToolInvocation[];
}

// ---- development (Phase 5)
export type CIStatus = "pending" | "success" | "failure" | "neutral";
export interface Repository { id: string; project_id: string; full_name: string; default_branch: string; github_repo_id: number; created_at: string }
export interface TestRun { id: string; task_id: string; source: "ci" | "sandbox" | "qa_agent"; head_sha: string | null; status: "running" | "passed" | "failed" | "error"; total: number | null; failed: number | null; created_at: string }
export interface PullRequest {
  id: string; task_id: string | null; task_title: string | null; number: number; url: string | null; title: string | null;
  head_branch: string; base_branch: string | null; head_sha: string; state: "open" | "closed" | "merged"; ci_status: CIStatus;
  created_at: string; test_runs: TestRun[];
}
export interface WorkspaceInfo { id: string; task_id: string | null; key: string; repo_full_name: string; branch: string; base_branch: string; status: "active" | "destroyed"; created_at: string; destroyed_at: string | null }
export interface Development {
  repository: Repository | null; github_configured: boolean; tools_configured: boolean;
  pull_requests: PullRequest[]; workspaces: WorkspaceInfo[]; sandbox_test_runs: TestRun[];
}

export type ArtifactKind = "analysis" | "srs" | "plan" | "review" | "architecture" | "schema" | "api_spec" | "test_report" | "log" | "llm_trace" | "deploy_doc";
export interface Artifact {
  id: string; project_id: string; kind: ArtifactKind; name: string; version: number; sha256: string;
  size_bytes: number; content_type: string; created_at: string;
}

export interface SrsRequirement { id: string; statement: string; priority: string; rationale?: string | null }
export interface AcceptanceCriterion { id: string; given: string; when: string; then: string; requirement_ids: string[] }
export interface Srs {
  title: string; summary: string; scope?: string; functional_requirements: SrsRequirement[];
  non_functional_requirements: SrsRequirement[]; acceptance_criteria: AcceptanceCriterion[];
  assumptions: string[]; out_of_scope?: string[]; open_questions: string[];
}
export interface PlanItem {
  ref: string; title: string; description?: string; priority?: string; skill?: string; estimate_hours?: number | null;
  depends_on?: string[]; acceptance_criteria?: string[]; stories?: PlanItem[]; tasks?: PlanItem[];
}
export interface WorkPlan { summary?: string; epics: PlanItem[] }

// ---------------------------------------------------------------- Phase 4: architecture documents
export interface ArchComponent { name: string; responsibility: string; technology?: string; interfaces?: string[] }
export interface DecisionRecord { id: string; title: string; decision: string; rationale: string; alternatives?: string[] }
export interface ArchitectureDesign {
  overview: string; style?: string; components: ArchComponent[]; data_flows?: string[]; decisions?: DecisionRecord[];
  deployment?: string; security?: string; risks?: string[];
  requirement_mapping?: { requirement_id: string; approach: string }[]; diagram_mermaid?: string;
}
export interface SchemaDesign {
  entities: { name: string; description?: string; fields: { name: string; type: string; nullable?: boolean; description?: string }[]; relations?: string[] }[];
  indexes?: string[]; notes?: string;
}
export interface ApiDesign {
  base_path?: string; auth_scheme?: string; error_format?: string;
  endpoints: { method: string; path: string; summary: string; request?: string; response?: string; auth?: string; requirement_ids?: string[] }[];
}
export interface ArchitectureReview {
  verdict: "accept" | "revise"; summary: string;
  findings: { severity: string; area: string; description: string; suggestion?: string }[];
  requirement_coverage: Record<string, string>;
}

// ---- QA, governance, analytics (Phase 6)
export type Coverage = "covered" | "partial" | "missing";
export interface ReviewFinding { severity: "low" | "medium" | "high" | "critical"; area: string; file?: string; description: string; suggestion?: string }
export interface CodeReview { verdict: "approve" | "request_changes"; summary: string; findings: ReviewFinding[]; acceptance_coverage: Record<string, Coverage> }
export interface DeliverableReport { verdict: "ready" | "not_ready"; summary: string; requirement_coverage: Record<string, Coverage>; gaps: string[]; release_notes: string }
export interface PullRequestRow extends PullRequest { project_id: string | null; project_name: string | null }
export interface CostAnalytics {
  days: number; total_calls: number; total_cost_usd: string;
  by_model: { model: string; calls: number; prompt_tokens: number; completion_tokens: number; cost_usd: string }[];
  by_agent: { agent: string; calls: number; cost_usd: string }[];
  by_project: { project_id: string; name: string; calls: number; cost_usd: string }[];
  daily: { day: string; calls: number; cost_usd: string }[];
}
export interface DeliveryAnalytics {
  project_id: string | null; tasks_by_status: Record<string, number>; rework_bugs: number;
  pull_requests: { total: number; open: number; merged: number; closed: number };
  ci: { runs: number; pass_rate: number | null; first_time_pass_rate: number | null };
  approvals: { type: string; decided: number; median_hours: number }[];
  tool_calls: Record<string, number>;
}
