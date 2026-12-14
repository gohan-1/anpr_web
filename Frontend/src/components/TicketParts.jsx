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

// How many folders have a direction in their camera file, and what the check said about them.
export function DirectionNumbers({ numbers }) {
  if (!numbers) return null;
  const of = (part, whole) => (whole ? `${pct(part / whole)} of ${n(whole)}` : "");
  return (
    <section className="panel">
      <h2>Direction in the camera file</h2>
      <p className="muted small">Only folders whose file names a direction are checked. The others go on without a check.</p>
      <div className="statrow statrow--4">
        <div className="stat"><span className="stat__value">{n(numbers.with_direction)}</span><span className="stat__label">Have a direction</span>
          <span className="stat__hint">{of(numbers.with_direction, numbers.folders)} folders</span></div>
        <div className="stat"><span className="stat__value">{n(numbers.without_direction)}</span><span className="stat__label">Have no direction</span>
          <span className="stat__hint">{of(numbers.without_direction, numbers.folders)} folders</span></div>
        <div className="stat"><span className="stat__value">{n(numbers.right)}</span><span className="stat__label">Right direction</span>
          <span className="stat__hint">{of(numbers.right, numbers.with_direction)} with a direction</span></div>
        <div className="stat"><span className="stat__value">{n(numbers.wrong)}</span><span className="stat__label">Wrong direction</span>
          <span className="stat__hint">{of(numbers.wrong, numbers.with_direction)} with a direction</span></div>
      </div>
      {numbers.waiting > 0 && <p className="muted small">{n(numbers.waiting)} more with a direction are still being read and are not checked yet.</p>}
    </section>
  );
}

// Where the pictures were taken: the site, then its gate and camera in small letters below.
export function SiteCell({ site }) {
  if (!site || !(site.location || site.entrance || site.camera_ip)) return <span className="muted">–</span>;
  return (
    <span className="tk-site">
      <span>{site.location || "–"}</span>
      <span className="muted small">{[site.entrance, site.camera_ip && `camera ${site.camera_ip}`].filter(Boolean).join(" · ") || "–"}</span>
    </span>
  );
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
