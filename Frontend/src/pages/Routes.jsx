import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { api } from "../api.js";
import Plate from "../components/Plate.jsx";

// After OCR every folder is sent one of five ways. This page keeps them apart: one section
// per way, each with its own list. A folder stays in its section when it moves on
// (a folder sent to the LLM is still listed under "To the LLM" after its trip is made).
const pct = (v) => `${Math.round(v * 100)}%`;
const SECTIONS = [
  { key: "trip", label: "Straight to trip", rule: (l) => `Plate confidence ${pct(l.trip)} and above` },
  { key: "llm", label: "To the LLM", rule: (l) => `Plate confidence ${pct(l.llm)} to below ${pct(l.trip)}` },
  { key: "manual", label: "Manual review", rule: (l) => `Plate confidence ${pct(l.manual)} to below ${pct(l.llm)}, or the OCR API gave no answer` },
  { key: "discard", label: "Discarded", rule: (l) => `Plate confidence below ${pct(l.manual)}, or no plate found` },
  { key: "wrong_direction", label: "Wrong direction", rule: () => "The camera file says the car drove the wrong way for its gate" },
];

export default function RoutesPage() {
  // The section, search and page live in the URL, so a view can be bookmarked or shared.
  const [params, setParams] = useSearchParams();
  const route = SECTIONS.some((s) => s.key === params.get("route")) ? params.get("route") : "trip";
  const page = Number(params.get("page") ?? 1);
  const [search, setSearch] = useState(params.get("q") ?? "");

  function update(changes) {
    const next = new URLSearchParams(window.location.search);
    for (const [key, value] of Object.entries(changes)) value ? next.set(key, value) : next.delete(key);
    if (!("page" in changes)) next.delete("page");      // another section or search starts at page 1
    setParams(next, { replace: true });
  }

  // Wait 300 ms after typing stops before searching.
  useEffect(() => {
    if (search === (params.get("q") ?? "")) return;
    const timer = setTimeout(() => update({ q: search }), 300);
    return () => clearTimeout(timer);
  }, [search]); // eslint-disable-line react-hooks/exhaustive-deps

  const query = new URLSearchParams({ route, page: String(page), ...(params.get("q") && { q: params.get("q") }) });
  const { data, isLoading, error } = useQuery({
    queryKey: ["pipeline-routes", query.toString()],
    queryFn: () => api(`/pipeline/routes/?${query}`),
    placeholderData: keepPreviousData,
    refetchInterval: 5000,
  });

  const counts = data?.counts ?? {};
  const total = SECTIONS.reduce((sum, s) => sum + (counts[s.key] ?? 0), 0);
  const limits = data?.limits;       // the limits in use come from the server (settings.yaml / Pipeline page), never from here
  const current = SECTIONS.find((s) => s.key === route);

  return (
    <div className="rt">
      <h1>Where folders went</h1>
      <p className="muted">After OCR, a folder goes one of five ways. A car that drove the wrong way for its gate is stopped first. For all others the decision is based only on the plate confidence (plate_conf) of its best plate, not on the general confidence. Pick a section to see its folders.</p>

      {error && <p className="error">{error.message}</p>}

      <div className="rt-cards" role="tablist" aria-label="Where folders went">
        {SECTIONS.map((s) => {
          const n = counts[s.key] ?? 0;
          return (
            <button key={s.key} role="tab" aria-selected={route === s.key} type="button"
                    className={`rt-card rt--${s.key} ${route === s.key ? "is-on" : ""}`}
                    onClick={() => update({ route: s.key })}>
              <span className="rt-card__label"><i className="rt-dot" aria-hidden="true" />{s.label}</span>
              <span className="rt-card__count">{data ? n.toLocaleString() : "–"}</span>
              <span className="rt-card__share">{total ? `${pct(n / total)} of ${total.toLocaleString()} folders` : "No folder decided yet"}</span>
              <span className="rt-card__rule">{limits ? s.rule(limits) : "\u00a0"}</span>
            </button>
          );
        })}
      </div>

      {total > 0 && (
        <div className="rt-split" role="img"
             aria-label={SECTIONS.map((s) => `${s.label}: ${counts[s.key] ?? 0}`).join(", ")}>
          {SECTIONS.filter((s) => counts[s.key]).map((s) => (
            <span key={s.key} className={`rt--${s.key}`} style={{ flexGrow: counts[s.key] }} title={`${s.label}: ${counts[s.key]}`} />
          ))}
        </div>
      )}

      <section className={`panel rt-section rt--${route}`} role="tabpanel" aria-label={current.label}>
        <div className="rt-section__head">
          <div>
            <h2><i className="rt-dot" aria-hidden="true" />{current.label}</h2>
            <p className="muted small">{limits ? current.rule(limits) : "\u00a0"}</p>
          </div>
          <div className="rt-section__search">
            <label className="sr-only" htmlFor="rt-q">Search in this section</label>
            <input id="rt-q" type="search" placeholder="Search by plate or folder name" value={search}
                   onChange={(e) => setSearch(e.target.value)} />
          </div>
        </div>

        {isLoading ? <p className="muted">Loading…</p> : data && (data.results.length === 0 ? (
          <div className="empty empty--slim">
            <p>{params.get("q") ? "No folder in this section matches the search." : "No folder has gone this way yet."}</p>
          </div>
        ) : (
          <>
            <p className="muted small">{data.count.toLocaleString()} folder{data.count === 1 ? "" : "s"}, newest first</p>
            <div className="tablewrap tablewrap--flat">
              <table className="table table--rows">
                <thead>
                  <tr><th>Folder</th><th>Plate</th><th>Plate confidence</th><th className="num">Images</th>
                    <th>Why it went here</th><th>Where it is now</th><th>Read</th></tr>
                </thead>
                <tbody>
                  {data.results.map((f) => (
                    <tr key={f.id}>
                      <td>{f.result_id ? <Link to={`/folders/${f.result_id}`}>{f.name}</Link> : f.name}</td>
                      <td>{f.plate ? <Plate value={f.plate} size="sm" /> : <span className="muted">None</span>}
                        {f.city && <span className="muted small"> {f.city}</span>}</td>
                      <td>{f.confidence == null ? <span className="muted">–</span> : (
                        <span className="rt-sure">
                          <span className="lf-meter"><span style={{ width: pct(f.confidence) }} /></span>{pct(f.confidence)}
                        </span>
                      )}</td>
                      <td className="num">{f.images}</td>
                      <td className="small">{f.reason || "–"}</td>
                      <td><span className="chip">{f.stage_label}</span></td>
                      <td className="small">{f.read_at ? new Date(f.read_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "–"}</td>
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
