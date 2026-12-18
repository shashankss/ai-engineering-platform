import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { subscribeEvents } from "../api/sse";
import type { EventEnvelope } from "../api/types";
import { useAuth } from "../auth/AuthContext";

/** Live domain events; also invalidates cached queries so pages refresh themselves. */
export function useLiveEvents(projectId?: string, max = 50) {
  const { token } = useAuth();
  const qc = useQueryClient();
  const [events, setEvents] = useState<EventEnvelope[]>([]);
  const [status, setStatus] = useState<"connecting" | "open" | "retrying">("connecting");

  useEffect(() => {
    if (!token) return;
    return subscribeEvents({
      token,
      projectId,
      onStatus: setStatus,
      onEvent: (e) => {
        setEvents((prev) => [e, ...prev].slice(0, max));
        void qc.invalidateQueries({ queryKey: ["projects"] });
        void qc.invalidateQueries({ queryKey: ["overview"] });
        if (/^(approval|workflow|agent|a2a|artifact|requirement|plan)\./.test(e.event_type)) {
          void qc.invalidateQueries({ queryKey: ["approvals"] });
          void qc.invalidateQueries({ queryKey: ["agents"] });
          void qc.invalidateQueries({ queryKey: ["executions"] });
        }
        if (e.project_id) void qc.invalidateQueries({ queryKey: ["project", e.project_id] });
      },
    });
  }, [token, projectId, max, qc]);

  return { events, status };
}
