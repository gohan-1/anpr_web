import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { api } from "../api.js";

// One page to tune the whole line: how many bots each stage has, how fast it works, which
// stage holds the others up, and test runs that compare one setting with another.
const PERIODS = [[30, "Last 30 minutes"], [60, "Last hour"], [180, "Last 3 hours"], [720, "Last 12 hours"], [1440, "Last 24 hours"]];
// One colour per job, the same as on the OCR report. Red is only ever "failed".
const GOOD = "#2A78D6", FAILED = "#A8352B", QUIET = "#B9C3CA", GRID = "#E2E5E2";
const tick = { fontSize: 12, fill: "#5B6670" };

const VERDICTS = {
  bottleneck: ["Bottleneck", "warn", "Its line needs the longest time to empty. Tune this stage first."],
  behind: ["Behind", "warn", "Its line is long, but another stage is further behind."],
  failing: ["Failing a lot", "bad", "Many of its items fail. More bots would add failures, not results."],
  stopped: ["Not running", "bad", "Items wait, but no bot of this stage is running."],
  ok: ["Keeps up", "ok", "Its line is short: it has enough bots."],
  idle: ["Nothing to do", "quiet", "Nothing waits for it."],
  off: ["Switched off", "quiet", "This stage is skipped."],
};

const pct = (v) => (v == null ? "–" : `${Math.round(v * 100)}%`);
const num = (v) => (v ?? 0).toLocaleString();
const secs = (ms) => (ms == null ? "–" : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);
const clock = (t) => new Date(t).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const dayClock = (t) => new Date(t).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
function howLong(minutes) {
  if (minutes == null) return "–";
  if (minutes < 1) return "under a minute";
  if (minutes < 90) return `${Math.round(minutes)} min`;
  if (minutes < 48 * 60) return `${(minutes / 60).toFixed(1)} hours`;
  return `${(minutes / 1440).toFixed(1)} days`;
}
// "4 bots × 8 = up to 32 at once", plus the limits when there are any
function settingsText(s) {
  if (!s || s.bots_on == null) return "–";
  const bots = `${s.bots_on} bot${s.bots_on === 1 ? "" : "s"}`;
  const load = s.parallel ? `${bots} × ${s.parallel} = up to ${s.at_once} at once` : bots;
  const limited = (s.rate_limits ?? []).some((l) => l > 0);
  return limited ? `${load}; limits ${s.rate_limits.map((l) => (l > 0 ? `${l}/s` : "none")).join(", ")}` : load;
}

