import { useState } from "react";

// A tiny trend line of one number (e.g. how many items wait in a stage's line).
// Single series: no legend; the card's text names it and states the current value.
// Hovering shows the value under the pointer; the svg label states first and last value for screen readers.
const W = 220, H = 44, PAD = 4;

export default function Sparkline({ values, label }) {
  const [hover, setHover] = useState(null);
  if (values.length < 2) return <div className="spark spark--empty" aria-hidden="true">collecting trend…</div>;

  const max = Math.max(...values), min = Math.min(...values);
  const span = max - min;
  const x = (i) => PAD + (i * (W - 2 * PAD)) / (values.length - 1);
  // A flat line (nothing changed) sits in the middle, not on the floor.
  const y = (v) => (span ? H - PAD - ((v - min) * (H - 2 * PAD)) / span : H / 2);
  const points = values.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  const last = values.length - 1;
  const shown = hover ?? last;
  const seconds = Math.round(((values.length - 1) * 2));

  function onMove(e) {
    const box = e.currentTarget.getBoundingClientRect();
    const i = Math.round(((e.clientX - box.left) / box.width) * (values.length - 1));
    setHover(Math.max(0, Math.min(last, i)));
  }

  return (
    <figure className="spark" onMouseMove={onMove} onMouseLeave={() => setHover(null)}>
      <div className="spark__plot">
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img"
           aria-label={`${label}: ${values[0]} ${seconds}s ago, ${values[last]} now`}>
        <line x1={PAD} x2={W - PAD} y1={H - PAD} y2={H - PAD} className="spark__base" />
        <polyline points={points} className="spark__line" vectorEffect="non-scaling-stroke" />
        {hover != null && <line x1={x(hover)} x2={x(hover)} y1={PAD} y2={H - PAD} className="spark__cross" vectorEffect="non-scaling-stroke" />}
      </svg>
      <span className="spark__dot" style={{ left: `${(x(shown) / W) * 100}%`, top: `${(y(values[shown]) / H) * 100}%` }} aria-hidden="true" />
      </div>
      <figcaption className="spark__cap">
        {hover != null ? `${values[hover].toLocaleString()} · ${(last - hover) * 2}s ago` : `last ${seconds >= 60 ? `${Math.round(seconds / 60)} min` : `${seconds}s`}`}
      </figcaption>
    </figure>
  );
}
