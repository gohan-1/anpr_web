import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api.js";
import { DirectionNumbers, TYPES, n } from "../components/TicketParts.jsx";

// The start page of the tickets: one card per type. Each card opens that type's own page.
const shortDay = (iso) => new Date(`${iso}T00:00:00`).toLocaleDateString([], { month: "short", day: "numeric" });

// The last 14 days of one type as small bars. One series, so no legend: the card names it.
function Days({ daily, label }) {
  const max = Math.max(...daily.map((d) => d.count), 1);
  const total = daily.reduce((sum, d) => sum + d.count, 0);
  const top = daily.reduce((best, d) => (d.count > best.count ? d : best), daily[0]);
  return (
    <figure className="tk-days">
      <div className="tk-days__bars" role="img"
           aria-label={`${label}, last ${daily.length} days: ${total} in all, most on ${shortDay(top.day)} (${top.count}).`}>
        {daily.map((d) => (
          <span key={d.day} className="tk-days__slot" title={`${shortDay(d.day)}: ${d.count.toLocaleString()}`}>
            <span className={d.count ? "" : "is-zero"} style={{ height: `${d.count ? Math.max(6, (d.count / max) * 100) : 0}%` }} />
          </span>
        ))}
      </div>
      <figcaption className="muted small">
        <span>{shortDay(daily[0].day)}</span><span>last {daily.length} days</span><span>today</span>
      </figcaption>
    </figure>
  );
}

export default function Tickets() {
  const { data, isLoading, error } = useQuery({ queryKey: ["tickets"], queryFn: () => api("/tickets/"), refetchInterval: 15000 });
  if (isLoading) return <p className="muted">Loading…</p>;
  if (error) return <p className="error">{error.message}</p>;
  const byType = Object.fromEntries(data.types.map((t) => [t.type, t]));

  return (
    <div className="tk">
      <h1>Tickets</h1>
      <p className="muted">Every folder is one ticket. Here they are grouped by what happened to them; each group has its own page.
        {" "}<b>{n(data.folders)}</b> tickets in all{data.in_progress ? <>, <b>{n(data.in_progress)}</b> still being worked on</> : ""}.</p>

      <div className="tk-cards">
        {TYPES.map((t) => {
          const d = byType[t.key];
          return (
            <Link key={t.key} to={`/tickets/${t.key}`} className={`tk-card rt--${t.key}`}>
              <span className="tk-card__label"><i className="rt-dot" aria-hidden="true" />{t.label}</span>
              <span className="tk-card__count">{n(d.total)}</span>
              <span className="tk-card__sub">{n(d.today)} today · {n(d.last_7_days)} in 7 days</span>
              <Days daily={d.daily} label={t.label} />
              <span className="tk-card__about">{t.about}</span>
              <span className="tk-card__subs">
                {d.subs.filter((s) => s.count).map((s) => <span key={s.key} className="chip">{s.label} <strong>{n(s.count)}</strong></span>)}
              </span>
              <span className="tk-card__open">Open {t.label.toLowerCase()} tickets →</span>
            </Link>
          );
        })}
      </div>
      <DirectionNumbers numbers={data.direction} />
      <p className="muted small">The groups tell what happened, so a ticket can be in two: one the LLM read is under LLM and also under Trip (the LLM was sure) or Manual review (it was not).</p>
    </div>
  );
}
