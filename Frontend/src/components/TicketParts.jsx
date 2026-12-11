import Plate from "./Plate.jsx";

// Shared by the ticket pages: the six types, and how a plate is shown everywhere.
export const TYPES = [
  { key: "trip", label: "Trip", about: "A trip was made. The plate came from OCR, the LLM or a person." },
  { key: "llm", label: "LLM", about: "OCR was not sure enough, so the LLM was asked." },
  { key: "manual", label: "Manual review", about: "A person has to decide, or has decided." },
  { key: "discard", label: "Discarded", about: "No plate, or a confidence too low to use." },
  { key: "wrong_direction", label: "Wrong direction", about: "The car drove the wrong way for its gate." },
  { key: "failed", label: "Failed", about: "A stage gave up on it after its retries." },
];
export const typeOf = (key) => TYPES.find((t) => t.key === key);
export const pct = (v) => (v == null ? "–" : `${Math.round(v * 100)}%`);
export const n = (v) => (v == null ? "–" : v.toLocaleString());
export const when = (v) => (v ? new Date(v).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "–");

export function TypeChip({ type }) {
  const t = typeOf(type);
  return <span className={`tk-type rt--${type}`}><i className="rt-dot" aria-hidden="true" />{t?.label ?? type}</span>;
}

// A plate as three parts, always in the same order: code, number, country. Then how sure the reader was.
export function PlateCell({ plate, size = "sm", empty = "No plate" }) {
  if (!plate || !plate.number) return <span className="muted">{empty}</span>;
  return (
    <span className="tk-plate">
      <span className="tk-code" title="Plate code">{plate.code || "–"}</span>
      <Plate value={plate.number} size={size} />
      {plate.city && <span className="tk-city" title="Country or emirate">{plate.city}</span>}
      {plate.confidence != null && <span className="muted small" title="Plate confidence">{pct(plate.confidence)}</span>}
    </span>
  );
}
