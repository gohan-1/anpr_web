import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api.js";

// The log files the web app and the bots write (one per process), newest line first.
// Filters live in the URL (?function=core.ocr_results._decide&level=WARNING&q=decide), so a view
// can be bookmarked. "Detailed tracing" switches in-depth logging of one function on and off.

const LEVELS = [
  { value: "", label: "All levels" },
  { value: "INFO", label: "Info and worse" },
  { value: "WARNING", label: "Warnings and errors" },
  { value: "ERROR", label: "Errors only" },
];

// One click for what you usually look for. `q` words must all be in the line.
const SHORTCUTS = [
  { label: "Decisions", q: "decide" },
  { label: "OCR results", q: "ocr image=" },
  { label: "API calls", q: "api call" },
  { label: "Batches", q: "batch bot=" },
  { label: "Settings", q: "settings" },
  { label: "New folders", q: "folder registered" },
];

// Values worth following across files: a click searches for exactly that value.
const FOLLOW = new Set(["folder", "folder_id", "image", "bot", "id", "stage"]);
const LIMITS = [100, 300, 1000, 2000];

export default function Logs() {
  const [params, setParams] = useSearchParams();
  const file = params.get("file") ?? "";
  const level = params.get("level") ?? "";
  const fn = params.get("function") ?? "";
  const q = params.get("q") ?? "";
  const traceOnly = params.get("trace") === "1";
  const limit = Number(params.get("limit") ?? 300);
  const live = params.get("live") !== "0";
  const [search, setSearch] = useState(q);

  // The box follows the URL (a shortcut or a clicked value changes it)...
  useEffect(() => setSearch(q), [q]);
  // ...and typing updates the URL 300 ms after the last key.
  useEffect(() => {
    if (search === q) return;
    const timer = setTimeout(() => update({ q: search }), 300);
    return () => clearTimeout(timer);
  }, [search]); // eslint-disable-line react-hooks/exhaustive-deps

  function update(changes) {
    const next = new URLSearchParams(window.location.search);
    for (const [key, value] of Object.entries(changes)) value ? next.set(key, value) : next.delete(key);
    setParams(next, { replace: true });
  }

  const files = useQuery({ queryKey: ["log-files"], queryFn: () => api("/logs/"), refetchInterval: 15000 });
  const query = new URLSearchParams({ ...(file && { file }), ...(level && { level }), ...(fn && { function: fn }),
    ...(traceOnly && { trace: "1" }), ...(q && { q }), limit: String(limit) });
  const lines = useQuery({
    queryKey: ["log-lines", query.toString()],
    queryFn: () => api(`/logs/lines/?${query}`),
    refetchInterval: live ? 3000 : false,
    placeholderData: keepPreviousData,
  });

  const info = files.data;
  const current = (info?.files ?? []).filter((f) => f.current);
  const older = (info?.files ?? []).filter((f) => !f.current);
  const data = lines.data;
  const showFile = !file; // all files mixed: say which process wrote each line
  // The chosen function stays in the list even when it has no line (yet)
  const functions = data?.functions ?? [];
  const functionOptions = fn && !functions.some((f) => f.name === fn) ? [{ name: fn, lines: 0 }, ...functions] : functions;
  const filtered = q || level || file || fn || traceOnly;

  return (
    <>
      <h1>Logs</h1>
      <p className="muted">
        What every bot and the web app did, with the values they worked with. Newest line first; click a line for its details.
        {info && <> Showing <strong>{info.level}</strong> and worse; files are in <code>{info.folder}</code>.</>}
      </p>

      {info && !info.saving && (
        <div className="empty empty--slim">
          Logs are not being saved to files here, so there may be nothing to show.
          Remove <code>ANPR_LOG_TO_FILES=false</code> from the env file, or check that the logs folder can be written.
        </div>
      )}

      <Tracing onShow={(name) => update({ function: name, q: "", level: "", trace: "" })} />

      <div className="filters">
        <label className="sr-only" htmlFor="log-file">Process</label>
        <select id="log-file" value={file} onChange={(e) => update({ file: e.target.value })}>
          <option value="">All processes</option>
          {current.map((f) => <option key={f.name} value={f.name}>{f.name.replace(/\.log$/, "")} ({size(f.size_bytes)})</option>)}
          {older.length > 0 && (
            <optgroup label="Older parts">
              {older.map((f) => <option key={f.name} value={f.name}>{f.name} ({size(f.size_bytes)})</option>)}
            </optgroup>
          )}
        </select>
        <label className="sr-only" htmlFor="log-function">Function</label>
        <select id="log-function" className="logs__function" value={fn} onChange={(e) => update({ function: e.target.value })}>
          <option value="">All functions</option>
          {functionOptions.map((f) => <option key={f.name} value={f.name}>{f.name} ({f.lines})</option>)}
        </select>
        <label className="sr-only" htmlFor="log-level">Level</label>
        <select id="log-level" value={level} onChange={(e) => update({ level: e.target.value })}>
          {LEVELS.map((l) => <option key={l.value} value={l.value}>{l.label}</option>)}
        </select>
        <label className="sr-only" htmlFor="log-q">Search</label>
        <input id="log-q" type="search" className="logs__search" value={search}
               placeholder="Search, e.g. decide folder=car_001" onChange={(e) => setSearch(e.target.value)} />
        <label className="sr-only" htmlFor="log-limit">Lines</label>
        <select id="log-limit" value={limit} onChange={(e) => update({ limit: e.target.value })}>
          {LIMITS.map((n) => <option key={n} value={n}>{n} lines</option>)}
        </select>
        <button className={`btn ${live ? "btn--primary" : ""}`} aria-pressed={live}
                onClick={() => update({ live: live ? "0" : "" })}>
          {live ? "Live: on" : "Live: off"}
        </button>
        {!live && <button className="btn" onClick={() => lines.refetch()} disabled={lines.isFetching}>Refresh</button>}
      </div>

      <div className="toolbar">
        <span className="muted small">Show:</span>
        {SHORTCUTS.map((s) => (
          <button key={s.label} className={`chip chip--btn ${q === s.q ? "chip--on" : ""}`}
                  onClick={() => update({ q: q === s.q ? "" : s.q })}>{s.label}</button>
        ))}
        <button className={`chip chip--btn ${traceOnly ? "chip--on" : ""}`} title="Only the in-depth lines of traced functions"
                onClick={() => update({ trace: traceOnly ? "" : "1" })}>Detailed lines only</button>
        {filtered && (
          <button className="btn btn--sm btn--quiet"
                  onClick={() => update({ q: "", level: "", file: "", function: "", trace: "" })}>Clear filters</button>
        )}
      </div>

      {lines.error && <div className="empty empty--slim">Could not read the logs: {lines.error.message}</div>}

      {data && (
        <p className="muted small logs__count" aria-live="polite">
          {data.entries.length < data.matched
            ? <>Newest {data.entries.length} of {data.matched} matching lines</>
            : <>{data.matched} matching {data.matched === 1 ? "line" : "lines"}</>}
          {" "}(of {data.scanned} read){data.older_lines_not_read && <>; only the newest part of a big file is read</>}
          {lines.isFetching && <> · updating…</>}
        </p>
      )}

      {data && data.entries.length === 0 && (
        <div className="empty">
          {data.scanned === 0
            ? <>No log lines yet. They appear as soon as a bot or the web app does something.</>
            : fn
              ? <>No line from <code>{fn}</code> with these filters. If you just switched its tracing on, lines appear the next time it runs.</>
              : <>No line matches these filters. Try fewer words, or another level.</>}
        </div>
      )}

      {data && data.entries.length > 0 && (
        <div className="logs" role="log">
          {data.entries.map((e, i) => (
            <LogLine key={`${e.file}-${e.time}-${i}`} entry={e} showFile={showFile}
                     onFollow={(word) => update({ q: word })} onFile={(name) => update({ file: name })}
                     onFunction={(name) => update({ function: name })} />
          ))}
        </div>
      )}
    </>
  );
}