export default function Tuning() {
  const [params, setParams] = useSearchParams();
  const minutes = PERIODS.some(([m]) => String(m) === params.get("minutes")) ? Number(params.get("minutes")) : 60;
  const { data, isLoading, error } = useQuery({
    queryKey: ["tuning", minutes],
    queryFn: () => api(`/tuning/?minutes=${minutes}`),
    placeholderData: keepPreviousData,
    refetchInterval: 10000,
  });

  return (
    <div className="or tn">
      <h1>Tuning</h1>
      <p className="muted">How many bots each stage has, how fast it works, and which stage holds the line up. Use a test run to try a setting and compare it with the others.</p>

      <div className="filters" role="group" aria-label="Period">
        {PERIODS.map(([m, label]) => (
          <button key={m} type="button" className={`chip chip--btn ${m === minutes ? "chip--on" : ""}`}
                  aria-pressed={m === minutes} onClick={() => setParams({ minutes: String(m) }, { replace: true })}>{label}</button>
        ))}
      </div>

      {error && <p className="error">{error.message}</p>}
      {isLoading ? <p className="muted">Loading…</p> : data && (
        <>
          <section className="panel">
            <h2>What to do now</h2>
            <ul className="or-advice">
              {data.advice.map((a) => (
                <li key={a.title} className={`or-note or-note--${a.level}`}>
                  <span className="or-note__mark" aria-hidden="true">{a.level === "good" ? "✓" : "!"}</span>
                  <div><strong>{a.title}</strong><p>{a.text}{a.stage === "ocr" && <> <Link to="/ocr-report">Open the OCR report</Link></>}</p></div>
                </li>
              ))}
            </ul>
          </section>

          <Best best={data.best} />
          <Stages stages={data.stages} />
          <Work data={data} />
          <Runs data={data} minutes={minutes} />

          <section className="panel or-how">
            <h2>How to tune a stage</h2>
            <ol>
              <li><strong>Find the bottleneck</strong> in the table above: the stage with the longest "time to empty". Only that stage is worth tuning; the others already keep up.</li>
              <li><strong>Change one thing</strong> on the <Link to="/pipeline">Pipeline page</Link>: one bot more or fewer, or "items at the same time". For OCR, a limit per bot on the <Link to="/bots">Bots page</Link> is a finer brake.</li>
              <li><strong>Start a test run</strong> here, 10 minutes. It writes down the settings and measures what the stage really did.</li>
              <li><strong>Compare</strong> two numbers with the run before: finished per minute should go up, the failure rate should not.</li>
              <li><strong>Stop, and go one step back,</strong> when finished per minute no longer rises or failures climb. That is the limit of what the service behind the stage can take.</li>
            </ol>
          </section>
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ the best setting of each stage
const BEST_STATUS = {
  found: ["Limit found", "ok"], capped: ["At its limit", "ok"], searching: ["Still searching", "warn"],
  too_much: ["Too much load", "bad"], untested: ["Not tested", "quiet"],
};

function Best({ best }) {
  return (
    <section className="panel">
      <h2>Best setting for each stage</h2>
      <p className="muted">Worked out from the finished test runs below. The best setting is the smallest one that is within 10% of the highest speed. A setting where 20% or more failed is never the best.</p>
      <div className="tablewrap tablewrap--flat">
        <table className="table tn-best">
          <thead>
            <tr><th>Stage</th><th>Result</th><th>Best setting</th><th className="num">Finished a minute</th>
              <th>The most it can handle</th><th>Test next</th></tr>
          </thead>
          <tbody>
            {best.map((b) => {
              const [label, tone] = BEST_STATUS[b.status] ?? [b.status, "quiet"];
              return (
                <tr key={b.stage}>
                  <td><strong>{b.label}</strong><div className="muted small">{b.tested} setting{b.tested === 1 ? "" : "s"} tested</div></td>
                  <td><span className={`tn-verdict tn-verdict--${tone}`}>{label}</span></td>
                  <td>{b.best ? <><strong>{b.best.name}</strong>
                    <div className="muted small">{b.current_is_best ? "This is the setting now." : "Not the setting now."}</div></> : "–"}</td>
                  <td className="num">{b.best ? <>{b.best.per_minute}<div className="muted small">{pct(b.best.failure_rate)} failed</div>
                    {b.minutes_to_empty != null && <div className="muted small">line empty in {howLong(b.minutes_to_empty)}</div>}</> : "–"}</td>
                  <td className="tn-best__text">{b.text}
                    {b.limits.map((l) => <div key={l} className="muted small">{l}</div>)}</td>
                  <td>{b.next ? <strong>{b.next.name}</strong> : <span className="muted">Nothing. Keep the best setting.</span>}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ every stage now
function Stages({ stages }) {
  return (
    <section className="panel">
      <h2>Every stage now</h2>
      <div className="tablewrap tablewrap--flat">
        <table className="table">
          <thead>
            <tr><th>Stage</th><th>Verdict</th><th className="num">Bots running</th><th className="num">At the same time</th>
              <th className="num">Waiting</th><th className="num">In work</th><th className="num">Finished a minute</th>
              <th className="num">Failed</th><th className="num">Time to empty the line</th></tr>
          </thead>
          <tbody>
            {stages.map((s) => {
              const [label, tone, hint] = VERDICTS[s.verdict] ?? [s.verdict, "quiet", ""];
              const speed = s.per_minute_now || s.per_minute_period;
              return (
                <tr key={s.stage}>
                  <td><strong>{s.label}</strong><div className="muted small">works on {s.unit}{s.mode === "kafka" ? ", from Kafka" : ""}</div></td>
                  <td><span className={`tn-verdict tn-verdict--${tone}`} title={hint}>{label}</span></td>
                  <td className="num">{s.bots_running} of {s.bots_on}</td>
                  <td className="num" title={s.parallel ? `${s.bots_on} bots × ${s.parallel} items at the same time` : undefined}>
                    {s.at_once || "–"}{s.calls_per_second_cap != null && <div className="muted small">max {s.calls_per_second_cap} calls/s</div>}</td>
                  <td className="num">{num(s.waiting)}</td>
                  <td className="num">{num(s.working)}</td>
                  <td className="num">{speed || "–"}{!s.per_minute_now && s.per_minute_period > 0 && <div className="muted small">when it last worked</div>}</td>
                  <td className="num">{s.attempts ? pct(s.failure_rate) : "–"}
                    {s.attempts > 0 && s.failures_counted_in === "calls" && <div className="muted small">of API calls</div>}
                    {s.failed_for_good > 0 && <div className="muted small">{num(s.failed_for_good)} gave up</div>}</td>
                  <td className="num">{s.waiting ? howLong(s.minutes_to_empty) : "–"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <p className="muted small">"At the same time" is bots × items at the same time: the most this stage can work on in one moment. "Time to empty" is waiting ÷ finished a minute.
        A line that keeps growing sits in front of the bottleneck.</p>
    </section>
  );
}

// ------------------------------------------------------------------ finished work over time
function Work({ data }) {
  const size = data.series.bucket_minutes;
  return (
    <section className="panel">
      <h2>Finished work, per {size} min</h2>
      <p className="muted small">One small chart per stage, each with its own scale (stages count different things). Blue: finished. Red: failed.</p>
      <div className="tn-smalls">
        {data.stages.map((s) => {
          const points = data.series.stages[s.stage].map((p) => ({ ...p, time: clock(p.t) }));
          const any = points.some((p) => p.done || p.failed);
          return (
            <div key={s.stage} className="tn-small">
              <h3 className="or-h3">{s.label} <span className="muted small">{s.unit}</span></h3>
              {!any ? <p className="muted small tn-small__none">No work in this period.</p> : (
                <ResponsiveContainer width="100%" height={150}>
                  <BarChart data={points} margin={{ top: 6, right: 6, left: -18, bottom: 0 }} barCategoryGap={1}>
                    <CartesianGrid stroke={GRID} vertical={false} />
                    <XAxis dataKey="time" tick={tick} minTickGap={36} />
                    <YAxis allowDecimals={false} tick={tick} width={52} />
                    <Tooltip cursor={{ fill: "rgb(24 33 42 / .05)" }} />
                    <Bar isAnimationActive={false} dataKey="done" name="Finished" stackId="w" fill={GOOD} />
                    <Bar isAnimationActive={false} dataKey="failed" name="Failed" stackId="w" fill={FAILED} radius={[2, 2, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ test runs
function Runs({ data, minutes }) {
  const client = useQueryClient();
  const [stage, setStage] = useState("ocr");
  const [name, setName] = useState("");
  const [length, setLength] = useState("10");
  const now = data.stages.find((s) => s.stage === stage);
  const refresh = () => client.invalidateQueries({ queryKey: ["tuning", minutes] });
  const start = useMutation({
    mutationFn: () => api("/tuning/runs/", { method: "POST", body: { stage, name, ...(length && { minutes: Number(length) }) } }),
    onSuccess: () => { setName(""); refresh(); },
  });
  const stop = useMutation({ mutationFn: (id) => api(`/tuning/runs/${id}/stop/`, { method: "POST" }), onSuccess: refresh });
  const remove = useMutation({ mutationFn: (id) => api(`/tuning/runs/${id}/`, { method: "DELETE" }), onSuccess: refresh });

  const mine = data.runs.filter((r) => r.stage === stage);
  const running = mine.find((r) => r.running);
  const finished = mine.filter((r) => !r.running).slice().reverse();          // oldest first, the order they were tried in
  const chart = finished.map((r, i) => ({ ...r.result, id: r.id, best: r.best, enough: r.enough,
    label: `${i + 1}. ${r.name}`, failed_pct: Math.round(r.result.failure_rate * 100) }));
  const failure = start.error ?? stop.error ?? remove.error;

  return (
    <section className="panel">
      <h2>Test runs</h2>
      <p className="muted small">A test run measures one stage from now, with the settings it has now. Set the bots and settings first, then start a run. Do not change that stage's settings while it runs.</p>

      <form className="tn-form" onSubmit={(e) => { e.preventDefault(); start.mutate(); }}>
        <label>Stage
          <select value={stage} onChange={(e) => setStage(e.target.value)}>
            {data.stages.map((s) => <option key={s.stage} value={s.stage}>{s.label}</option>)}
          </select>
        </label>
        <label className="tn-form__name">Name <span className="muted small">(empty = named after the settings)</span>
          <input type="text" maxLength={80} value={name} placeholder={settingsText(now)} onChange={(e) => setName(e.target.value)} />
        </label>
        <label>Length
          <select value={length} onChange={(e) => setLength(e.target.value)}>
            {data.run_minutes.map((m) => <option key={m} value={m}>{m} minutes</option>)}
            <option value="">Until I stop it</option>
          </select>
        </label>
        <button className="btn btn--primary" type="submit" disabled={start.isPending}>
          {running ? "End that run and start a new one" : "Start test run"}</button>
      </form>
      <p className="muted small">Settings it will write down: {settingsText(now)}
        {now.bots_running < now.bots_on && <strong className="tn-warn"> Only {now.bots_running} of {now.bots_on} bots are running.</strong>}
        {!now.waiting && now.stage !== "reader" && <strong className="tn-warn"> Nothing waits for this stage, so a run would measure nothing.</strong>}</p>
      {failure && <p className="error">{failure.message}</p>}

      {running && (
        <div className="tn-running" role="status">
          <div>
            <strong>Running: {running.name}</strong>
            <div className="small">{settingsText(running.settings)}. Started {clock(running.started_at)}
              {running.ends_at ? `, ends ${clock(running.ends_at)}` : ", runs until you stop it"}.
              So far: {num(running.result.done)} {running.unit} finished, {running.result.per_minute} a minute, {pct(running.result.failure_rate)} failed.</div>
          </div>
          <button className="btn" type="button" disabled={stop.isPending} onClick={() => stop.mutate(running.id)}>Stop now</button>
        </div>
      )}

      {finished.length === 0 ? (
        <div className="empty empty--slim"><p>No finished test run of this stage yet.</p></div>
      ) : (
        <>
          {finished.length > 1 && (
            <div className="charts charts--inner">
              <div>
                <h3 className="or-h3">Finished a minute, by run</h3>
                <ResponsiveContainer width="100%" height={230}>
                  <BarChart data={chart} margin={{ top: 18, right: 12, left: -8, bottom: 0 }} barCategoryGap="18%">
                    <CartesianGrid stroke={GRID} vertical={false} />
                    <XAxis dataKey="label" tick={tick} tickFormatter={(v) => v.split(".")[0]} />
                    <YAxis tick={tick} />
                    <Tooltip cursor={{ fill: "rgb(24 33 42 / .05)" }} labelFormatter={(v) => v}
                             formatter={(v, _n, item) => [`${v} a minute (${item.payload.minutes} min measured)`, "Finished"]} />
                    <Bar isAnimationActive={false} dataKey="per_minute" radius={[4, 4, 0, 0]} label={{ position: "top", fontSize: 12, fill: "#18212A" }}>
                      {chart.map((r) => <Cell key={r.id} fill={r.best ? GOOD : QUIET} />)}
                    </Bar>
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <div>
                <h3 className="or-h3">Failure rate, by run</h3>
                <ResponsiveContainer width="100%" height={230}>
                  <BarChart data={chart} margin={{ top: 18, right: 12, left: -8, bottom: 0 }} barCategoryGap="18%">
                    <CartesianGrid stroke={GRID} vertical={false} />
                    <XAxis dataKey="label" tick={tick} tickFormatter={(v) => v.split(".")[0]} />
                    <YAxis domain={[0, 100]} unit="%" tick={tick} />
                    <Tooltip cursor={{ fill: "rgb(24 33 42 / .05)" }} labelFormatter={(v) => v}
                             formatter={(v, _n, item) => [`${v}% of ${num(item.payload.done + item.payload.failed)}`, "Failed"]} />
                    <Bar isAnimationActive={false} dataKey="failed_pct" fill={FAILED} radius={[4, 4, 0, 0]}
                         label={{ position: "top", fontSize: 12, fill: "#18212A", formatter: (v) => `${v}%` }} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
          )}
          <div className="tablewrap tablewrap--flat">
            <table className="table">
              <thead>
                <tr><th className="num">#</th><th>Run</th><th>Settings at the start</th><th className="num">Measured</th>
                  <th className="num">Finished</th><th className="num">Finished a minute</th><th className="num">Failed</th>
                  {stage === "ocr" && <><th className="num">Really at once</th><th className="num">Usual answer time</th></>}
                  <th><span className="sr-only">Remove</span></th></tr>
              </thead>
              <tbody>
                {finished.map((r, i) => (
                  <tr key={r.id} className={r.best ? "or-best" : ""}>
                    <td className="num">{i + 1}</td>
                    <td className="tn-run"><strong>{r.name}</strong>{r.best &&  <span className="tag tag--best">best</span>}
                      <div className="muted small">{dayClock(r.started_at)}{!r.enough && " · too short or too little work to compare"}</div></td>
                    <td className="small">{settingsText(r.settings)}</td>
                    <td className="num">{howLong(r.result.minutes)}</td>
                    <td className="num">{num(r.result.done)}</td>
                    <td className="num">{r.result.per_minute}</td>
                    <td className="num" title={r.result.top_error || undefined}>{pct(r.result.failure_rate)}</td>
                    {stage === "ocr" && <><td className="num">{r.result.at_once}</td><td className="num">{secs(r.result.p50_ms)}</td></>}
                    <td><button className="linkbtn" type="button" disabled={remove.isPending}
                                onClick={() => window.confirm(`Remove the test run "${r.name}" from this list?`) && remove.mutate(r.id)}>Remove</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {stage === "ocr" && <p className="muted small">"Really at once" is how many calls to the OCR API ran at the same moment on average during the run. It is often lower than the settings allow.</p>}
        </>
      )}
    </section>
  );
}
