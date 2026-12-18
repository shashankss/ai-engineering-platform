export function PlaceholderPage({ title, phase, description }: { title: string; phase: number; description: string }) {
  return (
    <>
      <div className="page-head"><h1>{title}</h1></div>
      <section className="card">
        <p>{description}</p>
        <p className="muted">Planned for Phase {phase} (see docs/implementation-plan.md).</p>
      </section>
    </>
  );
}
