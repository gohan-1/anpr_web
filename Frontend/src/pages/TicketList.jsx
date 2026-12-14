import { useEffect, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api } from "../api.js";
import { DirectionNumbers, PlateCell, SiteCell, TYPES, n, typeOf, when } from "../components/TicketParts.jsx";

// One ticket type on its own page: its numbers, its sub-filters, and a table with the columns
// that matter for that type. A row opens the ticket.
const RESULT = { waiting: ["Waiting for the LLM", ""], to_trip: ["Trip", "chip--done"], to_manual: ["Manual review", "chip--manual"] };
const seconds = (from, to) => (from && to ? `${Math.max(0, Math.round((new Date(to) - new Date(from)) / 1000))} s` : "–");

// The columns of each type: [heading, cell(row), extra class]
const COLUMNS = {
  trip: [
    ["Plate of the trip", (r) => <PlateCell plate={r.plate} />],
    ["Plate from", (r) => <span className="chip">{r.source_label}</span>],
    ["Why", (r) => <span className="small">{r.reason || "–"}</span>],
    ["Sent", (r) => (r.sent_at ? <span className="small">{when(r.sent_at)}</span> : <span className="chip chip--manual">Not sent yet</span>)],
  ],
  llm: [
    ["OCR read", (r) => <PlateCell plate={r.ocr} />],
    ["LLM read", (r) => (r.answered_at ? <PlateCell plate={r.llm} /> : <span className="muted">No answer yet</span>)],
    ["LLM needed", (r) => <span className="small">{seconds(r.asked_at, r.answered_at)}</span>],
    ["Result", (r) => { const [label, tone] = RESULT[r.outcome] ?? [r.stage_label, ""]; return <span className={`chip ${tone}`}>{label}</span>; }],
  ],
  manual: [
    ["OCR read", (r) => <PlateCell plate={r.ocr} />],
    ["LLM read", (r) => <PlateCell plate={r.llm} empty="Not asked" />],
    ["Why it is here", (r) => <span className="small">{r.reason || "–"}</span>],
    ["Decision", (r) => (r.action
      ? <span className="tk-decision"><span className="chip chip--done">{r.action_label}</span>{r.plate.number && <PlateCell plate={r.plate} />}
          <span className="muted small">{r.entered_by} · {when(r.entered_at)}</span></span>
      : <span className="chip chip--manual">Waiting for a person</span>)],
  ],
  discard: [
    ["Best read", (r) => <PlateCell plate={r.ocr} empty="No plate found" />],
    ["Why", (r) => <span className="small">{r.reason || "–"}</span>],
  ],
  wrong_direction: [
    ["Direction", (r) => <span className="chip chip--failed">{r.direction}</span>],
    ["Gate", (r) => <span className="chip">{r.gate === "exit" ? "Exit" : "Entry"}</span>],
    ["Right at this gate", (r) => <span className="small">{r.expected || "–"}</span>],
    ["Plate read", (r) => <PlateCell plate={r.plate} empty="No plate found" />],
  ],
  failed: [
    ["Failed in", (r) => <span className="chip chip--failed">{r.failed_in || "unknown"}</span>],
    ["Error", (r) => <span className="small tk-error">{r.error || "–"}</span>],
    ["Tries", (r) => r.attempts, "num"],
    ["Last read", (r) => <PlateCell plate={r.ocr} />],
  ],
};
const WHEN = { trip: "Trip made", llm: "Read", manual: "Arrived", discard: "Read", wrong_direction: "Stopped", failed: "Registered" };

