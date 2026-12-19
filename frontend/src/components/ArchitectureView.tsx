import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { ApiDesign, ArchitectureDesign, ArchitectureReview, SchemaDesign } from "../api/types";

/** Loads one immutable artifact's JSON (cached forever). */
export function useArtifact<T>(id: string | undefined | null) {
  return useQuery({
    queryKey: ["artifact", id],
    queryFn: () => api.artifactContent<T>(id ?? ""),
    enabled: !!id,
    staleTime: Infinity,
  });
}

export function ArchitectureDoc({ arch }: { arch: ArchitectureDesign }) {
  return (
    <article className="srs">
      <h3>Architecture {arch.style && <small className="muted">· {arch.style}</small>}</h3>
      <p className="requirement">{arch.overview}</p>
      <h4>Components</h4>
      <table className="grid">
        <tbody>
          {arch.components.map((c) => (
            <tr key={c.name}>
              <td><b>{c.name}</b></td>
              <td>{c.responsibility}{c.interfaces?.length ? <div className="muted small">{c.interfaces.join(" · ")}</div> : null}</td>
              <td><code className="small">{c.technology}</code></td>
            </tr>
          ))}
        </tbody>
      </table>
      {arch.decisions && arch.decisions.length > 0 && (
        <>
          <h4>Decisions</h4>
          <ul className="ac-list">
            {arch.decisions.map((d) => (
              <li key={d.id}><code>{d.id}</code> <b>{d.title}</b>: {d.decision} <span className="muted">({d.rationale})</span></li>
            ))}
          </ul>
        </>
      )}
      {arch.requirement_mapping && arch.requirement_mapping.length > 0 && (
        <>
          <h4>Requirement mapping</h4>
          <ul className="ac-list">{arch.requirement_mapping.map((m) => <li key={m.requirement_id}><code>{m.requirement_id}</code> {m.approach}</li>)}</ul>
        </>
      )}
      {arch.security && (<><h4>Security</h4><p className="requirement">{arch.security}</p></>)}
      {arch.deployment && (<><h4>Deployment</h4><p className="requirement">{arch.deployment}</p></>)}
      {arch.risks && arch.risks.length > 0 && (<><h4>Risks</h4><ul>{arch.risks.map((r) => <li key={r}>{r}</li>)}</ul></>)}
      {arch.diagram_mermaid && (
        <details>
          <summary>Component diagram (Mermaid)</summary>
          <pre className="code">{arch.diagram_mermaid}</pre>
        </details>
      )}
    </article>
  );
}

export function SchemaDoc({ schema }: { schema: SchemaDesign }) {
  return (
    <article className="srs">
      <h3>Data model</h3>
      {schema.entities.map((e) => (
        <div key={e.name}>
          <h4>{e.name} {e.description && <small className="muted">{e.description}</small>}</h4>
          <table className="grid">
            <tbody>
              {e.fields.map((f) => (
                <tr key={f.name}><td><code>{f.name}</code></td><td><code className="small">{f.type}{f.nullable ? " null" : ""}</code></td><td className="small">{f.description}</td></tr>
              ))}
            </tbody>
          </table>
          {e.relations && e.relations.length > 0 && <p className="small muted">{e.relations.join(" · ")}</p>}
        </div>
      ))}
      {schema.indexes && schema.indexes.length > 0 && (<><h4>Indexes</h4><ul>{schema.indexes.map((i) => <li key={i}><code>{i}</code></li>)}</ul></>)}
    </article>
  );
}

export function ApiDoc({ spec }: { spec: ApiDesign }) {
  return (
    <article className="srs">
      <h3>API <small className="muted">{spec.base_path} {spec.auth_scheme && `· ${spec.auth_scheme}`}</small></h3>
      <table className="grid">
        <tbody>
          {spec.endpoints.map((e) => (
            <tr key={`${e.method} ${e.path}`}>
              <td><code className={`method m-${e.method}`}>{e.method}</code></td>
              <td><code>{e.path}</code></td>
              <td>{e.summary}{e.response && <div className="muted small">→ {e.response}</div>}</td>
              <td className="small">{e.requirement_ids?.join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </article>
  );
}

export function ReviewDoc({ review }: { review: ArchitectureReview }) {
  const gaps = Object.entries(review.requirement_coverage ?? {}).filter(([, v]) => v !== "covered");
  return (
    <article className="srs" aria-label="Supervisor review">
      <h3>Supervisor review <span className={`badge verdict-${review.verdict}`}>{review.verdict}</span></h3>
      <p>{review.summary}</p>
      {review.findings.length > 0 && (
        <ul className="ac-list">
          {review.findings.map((f, i) => (
            <li key={i}><span className={`badge sev-${f.severity}`}>{f.severity}</span> <b>{f.area}</b>: {f.description}
              {f.suggestion && <div className="muted small">Suggestion: {f.suggestion}</div>}</li>
          ))}
        </ul>
      )}
      {gaps.length > 0 && <p className="small">Coverage gaps: {gaps.map(([k, v]) => `${k} (${v})`).join(", ")}</p>}
    </article>
  );
}

/** All design documents for an architecture approval or project. */
export function ArchitectureBundle({ ids }: { ids: { architecture?: string | null; schema?: string | null; api?: string | null; review?: string | null } }) {
  const arch = useArtifact<{ arch: ArchitectureDesign }>(ids.architecture);
  const schema = useArtifact<{ schema_design: SchemaDesign }>(ids.schema);
  const spec = useArtifact<{ api_design: ApiDesign }>(ids.api);
  const review = useArtifact<{ review: ArchitectureReview }>(ids.review);
  // Show only documents with the expected content: a wrong or older-format document is skipped, never a crash.
  const r = review.data?.review, a = arch.data?.arch, s = schema.data?.schema_design, p = spec.data?.api_design;
  const loading = [review, arch, schema, spec].some((q) => q.isLoading);
  return (
    <>
      {r && <ReviewDoc review={r} />}
      {a && <ArchitectureDoc arch={a} />}
      {s && <SchemaDoc schema={s} />}
      {p && <ApiDoc spec={p} />}
      {loading && <p className="muted">Loading design…</p>}
      {!loading && !r && !a && !s && !p && <p className="muted">No design documents to show.</p>}
    </>
  );
}
