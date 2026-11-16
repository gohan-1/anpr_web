import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  Bar, BarChart, CartesianGrid, Legend, ReferenceLine, ResponsiveContainer,
  Scatter, ScatterChart, Tooltip, XAxis, YAxis,
} from "recharts";
import { api } from "../api.js";
import { ROUTE_COLORS, ROUTES, SCENARIOS, scenarioOrder } from "../constants.js";

const ROUTE_KEYS = Object.keys(ROUTES);

export default function Dashboard() {
  const [job, setJob] = useState("");
  // The query key includes `job`, so changing the filter fetches (and caches) new data.
  const { data, isLoading, error } = useQuery({
    queryKey: ["stats", job],
    queryFn: () => api(`/stats/${job ? `?job=${job}` : ""}`),
  });

  if (isLoading) return <p className="muted">Loading…</p>;
  if (error) return <p className="error">{error.message}</p>;

  const waiting = data.routes.review;
  return (
    <>
      <PipelineStrip />
      <section className="hero">
        <div>
          {data.total === 0 ? (
            <>
              <h1 className="hero__title">No folders processed yet</h1>
              <p className="muted">A folder’s result appears here once the OCR has read all its images. Start everything
                with <code>make start</code>, then add bots on the <Link to="/bots">Bots</Link> page or press + on
                the <Link to="/pipeline">Pipeline</Link> page.</p>
            </>
          ) : waiting ? (
            <>
              <h1 className="hero__title">{waiting} folder{waiting === 1 ? "" : "s"} need a person to check the plate</h1>
              <p className="muted">These are the cases the pipeline wasn’t sure about: conflicts, poor images and low scores.</p>
            </>
          ) : (
            <>
              <h1 className="hero__title">Nothing waiting for review</h1>
              <p className="muted">{data.total} folders processed, {data.reviewed_today} reviewed today.</p>
            </>
          )}
        </div>
        <div className="hero__side">
          {waiting > 0 && <Link className="btn btn--primary" to="/review">Start reviewing</Link>}
          <label className="sr-only" htmlFor="job">Pipeline run</label>
          <select id="job" value={job} onChange={(e) => setJob(e.target.value)}>
            <option value="">All runs</option>
            {data.jobs.map((j) => <option key={j.id} value={j.id}>Run #{j.id}</option>)}
          </select>
        </div>
      </section>

      {data.total > 0 && (
        <>
          <RouteSplit routes={data.routes} total={data.total} />
          <div className="charts">
            <ChartPanel title="Why they went there">
              <RulesChart scenarios={data.scenarios} />
            </ChartPanel>
            <ChartPanel title="Image confidence vs quality"
                        note="Each dot is one image. Dashed lines are your thresholds from settings.yaml.">
              <ScatterPlot points={data.scatter} t={data.thresholds} />
            </ChartPanel>
            <ChartPanel title="Folder scores"
                        note="If many correct plates sit just below the auto-accept line, consider lowering it.">
              <ScoreHistogram bins={data.score_bins} accept={data.thresholds.accept_score} />
            </ChartPanel>
            <ChartPanel title="Folders processed per day">
              <StackedRoutes data={data.daily} xKey="day" />
            </ChartPanel>
          </div>
          <JobsTable jobs={data.jobs} />
        </>
      )}
    </>
  );
}

function RouteSplit({ routes, total }) {
  return (
    <section className="panel" aria-labelledby="split-h">
      <h2 id="split-h">Where folders went</h2>
      <div className="routebar" role="img"
           aria-label={ROUTE_KEYS.map((k) => `${ROUTES[k]} ${routes[k]}`).join(", ")}>
        {ROUTE_KEYS.filter((k) => routes[k]).map((k) => (
          <span key={k} style={{ flexGrow: routes[k], background: ROUTE_COLORS[k] }}
                title={`${ROUTES[k]}: ${routes[k]}`} />
        ))}
      </div>
      <ul className="legend">
        {ROUTE_KEYS.map((k) => (
          <li key={k}>
            <Link to={`/folders?route=${k}`}>
              <span className="swatch" style={{ background: ROUTE_COLORS[k] }} />
              <strong>{routes[k]}</strong> {ROUTES[k].toLowerCase()}
              <span className="muted"> ({Math.round((routes[k] / total) * 100)}%)</span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

function ChartPanel({ title, note, children }) {
  return (
    <section className="panel chart">
      <h2>{title}</h2>
      <div className="chart__box">{children}</div>
      {note && <p className="muted small">{note}</p>}
    </section>
  );
}

function StackedRoutes({ data, xKey, layout = "horizontal", height = 280, refLine }) {
  const vertical = layout === "vertical";
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={data} layout={layout} margin={{ top: 22, right: 16, left: vertical ? 8 : -12, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="#E2E5E2" vertical={vertical} horizontal={!vertical} />
        {vertical ? (
          <>
            <XAxis type="number" allowDecimals={false} tick={{ fontSize: 12 }} />
            <YAxis type="category" dataKey={xKey} width={170} tick={{ fontSize: 12 }} />
          </>
        ) : (
          <>
            <XAxis dataKey={xKey} tick={{ fontSize: 12 }} />
            <YAxis allowDecimals={false} tick={{ fontSize: 12 }} />
          </>
        )}
        <Tooltip />
        <Legend wrapperStyle={{ fontSize: 13 }} />
        {ROUTE_KEYS.map((k) => (
          <Bar key={k} dataKey={k} name={ROUTES[k]} stackId="r" fill={ROUTE_COLORS[k]} />
        ))}
        {refLine}
      </BarChart>
    </ResponsiveContainer>
  );
}

function RulesChart({ scenarios }) {
  // Turn [{code, route, count}] into one row per rule with a column per route.
  const rows = {};
  for (const s of scenarios) {
    const label = `${s.code} ${SCENARIOS[s.code] ?? ""}`;
    rows[s.code] ??= { rule: label, ...Object.fromEntries(ROUTE_KEYS.map((k) => [k, 0])) };
    rows[s.code][s.route] += s.count;
  }
  const data = Object.keys(rows).sort((a, b) => scenarioOrder(a) - scenarioOrder(b)).map((c) => rows[c]);
  return <StackedRoutes data={data} xKey="rule" layout="vertical" height={Math.max(220, data.length * 38)} />;
}

function ScatterPlot({ points, t }) {
  return (
    <ResponsiveContainer width="100%" height={280}>
      <ScatterChart margin={{ top: 22, right: 16, left: -12, bottom: 0 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="#E2E5E2" />
        <XAxis type="number" dataKey="confidence" name="API confidence" domain={[0, 1]} tick={{ fontSize: 12 }} />
        <YAxis type="number" dataKey="quality" name="Image quality" domain={[0, 1]} tick={{ fontSize: 12 }} />
        <Tooltip formatter={(v) => v.toFixed(2)} />
        <Legend wrapperStyle={{ fontSize: 13 }} />
        <ReferenceLine x={t.high_confidence} stroke="#888" strokeDasharray="5 4" label={{ value: "high confidence", fontSize: 11, position: "insideTopRight" }} />
        <ReferenceLine y={t.min_quality} stroke="#888" strokeDasharray="5 4" label={{ value: "min quality", fontSize: 11, position: "insideBottomLeft" }} />
        {ROUTE_KEYS.map((k) => (
          <Scatter key={k} name={ROUTES[k]} data={points.filter((p) => p.route === k)}
                   fill={ROUTE_COLORS[k]} fillOpacity={0.6} isAnimationActive={false} />
        ))}
      </ScatterChart>
    </ResponsiveContainer>
  );
}

function ScoreHistogram({ bins, accept }) {
  const acceptBin = (Math.floor(accept * 20) / 20).toFixed(2);
  return (
    <StackedRoutes data={bins} xKey="bin"
      refLine={<ReferenceLine x={acceptBin} stroke="#888" strokeDasharray="5 4"
                              label={{ value: "auto-accept", fontSize: 11, position: "top" }} />} />
  );
}

function JobsTable({ jobs }) {
  return (
    <section className="panel">
      <h2>Recent pipeline runs</h2>
      <div className="tablewrap tablewrap--flat">
        <table className="table">
          <thead>
            <tr><th>Run</th><th>Input folder</th><th>Status</th><th className="num">Folders</th>
              <th className="num">Accepted</th><th className="num">In review</th><th>Started</th></tr>
          </thead>
          <tbody>
            {jobs.map((j) => (
              <tr key={j.id}>
                <td>#{j.id}</td>
                <td className="truncate" title={j.input_path}>{j.input_path}</td>
                <td><span className={`status status--${j.status}`}>{j.status}</span></td>
                <td className="num">{j.folder_count}</td>
                <td className="num">{j.accepted}</td>
                <td className="num">{j.in_review}</td>
                <td>{new Date(j.started_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

// A compact view of the assembly line; the whole strip links to the Pipeline page.
function PipelineStrip() {
  const { data } = useQuery({ queryKey: ["pipeline"], queryFn: () => api("/pipeline/"), refetchInterval: 5000 });
  if (!data) return null;
  const found = Object.values(data.folders).reduce((a, b) => a + b, 0);
  const botsOn = data.stages.reduce((a, s) => a + s.bots_wanted, 0);
  if (!found && !botsOn) return null;
  return (
    <section>
    <div className="linestrip__title"><h2>Assembly line</h2><Link to="/pipeline" className="small">Open Pipeline →</Link></div>
    <Link to="/pipeline" className="linestrip" aria-label="Open the Pipeline page">
      {data.stages.map((s) => (
        <div key={s.stage} className="linestrip__stage">
          <span>{s.label}</span>
          <strong>{(s.stage === "reader" ? found : s.waiting).toLocaleString()}</strong>
          <small>{s.stage === "reader" ? "found" : "waiting"} · {s.bots_running} bot{s.bots_running === 1 ? "" : "s"}</small>
        </div>
      ))}
      <div className="linestrip__stage">
        <span>Done</span>
        <strong>{(data.folders.done ?? 0).toLocaleString()}</strong>
        <small>folders</small>
      </div>
    </Link>
    </section>
  );
}
