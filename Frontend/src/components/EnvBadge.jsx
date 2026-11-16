import { useQuery } from "@tanstack/react-query";
import { api } from "../api.js";

// Which server and database this app is talking to. Shown everywhere so nobody
// changes production by accident thinking it's their laptop.
export function useEnvironment() {
  return useQuery({ queryKey: ["env"], queryFn: () => api("/env/"), staleTime: 5 * 60_000 });
}

export default function EnvBadge() {
  const { data } = useEnvironment();
  if (!data) return null;
  return (
    <div className={`envbadge envbadge--${data.env}`} title={`Connected to ${data.database}`}>
      <span className="envbadge__name">{data.env}{data.read_only ? " · read-only" : ""}</span>
      <span className="envbadge__db">{data.database}</span>
    </div>
  );
}

export function ReadOnlyBanner() {
  const { data } = useEnvironment();
  if (!data?.read_only) return null;
  return (
    <p className="banner banner--warn" role="status">
      Read-only connection to <strong>{data.env}</strong>: you can look at everything, but changes are switched off.
    </p>
  );
}
