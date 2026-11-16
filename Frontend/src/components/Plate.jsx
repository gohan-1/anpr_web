// A number plate badge: the one bold visual element of the app.
export default function Plate({ value, size = "lg" }) {
  if (!value) return <span className={`plate plate--${size} plate--empty`}>No plate</span>;
  return <span className={`plate plate--${size}`}>{value}</span>;
}