export default function TicketList() {
  const { type } = useParams();
  const info = typeOf(type);
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const [search, setSearch] = useState(params.get("q") ?? "");

  function update(changes) {
    const next = new URLSearchParams(window.location.search);
    for (const [key, value] of Object.entries(changes)) value ? next.set(key, value) : next.delete(key);
    if (!("page" in changes)) next.delete("page");
    setParams(next, { replace: true });
  }
  useEffect(() => setSearch(params.get("q") ?? ""), [type]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (search === (params.get("q") ?? "")) return;
    const timer = setTimeout(() => update({ q: search }), 300);
    return () => clearTimeout(timer);
  }, [search]); // eslint-disable-line react-hooks/exhaustive-deps

  const query = params.toString();
  const { data, isLoading, error } = useQuery({
    queryKey: ["tickets", type, query],
    queryFn: () => api(`/tickets/${type}/${query ? `?${query}` : ""}`),
    placeholderData: keepPreviousData,
    refetchInterval: 15000,
    enabled: !!info,
  });

  if (!info) return <div className="empty"><p>There is no ticket type "{type}".</p><Link className="btn" to="/tickets">All ticket types</Link></div>;
  const sub = params.get("sub") ?? "";
  const filtered = sub || params.get("q") || params.get("from") || params.get("to");
  const columns = COLUMNS[type];

  return (
    <div className={`tk rt--${type}`}>
      <p className="tk-crumb"><Link to="/tickets">Tickets</Link> / {info.label}</p>
      <h1><i className="rt-dot" aria-hidden="true" />{info.label} tickets</h1>
      <p className="muted">{info.about}</p>
      <nav className="tk-switch" aria-label="Ticket type">
        {TYPES.map((t) => <Link key={t.key} to={`/tickets/${t.key}`} className={t.key === type ? "is-on" : ""} aria-current={t.key === type ? "page" : undefined}>{t.label}</Link>)}
      </nav>

      {error && <p className="error">{error.message}</p>}
      {data && (
        <div className="statrow statrow--4">
          <div className="stat"><span className="stat__value">{n(data.numbers.total)}</span><span className="stat__label">In all</span></div>
          <div className="stat"><span className="stat__value">{n(data.numbers.today)}</span><span className="stat__label">Today</span></div>
          <div className="stat"><span className="stat__value">{n(data.numbers.last_7_days)}</span><span className="stat__label">Last 7 days</span></div>
          <div className="stat"><span className="stat__value">{n(data.count)}</span><span className="stat__label">In this list</span>
            <span className="stat__hint">{filtered ? "with the filters below" : "no filter"}</span></div>
        </div>
      )}

      {data?.direction && <DirectionNumbers numbers={data.direction} />}

      <section className="panel">
        <div className="tk-filters">
          <div className="tk-subs" role="group" aria-label="Show">
            <button type="button" className={`chip chip--btn ${sub ? "" : "chip--on"}`} aria-pressed={!sub} onClick={() => update({ sub: "" })}>
              All {data && <strong>{n(data.numbers.total)}</strong>}
            </button>
            {data?.numbers.subs.map((s) => (
              <button key={s.key} type="button" className={`chip chip--btn ${sub === s.key ? "chip--on" : ""}`} aria-pressed={sub === s.key}
                      onClick={() => update({ sub: sub === s.key ? "" : s.key })}>
                {s.label} <strong>{n(s.count)}</strong>
              </button>
            ))}
          </div>
          <div className="tk-inputs">
            <label>From<input type="date" value={params.get("from") ?? ""} onChange={(e) => update({ from: e.target.value })} /></label>
            <label>To<input type="date" value={params.get("to") ?? ""} onChange={(e) => update({ to: e.target.value })} /></label>
            <label>Search<input type="search" placeholder="Plate, folder, location, gate or camera" value={search} onChange={(e) => setSearch(e.target.value)} /></label>
            {filtered && <button type="button" className="btn btn--sm btn--quiet" onClick={() => { setSearch(""); setParams({}, { replace: true }); }}>Clear filters</button>}
          </div>
        </div>

        {isLoading ? <p className="muted">Loading…</p> : data && (data.results.length === 0 ? (
          <div className="empty empty--slim"><p>{filtered ? "No ticket matches these filters." : `No ${info.label.toLowerCase()} ticket yet.`}</p></div>
        ) : (
          <>
            <div className="tablewrap tablewrap--flat">
              <table className="table table--rows">
                <thead>
                  <tr><th>Ticket</th><th>Location, gate, camera</th>{columns.map(([head, , cls]) => <th key={head} className={cls}>{head}</th>)}<th className="num">Images</th><th>{WHEN[type]}</th></tr>
                </thead>
                <tbody>
                  {data.results.map((r) => (
                    <tr key={r.key} className="clickable" onClick={() => navigate(`/tickets/${type}/${r.id}`)}>
                      <td className="small"><Link to={`/tickets/${type}/${r.id}`} onClick={(e) => e.stopPropagation()}>{r.name}</Link></td>
                      <td><SiteCell site={r.site} /></td>
                      {columns.map(([head, cell, cls]) => <td key={head} className={cls}>{cell(r)}</td>)}
                      <td className="num">{r.images}</td>
                      <td className="small">{when(r.at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {data.pages > 1 && (
              <nav className="pager" aria-label="Pages">
                <button className="btn" disabled={data.page <= 1} onClick={() => update({ page: String(data.page - 1) })}>Previous</button>
                <span className="muted">Page {data.page} of {data.pages}</span>
                <button className="btn" disabled={data.page >= data.pages} onClick={() => update({ page: String(data.page + 1) })}>Next</button>
              </nav>
            )}
          </>
        ))}
      </section>
    </div>
  );
}
