import type { EventEnvelope } from "./types";

/** Parse an SSE byte stream into events. Exported for tests. */
export function createSseParser(onEvent: (e: { id?: string; event?: string; data: string }) => void) {
  let buf = "";
  return (chunk: string) => {
    buf += chunk.replace(/\r\n/g, "\n");
    let idx: number;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      const ev: { id?: string; event?: string; data: string } = { data: "" };
      const data: string[] = [];
      for (const line of block.split("\n")) {
        if (!line || line.startsWith(":")) continue;
        const colon = line.indexOf(":");
        const field = colon < 0 ? line : line.slice(0, colon);
        const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
        if (field === "data") data.push(value);
        else if (field === "id") ev.id = value;
        else if (field === "event") ev.event = value;
      }
      if (data.length) { ev.data = data.join("\n"); onEvent(ev); }
    }
  };
}

/**
 * Subscribe to /api/v1/events/stream. EventSource can't send Authorization headers, so this uses
 * fetch streaming and reconnects with Last-Event-ID (resumes from the Redis Stream position).
 */
export function subscribeEvents(
  opts: { token: string; projectId?: string; onEvent: (e: EventEnvelope) => void; onStatus?: (s: "open" | "retrying") => void },
): () => void {
  const ctrl = new AbortController();
  let lastId: string | undefined;
  let delay = 1000;

  const run = async () => {
    while (!ctrl.signal.aborted) {
      try {
        const q = opts.projectId ? `?project_id=${encodeURIComponent(opts.projectId)}` : "";
        const headers: Record<string, string> = { Authorization: `Bearer ${opts.token}`, Accept: "text/event-stream" };
        if (lastId) headers["Last-Event-ID"] = lastId;
        const res = await fetch(`/api/v1/events/stream${q}`, { headers, signal: ctrl.signal });
        if (!res.ok || !res.body) throw new Error(`stream ${res.status}`);
        opts.onStatus?.("open");
        delay = 1000;
        const parse = createSseParser((e) => {
          if (e.id) lastId = e.id;
          try { opts.onEvent(JSON.parse(e.data) as EventEnvelope); } catch { /* ignore malformed */ }
        });
        const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          parse(value);
        }
      } catch {
        if (ctrl.signal.aborted) return;
      }
      opts.onStatus?.("retrying");
      await new Promise((r) => setTimeout(r, delay));
      delay = Math.min(delay * 2, 30000);
    }
  };
  void run();
  return () => ctrl.abort();
}
