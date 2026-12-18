export function Badge({ value, kind = "status" }: { value: string; kind?: "status" | "health" }) {
  return <span className={`badge ${kind}-${value}`}>{value.replace(/_/g, " ")}</span>;
}
