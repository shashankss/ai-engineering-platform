import type { PlanItem, WorkPlan } from "../api/types";

/** The Supervisor's work breakdown as generated (before/independent of edits made in OpenProject). */
export function PlanPreview({ plan }: { plan: WorkPlan }) {
  return (
    <div className="plan">
      {plan.summary && <p className="muted">{plan.summary}</p>}
      <ul className="plan-tree">
        {plan.epics.map((e) => <Item key={e.ref} item={e} kind="epic" />)}
      </ul>
    </div>
  );
}

function Item({ item, kind }: { item: PlanItem; kind: "epic" | "story" | "task" }) {
  const children = kind === "epic" ? item.stories ?? [] : kind === "story" ? item.tasks ?? [] : [];
  const childKind = kind === "epic" ? "story" : "task";
  return (
    <li>
      <span className={`kind kind-${kind}`}>{kind}</span> <code>{item.ref}</code> {item.title}
      {item.skill && kind === "task" && <small className="muted"> · {item.skill}</small>}
      {item.estimate_hours ? <small className="muted"> · {item.estimate_hours} h</small> : null}
      {item.depends_on && item.depends_on.length > 0 && <small className="muted"> · after {item.depends_on.join(", ")}</small>}
      {item.acceptance_criteria && item.acceptance_criteria.length > 0 && (
        <small className="muted"> · {item.acceptance_criteria.join(", ")}</small>
      )}
      {children.length > 0 && <ul>{children.map((c) => <Item key={c.ref} item={c} kind={childKind} />)}</ul>}
    </li>
  );
}
