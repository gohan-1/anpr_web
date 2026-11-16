import { ROUTES } from "../constants.js";

export default function RouteBadge({ route }) {
  return <span className={`pill route-${route}`}>{ROUTES[route] ?? route}</span>;
}
