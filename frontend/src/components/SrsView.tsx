import type { Srs } from "../api/types";

/** Read-only SRS document: requirements, Given/When/Then acceptance criteria, assumptions, open questions. */
export function SrsView({ srs }: { srs: Srs }) {
  return (
    <article className="srs">
      <h3>{srs.title}</h3>
      <p>{srs.summary}</p>
      {srs.scope && <p className="muted">{srs.scope}</p>}
      <ReqTable title="Functional requirements" rows={srs.functional_requirements} />
      {srs.non_functional_requirements.length > 0 && (
        <ReqTable title="Non-functional requirements" rows={srs.non_functional_requirements} />
      )}
      <h4>Acceptance criteria</h4>
      <ul className="ac-list">
        {srs.acceptance_criteria.map((ac) => (
          <li key={ac.id}>
            <code>{ac.id}</code> <b>Given</b> {ac.given} <b>when</b> {ac.when} <b>then</b> {ac.then}
            {ac.requirement_ids.length > 0 && <small className="muted"> ({ac.requirement_ids.join(", ")})</small>}
          </li>
        ))}
      </ul>
      <List title="Assumptions" items={srs.assumptions} />
      <List title="Out of scope" items={srs.out_of_scope ?? []} />
      <List title="Open questions" items={srs.open_questions} />
    </article>
  );
}

function ReqTable({ title, rows }: { title: string; rows: Srs["functional_requirements"] }) {
  return (
    <>
      <h4>{title}</h4>
      <table className="grid">
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              <td><code>{r.id}</code></td>
              <td>{r.statement}{r.rationale && <div className="muted small">{r.rationale}</div>}</td>
              <td><span className={`badge prio-${r.priority}`}>{r.priority}</span></td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

function List({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return (
    <>
      <h4>{title}</h4>
      <ul>{items.map((i) => <li key={i}>{i}</li>)}</ul>
    </>
  );
}
