import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api } from "../api.js";
import { ROUTES, SCENARIOS } from "../constants.js";
import Plate from "../components/Plate.jsx";
import RouteBadge from "../components/RouteBadge.jsx";

export default function Folders() {
  // Filters live in the URL (?route=review&q=MH12), so you can bookmark or share a filtered list.
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const route = params.get("route") ?? "";
  const scenario = params.get("scenario") ?? "";
  const page = Number(params.get("page") ?? 1);
  const [search, setSearch] = useState(params.get("q") ?? "");

  // Wait 300 ms after typing stops before searching, instead of on every key.
  useEffect(() => {
    if (search === (params.get("q") ?? "")) return; // nothing changed
    const timer = setTimeout(() => update({ q: search }), 300);
    return () => clearTimeout(timer);
  }, [search]); // eslint-disable-line react-hooks/exhaustive-deps

  function update(changes) {
    // Start from the URL as it is RIGHT NOW (window.location), not the `params` this
    // render saw. The delayed search runs 300 ms later, and by then the user may have
    // picked a route; reading the live URL keeps that choice instead of undoing it.
    const next = new URLSearchParams(window.location.search);
    for (const [key, value] of Object.entries(changes)) value ? next.set(key, value) : next.delete(key);
    if (!("page" in changes)) next.delete("page"); // a new filter starts at page 1
    setParams(next, { replace: true });
  }

  const query = new URLSearchParams({ ...(route && { route }), ...(scenario && { scenario }),
    ...(params.get("q") && { q: params.get("q") }), page: String(page) });
  const { data, isLoading, isFetching, error } = useQuery({
    queryKey: ["folders", query.toString()],
    queryFn: () => api(`/folders/?${query}`),
    placeholderData: keepPreviousData, // keep showing the old page while the next one loads
  });

  return (
    <>
      <h1>Folders</h1>
      <div className="filters">
        <label className="sr-only" htmlFor="q">Search</label>
        <input id="q" type="search" placeholder="Search by plate or folder name" value={search}
               onChange={(e) => setSearch(e.target.value)} />
        <label className="sr-only" htmlFor="route">Route</label>
        <select id="route" value={route} onChange={(e) => update({ route: e.target.value })}>
          <option value="">All routes</option>
          {Object.entries(ROUTES).map(([k, label]) => <option key={k} value={k}>{label}</option>)}
        </select>
        <label className="sr-only" htmlFor="scenario">Rule</label>
        <select id="scenario" value={scenario} onChange={(e) => update({ scenario: e.target.value })}>
          <option value="">All rules</option>
          {Object.entries(SCENARIOS).map(([k, label]) => <option key={k} value={k}>{k} {label}</option>)}
        </select>
      </div>

      {error && <p className="error">{error.message}</p>}
      {isLoading ? <p className="muted">Loading…</p> : data && (
        <>
          <p className="muted">{data.count} folder{data.count === 1 ? "" : "s"}{isFetching ? ", updating…" : ""}</p>
          {data.results.length === 0 ? (
            <div className="empty"><p>No folders match these filters. Clear the search or pick a different route.</p></div>
          ) : (
            <div className="tablewrap">
              <table className="table table--rows">
                <thead>
                  <tr><th>Folder</th><th>Route</th><th>Rule</th><th>Plate</th><th className="num">Score</th>
                    <th>Checked by</th><th>Processed</th></tr>
                </thead>
                <tbody>
                  {data.results.map((f) => (
                    <tr key={f.id} onClick={() => navigate(`/folders/${f.id}`)} className="clickable">
                      <td><a href={`/folders/${f.id}`} onClick={(e) => { e.preventDefault(); navigate(`/folders/${f.id}`); }}>{f.name}</a></td>
                      <td><RouteBadge route={f.route} /></td>
                      <td>{f.scenario ? <>{f.scenario} <span className="muted">{SCENARIOS[f.scenario]}</span></> : "–"}</td>
                      <td>{f.plate ? <Plate value={f.plate} size="sm" /> : <span className="muted">None</span>}</td>
                      <td className="num">{f.final_score?.toFixed(3) ?? "–"}</td>
                      <td>{f.reviewed_by || "–"}</td>
                      <td>{new Date(f.created_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {(data.next || data.previous) && (
            <nav className="pager" aria-label="Pages">
              <button className="btn" disabled={!data.previous} onClick={() => update({ page: page - 1 })}>Previous</button>
              <span className="muted">Page {page} of {Math.ceil(data.count / 50)}</span>
              <button className="btn" disabled={!data.next} onClick={() => update({ page: page + 1 })}>Next</button>
            </nav>
          )}
        </>
      )}
    </>
  );
}