// ---------------------------------------------------------------- detailed tracing of one function
function Tracing({ onShow }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [error, setError] = useState("");
  const list = useQuery({ queryKey: ["log-functions"], queryFn: () => api("/logs/functions/"), refetchInterval: 15000 });
  const flip = useMutation({
    mutationFn: (body) => api("/logs/functions/", { method: "POST", body }),
    onSuccess: (data) => { setError(""); client.setQueryData(["log-functions"], data); },
    onError: (e) => setError(e.message),
  });
  const functions = list.data?.functions ?? [];
  const on = functions.filter((f) => f.traced);
  const groups = {};
  for (const f of functions) (groups[f.module] ??= []).push(f);

  return (
    <section className="tracing">
      <div className="tracing__head">
        <button className="tracing__toggle" aria-expanded={open} onClick={() => setOpen(!open)}>
          <span aria-hidden="true">{open ? "▾" : "▸"}</span> Detailed tracing
        </button>
        <span className="muted small">
          {on.length === 0 ? "off for every function" : `on for ${on.length} function${on.length === 1 ? "" : "s"}`}
        </span>
        {on.map((f) => (
          <button key={f.name} className="chip chip--btn chip--trace" title="Show this function's lines"
                  onClick={() => onShow(f.name)}>{f.function}</button>
        ))}
        {on.some((f) => !f.always_on) && (
          <button className="btn btn--sm btn--quiet" disabled={flip.isPending}
                  onClick={() => flip.mutate({ name: "*", traced: false })}>Switch all off</button>
        )}
      </div>

      {open && (
        <div className="tracing__body">
          <p className="muted small">
            Switch a function on to log <strong>every call in depth</strong>: the values it received, what it returned and how
            long it took. Bots follow within {list.data?.applies_within_seconds ?? 5} seconds, no restart needed.
            It writes a lot, so switch it off when you have what you need. Passwords and tokens are never written.
          </p>
          {error && <p className="tracing__error" role="alert">Could not change it: {error}</p>}
          {list.error && <p className="tracing__error">Could not load the functions: {list.error.message}</p>}
          {Object.entries(groups).map(([module, items]) => (
            <div key={module} className="tracing__group">
              <h2 className="tracing__module">{module}</h2>
              <ul className="tracing__list">
                {items.map((f) => (
                  <li key={f.name} className="tracing__item">
                    <label className="switch" title={f.always_on ? "Switched on in the env file (ANPR_TRACE)" : ""}>
                      <input type="checkbox" checked={f.traced} disabled={f.always_on || flip.isPending}
                             onChange={(e) => flip.mutate({ name: f.name, traced: e.target.checked })} />
                      <span className="switch__track" aria-hidden="true" />
                      <span className="sr-only">Trace {f.name}</span>
                    </label>
                    <div className="tracing__text">
                      <button className="tracing__name" title="Show this function's lines" onClick={() => onShow(f.name)}>
                        {f.function}
                      </button>
                      {f.always_on && <span className="tag">always on (env file)</span>}
                      {f.doc && <div className="muted small">{f.doc}</div>}
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- one line
function LogLine({ entry, showFile, onFollow, onFile, onFunction }) {
  const [open, setOpen] = useState(false);
  const [first, ...rest] = entry.message.split("\n"); // a traceback comes on extra lines
  const when = new Date(entry.time);
  const lvl = entry.level.toLowerCase();
  return (
    <div className={`logline logline--${lvl} ${entry.trace ? "logline--trace" : ""} ${open ? "logline--open" : ""}`}>
      <div className="logline__row">
        <button className="logline__more" aria-expanded={open} aria-label={open ? "Hide details" : "Show details"}
                onClick={() => setOpen(!open)}>{open ? "▾" : "▸"}</button>
        <time className="logline__time" dateTime={entry.time} title={when.toLocaleString()}>{clock(when)}</time>
        <span className={`logline__level logline__level--${lvl}`}>{entry.level}</span>
        {showFile && (
          <button className="logline__file" title="Show only this process" onClick={() => onFile(entry.file)}>
            {entry.file.replace(/\.log$/, "")}
          </button>
        )}
        <span className="logline__msg">
          <button className="logline__fn" title={`Show only ${entry.where}`} onClick={() => onFunction(entry.where)}>
            {entry.function || entry.logger.split(".").pop()}
          </button>{" "}
          <Message text={first} onFollow={onFollow} />
          {rest.length > 0 && !open && <span className="muted"> (+{rest.length} more {rest.length === 1 ? "line" : "lines"})</span>}
        </span>
      </div>
      {open && <Details entry={entry} when={when} onFollow={onFollow} />}
    </div>
  );
}

// Everything known about one line: where it came from, each value on its own row, the full text.
function Details({ entry, when, onFollow }) {
  const [first, ...rest] = entry.message.split("\n");
  const values = pairs(first);
  return (
    <div className="logdetail">
      <dl className="logdetail__meta">
        <div><dt>Time</dt><dd>{when.toLocaleString()} <span className="muted">({entry.time})</span></dd></div>
        <div><dt>Process</dt><dd>{entry.file}</dd></div>
        <div><dt>Function</dt><dd>{entry.where}{entry.line ? <span className="muted"> · line {entry.line}</span> : null}</dd></div>
        <div><dt>Level</dt><dd>{entry.level}{entry.trace && <> · <span className="tag tag--best">detailed</span></>}</dd></div>
      </dl>
      {values.length > 0 && (
        <table className="logdetail__values">
          <tbody>
            {values.map(([k, v], i) => (
              <tr key={i}>
                <th scope="row">{k}</th>
                <td>
                  {v}
                  {FOLLOW.has(k) && v !== "-" && (
                    <button className="btn btn--sm btn--quiet" onClick={() => onFollow(`${k}=${v}`)}>follow</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <pre className="logdetail__text">{entry.message}</pre>
      {rest.length > 0 && <p className="muted small">{rest.length} extra {rest.length === 1 ? "line" : "lines"} (a traceback) shown above.</p>}
    </div>
  );
}

// "decide folder=car_1 confidence=0.93 -> needs_trip": the names are dimmed, the values stand out,
// and a value that identifies something (a folder, an image, a bot) can be clicked to follow it.
function Message({ text, onFollow }) {
  return tokens(text).map((word, i) => {
    const m = /^([A-Za-z_]+)=(.+)$/s.exec(word);
    const space = i ? " " : "";
    if (!m) return <span key={i}>{space}{word}</span>;
    const follow = FOLLOW.has(m[1]) && m[2] !== "-";
    return (
      <span key={i}>{space}<span className="kv__k">{m[1]}=</span>
        {follow
          ? <button className="kv__v kv__v--link" title={`Show every line with ${word}`} onClick={() => onFollow(word)}>{m[2]}</button>
          : <span className="kv__v">{m[2]}</span>}
      </span>
    );
  });
}

// Splits a line into words, keeping a value with brackets or quotes together:
//   images=[IntakeImage(id=1, stage='read'), ...] cfg={'a': 1}   ->   2 words, not 6
function tokens(text) {
  const out = [];
  let word = "", depth = 0, quote = "";
  for (const ch of text) {
    if (quote) { if (ch === quote) quote = ""; }
    else if (ch === "'" || ch === '"') quote = ch;
    else if ("([{".includes(ch)) depth += 1;
    else if (")]}".includes(ch)) depth = Math.max(0, depth - 1);
    if (ch === " " && depth === 0 && !quote) { if (word) out.push(word); word = ""; }
    else word += ch;
  }
  if (word) out.push(word);
  return out;
}

const pairs = (text) => tokens(text).map((w) => /^([A-Za-z_]+)=(.+)$/s.exec(w)).filter(Boolean).map((m) => [m[1], m[2]]);
const two = (n) => String(n).padStart(2, "0");
const clock = (d) => `${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}.${String(d.getMilliseconds()).padStart(3, "0")}`;
const size = (bytes) => (bytes < 1024 * 1024 ? `${Math.max(1, Math.round(bytes / 1024))} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`);
