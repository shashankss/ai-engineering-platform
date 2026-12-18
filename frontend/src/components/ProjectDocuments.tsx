import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import type { Srs, WorkPlan } from "../api/types";
import { PlanPreview } from "./PlanPreview";
import { SrsView } from "./SrsView";

/** Latest SRS and work plan produced by the Supervisor for a project. */
export function ProjectDocuments({ projectId }: { projectId: string }) {
  const artifacts = useQuery({ queryKey: ["project", projectId, "artifacts"], queryFn: () => api.artifacts(projectId) });
  const latest = (kind: string) => artifacts.data?.filter((a) => a.kind === kind).sort((a, b) => b.version - a.version)[0];
  const srsMeta = latest("srs");
  const planMeta = latest("plan");
  const srs = useQuery({
    queryKey: ["artifact", srsMeta?.id],
    queryFn: () => api.artifactContent<{ srs: Srs }>(srsMeta?.id ?? ""),
    enabled: !!srsMeta,
    staleTime: Infinity, // artifacts are immutable
  });
  const plan = useQuery({
    queryKey: ["artifact", planMeta?.id],
    queryFn: () => api.artifactContent<{ plan: WorkPlan }>(planMeta?.id ?? ""),
    enabled: !!planMeta,
    staleTime: Infinity,
  });
  const [tab, setTab] = useState<"srs" | "plan">("srs");
  if (!srsMeta && !planMeta) return null;
  return (
    <section className="card">
      <div className="page-head">
        <h2>Specification</h2>
        <span className="tabs" role="tablist">
          <button role="tab" aria-selected={tab === "srs"} className={tab === "srs" ? "" : "secondary"} onClick={() => setTab("srs")}>
            SRS {srsMeta && `v${srsMeta.version}`}
          </button>
          <button role="tab" aria-selected={tab === "plan"} className={tab === "plan" ? "" : "secondary"} onClick={() => setTab("plan")} disabled={!planMeta}>
            Plan
          </button>
        </span>
      </div>
      {tab === "srs" && (srs.data ? <SrsView srs={srs.data.srs} /> : <p className="muted">Loading SRS…</p>)}
      {tab === "plan" && (plan.data ? <PlanPreview plan={plan.data.plan} /> : <p className="muted">No plan yet.</p>)}
    </section>
  );
}
