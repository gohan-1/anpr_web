import { useSearchParams } from "react-router-dom";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import {
  Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import { api } from "../api.js";

// How the OCR API behaves, from every stored call: answer time, failures and their reasons,
// what load does to it, and what that means for the number of OCR bots.
const PERIODS = [[60, "Last hour"], [180, "Last 3 hours"], [720, "Last 12 hours"], [1440, "Last 24 hours"]];
// One colour per job, the same in every chart. Red is only ever "failed".
const GOOD = "#2A78D6", FAILED = "#A8352B", SLOW = "#D9621E", QUIET = "#B9C3CA";
const GRID = "#E2E5E2";
const tick = { fontSize: 12, fill: "#5B6670" };

const pct = (v) => (v == null ? "–" : `${Math.round(v * 100)}%`);
const secs = (ms) => (ms == null ? "–" : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);
const clock = (t) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const num = (v) => (v ?? 0).toLocaleString();
// legend labels in the text colour: the coloured square beside them says which series it is
const legendText = (value) => <span style={{ color: "#18212A" }}>{value}</span>;

export default function OcrReport() {
  const [params, setParams] = useSearchParams();
  const minutes = PERIODS.some(([m]) => String(m) === params.get("minutes")) ? Number(params.get("minutes")) : 180;
  const { data, isLoading, error } = useQuery({
    queryKey: ["ocr-report", minutes],
    queryFn: () => api(`/ocr/report/?minutes=${minutes}`),
    placeholderData: keepPreviousData,
    refetchInterval: 15000,
  });

  return (
    <div className="or">
      <h1>OCR report</h1>
      <p className="muted">How fast the OCR API answers, how often it fails, and what that means for the number of OCR bots. Worked out from every call the bots made.</p>

      <div className="filters" role="group" aria-label="Period">
        {PERIODS.map(([m, label]) => (
          <button key={m} type="button" className={`chip chip--btn ${m === minutes ? "chip--on" : ""}`}
                  aria-pressed={m === minutes} onClick={() => setParams({ minutes: String(m) }, { replace: true })}>{label}</button>
        ))}
      </div>

      {error && <p className="error">{error.message}</p>}
      {isLoading ? <p className="muted">Loading…</p> : data && (data.summary.calls === 0 ? (
        <div className="empty"><p>No call to the OCR API in this period. Pick a longer period, or start the OCR bots.</p></div>
      ) : <Report data={data} />)}
    </div>
  );
}

function Report({ data }) {
  const { summary: s, series, settings } = data;
  const points = series.points.map((p) => ({ ...p, time: clock(p.t), failed_pct: p.failure_rate == null ? null : Math.round(p.failure_rate * 100) }));
  const per = `per ${series.bucket_minutes} min`;
  const load = data.load.map((l) => ({ ...l, failed_pct: Math.round(l.failure_rate * 100) }));
  const best = load.filter((l) => l.enough).reduce((a, b) => (a && a.good_per_minute >= b.good_per_minute ? a : b), null);

  return (
    <>
      <div className="or-tiles">
        <Tile label="Calls to the API" value={num(s.calls)} note={`${num(s.ok)} answered, ${num(s.failed)} failed`} />
        <Tile label="Failure rate" value={pct(s.failure_rate)} tone={s.failure_rate >= 0.2 ? "bad" : s.failure_rate >= 0.05 ? "warn" : "ok"}
              note={s.no_answer ? `${num(s.no_answer)} got no answer at all` : "share of calls that failed"} />
        <Tile label="Usual answer time" value={secs(s.p50_ms)} note="half of the good answers are faster" />
        <Tile label="Slow answer time" value={secs(s.p95_ms)} note={`95% are faster; slowest ${secs(s.max_ms)}`} />
        <Tile label="A failed call takes" value={secs(s.failed_p50_ms)} note="time lost before the error comes" />
        <Tile label="Good answers a minute" value={s.ok_per_minute} note={`over ${num(s.active_minutes)} minutes with calls`} />
        <Tile label="Images waiting for OCR" value={num(s.images_waiting)} note={`${num(s.images_read)} read, ${num(s.images_failed)} failed for good`}
              tone={s.images_failed ? "warn" : undefined} />
      </div>

      <section className="panel">
        <h2>What this means for tuning</h2>
        <ul className="or-advice">
          {data.advice.map((a) => (
            <li key={a.title} className={`or-note or-note--${a.level}`}>
              <span className="or-note__mark" aria-hidden="true">{a.level === "good" ? "✓" : "!"}</span>
              <div><strong>{a.title}</strong><p>{a.text}</p></div>
            </li>
          ))}
        </ul>
        <p className="muted small">Now: {settings.bots_running} OCR bot{settings.bots_running === 1 ? "" : "s"} running × {settings.parallel} items at the same time
          = up to {settings.calls_at_once_possible} calls at once. A call is given up after {settings.timeout_seconds} s and tried {settings.retries + 1} times;
          an image is given up after {settings.max_attempts} failed rounds.</p>
      </section>

      <div className="charts">
        <ChartPanel title={`Calls ${per}`} note="Blue: the API answered. Red: the call failed.">
          <ResponsiveContainer width="100%" height={260}>
            <BarChart data={points} margin={{ top: 8, right: 12, left: -8, bottom: 0 }} barCategoryGap={2}>
              <CartesianGrid stroke={GRID} vertical={false} />
              <XAxis dataKey="time" tick={tick} minTickGap={28} />
              <YAxis allowDecimals={false} tick={tick} />
              <Tooltip cursor={{ fill: "rgb(24 33 42 / .05)" }} />
              <Legend formatter={legendText} wrapperStyle={{ fontSize: 13 }} />
              <Bar isAnimationActive={false} dataKey="ok" name="Answered" stackId="c" fill={GOOD} />
              <Bar isAnimationActive={false} dataKey="failed" name="Failed" stackId="c" fill={FAILED} radius={[3, 3, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </ChartPanel>

        <ChartPanel title={`Failure rate ${per}`} note="Share of the calls that failed. Gaps: no calls then.">
          <ResponsiveContainer width="100%" height={260}>
            <LineChart data={points} margin={{ top: 8, right: 12, left: -8, bottom: 0 }}>
              <CartesianGrid stroke={GRID} vertical={false} />
              <XAxis dataKey="time" tick={tick} minTickGap={28} />
              <YAxis domain={[0, 100]} unit="%" tick={tick} />
              <Tooltip formatter={(v) => [`${v}%`, "Failed"]} />
              <Line dataKey="failed_pct" name="Failed" stroke={FAILED} strokeWidth={2} dot={false} activeDot={{ r: 5 }} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </ChartPanel>

        <ChartPanel title={`Answer time ${per}`} note="Good answers only. Usual = half are faster. Slow = 95% are faster.">
          <ResponsiveContainer width="100%" height={260}>
            <LineChart data={points} margin={{ top: 8, right: 12, left: 4, bottom: 0 }}>
              <CartesianGrid stroke={GRID} vertical={false} />
              <XAxis dataKey="time" tick={tick} minTickGap={28} />
              <YAxis tick={tick} tickFormatter={(v) => `${v / 1000} s`} />
              <Tooltip formatter={(v, name) => [secs(v), name]} />
              <Legend formatter={legendText} wrapperStyle={{ fontSize: 13 }} />
              <Line dataKey="p50_ms" name="Usual (p50)" stroke={GOOD} strokeWidth={2} dot={false} activeDot={{ r: 5 }} isAnimationActive={false} />
              <Line dataKey="p95_ms" name="Slow (p95)" stroke={SLOW} strokeWidth={2} strokeDasharray="6 3" dot={false} activeDot={{ r: 5 }} isAnimationActive={false} />
            </LineChart>
          </ResponsiveContainer>
        </ChartPanel>

        <ChartPanel title="How long calls take" note="Number of calls by the time they took.">
          <ResponsiveContainer width="100%" height={260}>
            <BarChart data={data.latency} margin={{ top: 8, right: 12, left: -8, bottom: 0 }} barCategoryGap={3}>
              <CartesianGrid stroke={GRID} vertical={false} />
              <XAxis dataKey="label" tick={tick} interval={0} angle={-25} textAnchor="end" height={54} />
              <YAxis allowDecimals={false} tick={tick} />
              <Tooltip cursor={{ fill: "rgb(24 33 42 / .05)" }} />
              <Legend formatter={legendText} wrapperStyle={{ fontSize: 13 }} verticalAlign="top" />
              <Bar isAnimationActive={false} dataKey="ok" name="Answered" stackId="t" fill={GOOD} />
              <Bar isAnimationActive={false} dataKey="failed" name="Failed" stackId="t" fill={FAILED} radius={[3, 3, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </ChartPanel>
      </div>

      <section className="panel">
        <h2>What load does to the API</h2>
        <p className="muted small">Each minute is sorted by how many calls ran at the same time on average. This is the picture to tune with:
          the best load is where the left chart is highest, before the right chart climbs.</p>
        <div className="charts charts--inner">
          <div>
            <h3 className="or-h3">Good answers a minute, by calls at once</h3>
            <ResponsiveContainer width="100%" height={240}>
              <BarChart data={load} margin={{ top: 18, right: 12, left: -8, bottom: 0 }} barCategoryGap="18%">
                <CartesianGrid stroke={GRID} vertical={false} />
                <XAxis dataKey="label" tick={tick} />
                <YAxis tick={tick} />
                <Tooltip cursor={{ fill: "rgb(24 33 42 / .05)" }} formatter={(v, _n, item) => [`${v} a minute (${item.payload.minutes} min measured)`, "Good answers"]} />
                <Bar isAnimationActive={false} dataKey="good_per_minute" name="Good answers a minute" radius={[4, 4, 0, 0]} label={{ position: "top", fontSize: 12, fill: "#18212A" }}>
                  {load.map((l) => <Cell key={l.label} fill={l === best ? GOOD : QUIET} />)}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
          <div>
            <h3 className="or-h3">Failure rate, by calls at once</h3>
            <ResponsiveContainer width="100%" height={240}>
              <BarChart data={load} margin={{ top: 18, right: 12, left: -8, bottom: 0 }} barCategoryGap="18%">
                <CartesianGrid stroke={GRID} vertical={false} />
                <XAxis dataKey="label" tick={tick} />
                <YAxis domain={[0, 100]} unit="%" tick={tick} />
                <Tooltip cursor={{ fill: "rgb(24 33 42 / .05)" }} formatter={(v, _n, item) => [`${v}% of ${num(item.payload.calls)} calls`, "Failed"]} />
                <Bar isAnimationActive={false} dataKey="failed_pct" name="Failed" fill={FAILED} radius={[4, 4, 0, 0]}
                     label={{ position: "top", fontSize: 12, fill: "#18212A", formatter: (v) => `${v}%` }} />
              </BarChart>
            </ResponsiveContainer>
          </div>
        </div>
        <div className="tablewrap tablewrap--flat">
          <table className="table">
            <thead><tr><th>Calls at once</th><th className="num">Minutes measured</th><th className="num">Calls</th><th className="num">Failed</th>
              <th className="num">Usual answer time</th><th className="num">Good answers a minute</th></tr></thead>
            <tbody>
              {load.map((l) => (
                <tr key={l.label} className={l === best ? "or-best" : ""}>
                  <td>{l.label}{l === best && <span className="tag tag--best"> best</span>}{!l.enough && <span className="muted small"> (too few calls to judge)</span>}</td>
                  <td className="num">{l.minutes}</td><td className="num">{num(l.calls)}</td>
                  <td className="num">{pct(l.failure_rate)}</td><td className="num">{secs(l.p50_ms)}</td>
                  <td className="num">{l.good_per_minute}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <div className="charts">
        <section className="panel">
          <h2>Why calls failed</h2>
          {data.errors.length === 0 ? <p className="muted">No call failed in this period.</p> : (
            <table className="table">
              <thead><tr><th>Reason</th><th className="num">Calls</th><th>Share of failures</th></tr></thead>
              <tbody>
                {data.errors.map((e) => (
                  <tr key={e.reason}>
                    <td>{e.reason}</td><td className="num">{num(e.count)}</td>
                    <td><span className="or-share"><span className="lf-meter"><span style={{ width: pct(e.share) }} /></span>{pct(e.share)}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section className="panel">
          <h2>Each OCR bot</h2>
          <div className="tablewrap tablewrap--flat">
            <table className="table">
              <thead><tr><th>Bot</th><th className="num">Limit (calls/s)</th><th className="num">Calls</th><th className="num">Failed</th>
                <th className="num">Usual time</th><th className="num">Good a minute</th></tr></thead>
              <tbody>
                {data.bots.map((b) => (
                  <tr key={b.name}>
                    <td>{b.name} {!b.running && <span className="muted small">(not running)</span>}</td>
                    <td className="num">{b.rate_limit == null ? "–" : b.rate_limit === 0 ? "none" : b.rate_limit}</td>
                    <td className="num">{num(b.calls)}</td><td className="num">{pct(b.failure_rate)}</td>
                    <td className="num">{secs(b.p50_ms)}</td><td className="num">{b.good_per_minute}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>

      <section className="panel or-how">
        <h2>How to tune the OCR bots</h2>
        <ol>
          <li><strong>Calls at once = bots × items at the same time.</strong> This is the load you put on the API. Change the number of bots with + / − on the Pipeline page, and "Items at the same time" in the OCR settings there.</li>
          <li><strong>Change one thing, then wait 10 minutes</strong> and look at "What load does to the API" again. A new load level appears there once it has enough calls.</li>
          <li><strong>Add load</strong> while good answers a minute go up and the failure rate stays low. <strong>Stop, and go one step back,</strong> when the failure rate or the answer time starts to climb.</li>
          <li><strong>A limit per bot</strong> (calls per second, on the Bots page) is a finer brake than removing a bot.</li>
          <li><strong>Failures cost twice:</strong> the failed call takes time, and the image is tried again. So fewer calls at once can read more plates per hour.</li>
        </ol>
      </section>
    </>
  );
}

function Tile({ label, value, note, tone }) {
  return (
    <div className={`lf-tile ${tone ? `lf-tile--${tone}` : ""}`}>
      <span className="lf-tile__label">{label}</span>
      <strong className="lf-tile__value">{value}</strong>
      {note && <span className="lf-tile__note">{note}</span>}
    </div>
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
