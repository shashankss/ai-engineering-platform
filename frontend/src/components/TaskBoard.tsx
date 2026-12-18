import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState, type FormEvent } from "react";
import { api, ApiError } from "../api/client";
import { TASK_STATUSES, type Task, type TaskKind, type TaskStatus } from "../api/types";
import { Badge } from "./Badge";

const CHILD_KINDS: Record<TaskKind, TaskKind[]> = {
  epic: ["story", "task", "bug"], story: ["task", "bug"], task: ["bug"], bug: [], rework: [],
};

export function TaskBoard({ projectId }: { projectId: string }) {
  const qc = useQueryClient();
  const board = useQuery({ queryKey: ["project", projectId, "tasks"], queryFn: () => api.tasks(projectId) });
  const [error, setError] = useState<string | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: ["project", projectId] });
  const onError = (e: unknown) => setError(e instanceof ApiError ? e.message : "Request failed");

  const setStatus = useMutation({
    mutationFn: ({ task, status }: { task: Task; status: TaskStatus }) => api.updateTask(task, { status }),
    onSuccess: () => { setError(null); void refresh(); }, onError,
  });

  const { roots, children, blockedBy } = useMemo(() => {
    const tasks = board.data?.tasks ?? [];
    const children = new Map<string, Task[]>();
    for (const t of tasks) if (t.parent_id) children.set(t.parent_id, [...(children.get(t.parent_id) ?? []), t]);
    const byId = new Map(tasks.map((t) => [t.id, t]));
    const blockedBy = new Map<string, Task[]>();
    for (const d of board.data?.dependencies ?? []) {
      const dep = byId.get(d.depends_on_task_id);
      if (dep) blockedBy.set(d.task_id, [...(blockedBy.get(d.task_id) ?? []), dep]);
    }
    return { roots: tasks.filter((t) => !t.parent_id || !byId.has(t.parent_id)), children, blockedBy };
  }, [board.data]);

  if (board.isLoading) return <p>Loading tasks…</p>;
  if (board.error) return <p className="error">Could not load tasks.</p>;

  const row = (t: Task, depth: number): React.ReactNode => (
    <div key={t.id}>
      <div className="task-row" style={{ paddingLeft: depth * 22 }}>
        <span className={`kind kind-${t.kind}`}>{t.kind}</span>
        <span className="task-title">{t.title}
          {(blockedBy.get(t.id) ?? []).length > 0 && (
            <small className="muted"> · after {(blockedBy.get(t.id) ?? []).map((d) => d.title).join(", ")}</small>
          )}
        </span>
        <SyncChip task={t} baseUrl={board.data?.openproject_url ?? null} />
        <select aria-label={`Status of ${t.title}`} value={t.status} disabled={setStatus.isPending}
          onChange={(e) => setStatus.mutate({ task: t, status: e.target.value as TaskStatus })}>
          {TASK_STATUSES.map((s) => <option key={s} value={s}>{s.replace("_", " ")}</option>)}
        </select>
      </div>
      {(children.get(t.id) ?? []).map((c) => row(c, depth + 1))}
    </div>
  );

  return (
    <>
      {error && <p role="alert" className="error">{error}</p>}
      {roots.length === 0 ? <p className="muted">No tasks yet. Add an epic or task below (the Supervisor agent will generate plans from Phase 3).</p>
        : <div className="task-tree">{roots.map((t) => row(t, 0))}</div>}
      <AddTaskForm projectId={projectId} tasks={board.data?.tasks ?? []} onDone={refresh} />
    </>
  );
}

function SyncChip({ task, baseUrl }: { task: Task; baseUrl: string | null }) {
  if (task.openproject_sync_error) return <span className="badge status-blocked" title={task.openproject_sync_error}>sync error</span>;
  if (task.openproject_sync_dirty) return <span className="badge" title="Waiting to be pushed to OpenProject">syncing</span>;
  if (task.openproject_id) {
    const href = baseUrl ? baseUrl.replace(/\/projects\/\d+\/work_packages$/, `/work_packages/${task.openproject_id}`) : null;
    return href ? <a className="badge health-green" href={href} target="_blank" rel="noreferrer">OP #{task.openproject_id}</a>
      : <Badge value={`OP #${task.openproject_id}`} kind="health" />;
  }
  return null;
}

function AddTaskForm({ projectId, tasks, onDone }: { projectId: string; tasks: Task[]; onDone: () => void }) {
  const [title, setTitle] = useState("");
  const [parentId, setParentId] = useState("");
  const [dependsOn, setDependsOn] = useState("");
  const parent = tasks.find((t) => t.id === parentId);
  const kinds: TaskKind[] = parent ? CHILD_KINDS[parent.kind] : ["epic", "task", "bug"];
  const [kind, setKind] = useState<TaskKind>("epic");
  const effectiveKind = kinds.includes(kind) ? kind : kinds[0];
  const m = useMutation({
    mutationFn: async () => {
      if (!effectiveKind) throw new Error("This item cannot have children");
      const t = await api.createTask(projectId, { kind: effectiveKind, title, parent_id: parentId || null });
      if (dependsOn) await api.addDependency(t.id, dependsOn);
      return t;
    },
    onSuccess: () => { setTitle(""); setDependsOn(""); onDone(); },
  });
  const submit = (e: FormEvent) => { e.preventDefault(); m.mutate(); };
  return (
    <form className="add-task" onSubmit={submit} aria-label="Add task">
      <select aria-label="Parent" value={parentId} onChange={(e) => setParentId(e.target.value)}>
        <option value="">(top level)</option>
        {tasks.filter((t) => CHILD_KINDS[t.kind].length).map((t) => <option key={t.id} value={t.id}>{t.kind}: {t.title}</option>)}
      </select>
      <select aria-label="Kind" value={effectiveKind} onChange={(e) => setKind(e.target.value as TaskKind)}>
        {kinds.map((k) => <option key={k} value={k}>{k}</option>)}
      </select>
      <input aria-label="Title" placeholder="Title" value={title} onChange={(e) => setTitle(e.target.value)} required maxLength={255} />
      <select aria-label="Blocked by" value={dependsOn} onChange={(e) => setDependsOn(e.target.value)}>
        <option value="">(no dependency)</option>
        {tasks.map((t) => <option key={t.id} value={t.id}>after: {t.title}</option>)}
      </select>
      <button type="submit" disabled={m.isPending || !effectiveKind}>Add</button>
      {m.error && <span role="alert" className="error">{m.error instanceof ApiError ? m.error.message : String(m.error)}</span>}
    </form>
  );
}
