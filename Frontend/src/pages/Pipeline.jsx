// The assembly line: one card per stage, left to right, and everything needed to run it:
// add/remove bots per stage, start/stop single bots, change stage settings, retry failures.
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api.js";
import Icon from "../components/Icon.jsx";
import Sparkline from "../components/Sparkline.jsx";
import { BotActions, BotEvents, DockerNote, StatusDot, ago } from "../components/BotParts.jsx";

const LIVE = 2000;            // refresh every 2 seconds
const HISTORY = 60;           // samples kept per stage for the trend line (2 minutes)

const FOLDER_STAGES = [
  ["reading", "Being read"], ["needs_llm", "Waiting for LLM"], ["llm_running", "LLM working"],
  ["needs_trip", "Waiting for trip"], ["trip_running", "Trip being made"], ["manual", "Manual review"],
  ["discard", "Discarded"], ["wrong_direction", "Wrong direction"], ["done", "Done"], ["failed", "Failed"],
];

const SETTING_LABELS = {
  batch_size: ["Batch size", "Items one bot takes at a time"],
  parallel: ["Items at the same time", "How many items of a batch are worked on in parallel"],
  max_attempts: ["Tries before giving up", "After this many failures an item is marked failed"],
  stuck_after_minutes: ["Return stuck items after (min)", "Items held this long by a silent bot go back to the line"],
  pause_if_next_line_over: ["Pause when next line is over", "Backpressure: wait while the next stage has this many waiting"],
  scan_every_seconds: ["Scan every (seconds)", "How often each reader bot looks for new folders"],
  trip_if_confidence_at_least: ["Straight to trip at plate confidence", "Based on plate_conf: best plate at least this sure goes to trip"],
  llm_if_confidence_at_least: ["To the LLM at plate confidence", "Best plate at least this sure (but below the trip limit) goes to the LLM"],
  manual_if_confidence_at_least: ["To manual review at plate confidence", "Best plate at least this sure (but below the LLM limit) goes to manual review; lower, or no plate, is discarded"],
};

export default function Pipeline() {
  const queryClient = useQueryClient();
  const overview = useQuery({ queryKey: ["pipeline"], queryFn: () => api("/pipeline/"), refetchInterval: LIVE });
  const history = useHistory(overview.data, overview.dataUpdatedAt);
  const [selected, setSelected] = useState("reader");

  if (overview.isLoading) return <p className="muted">Loading…</p>;
  if (overview.error) return <p className="error">{overview.error.message}</p>;
  const data = overview.data;
  const stages = data.stages;
  const current = stages.find((s) => s.stage === selected) ?? stages[0];
  const refresh = (fresh) => fresh?.stages ? queryClient.setQueryData(["pipeline"], fresh)
                                            : queryClient.invalidateQueries({ queryKey: ["pipeline"] });
  const allBots = stages.flatMap((s) => s.bots);
  const supervisorDown = allBots.some(
    (b) => b.desired_running && b.state !== "running" && (b.heartbeat_age == null || b.heartbeat_age > 15));
  const folderTotal = Object.values(data.folders).reduce((a, b) => a + b, 0);
  const docker = data.bots_managed_by === "docker";

  return (
    <>
      <header className="pagehead pagehead--row">
        <div>
          <h1>Pipeline</h1>
          <p className="muted">Images and folders move left to right. Each stage has its own line and its own bots.
            Add bots where a line keeps growing.</p>
        </div>
        <LiveStamp at={overview.dataUpdatedAt} failing={overview.isError} />
      </header>

      {supervisorDown && (
        <p className="banner banner--bad" role="alert">
          {docker ? <>Some bots haven’t reported for a while. Are their containers running? <code>docker compose ps</code></>
                  : <>Some bots are switched on but haven’t started. Is the supervisor running? <code>make start-supervisor</code></>}
        </p>
      )}
      {docker && <DockerNote />}

      <section className="foldersum" aria-label="Folders by stage">
        <span className="foldersum__total"><strong>{folderTotal.toLocaleString()}</strong> folders</span>
        {FOLDER_STAGES.map(([key, label]) => (
          <span key={key} className={`chip chip--${key} ${data.folders[key] ? "" : "chip--zero"}`}>
            {label} <strong>{(data.folders[key] ?? 0).toLocaleString()}</strong>
          </span>
        ))}
      </section>

      <ol className="flow" aria-label="Stages">
        {stages.map((s, i) => (
          <li key={s.stage} className="flow__item">
            {i > 0 && <Icon name="arrow" className="flow__arrow" />}
            <StageCard stage={s} trend={history[s.stage] ?? []} selected={s.stage === current.stage}
                       folderTotal={folderTotal} max={data.max_bots_per_stage} docker={docker}
                       onSelect={() => setSelected(s.stage)} onChange={refresh} />
          </li>
        ))}
      </ol>

      <StageDetail key={current.stage} stage={current} overview={data} onChange={refresh} docker={docker} />

    </>
  );
}

// Keeps the last HISTORY "waiting" counts of every stage, sampled at each refresh.
function useHistory(data, stamp) {
  const ref = useRef({});
  const [snapshot, setSnapshot] = useState({});
  useEffect(() => {
    if (!data) return;
    const h = ref.current;
    for (const s of data.stages) {
      const value = s.stage === "reader" ? Object.values(data.folders).reduce((a, b) => a + b, 0) : s.waiting;
      h[s.stage] = [...(h[s.stage] ?? []), value].slice(-HISTORY);
    }
    setSnapshot({ ...h });
  }, [data, stamp]);
  return snapshot;
}

// A line is "growing" when it got clearly longer over the last ~30 seconds.
function trendOf(values) {
  if (values.length < 8) return 0;
  const recent = values.slice(-15);
  const first = recent[0], last = recent[recent.length - 1];
  const rising = recent.every((v, i) => i === 0 || v >= recent[i - 1] - 1);
  return rising && last - first > Math.max(5, first * 0.05) ? 1 : last < first ? -1 : 0;
}

function LiveStamp({ at, failing }) {
  const [, tick] = useState(0);
  useEffect(() => { const t = setInterval(() => tick((n) => n + 1), 1000); return () => clearInterval(t); }, []);
  const age = Math.max(0, Math.round((Date.now() - at) / 1000));
  return (
    <span className={`live ${failing ? "live--bad" : ""}`}>
      <span className="live__dot" aria-hidden="true" /> {failing ? "Connection lost" : `Live · updated ${age}s ago`}
    </span>
  );
}

// ---------------------------------------------------------------- one stage
function StageCard({ stage: s, trend, selected, folderTotal, max, docker, onSelect, onChange }) {
  const [error, setError] = useState("");
  const scale = useMutation({
    mutationFn: (count) => api(`/pipeline/${s.stage}/scale/`, { method: "POST", body: { count } }),
    onSuccess: (fresh) => { setError(""); onChange(fresh); },
    onError: (e) => setError(e.message),
  });
  const reader = s.stage === "reader";
  const off = s.can_switch_off && !s.enabled;
  const growing = !reader && !off && trendOf(trend) === 1;
  const noBots = !reader && !off && s.waiting > 0 && s.bots_wanted === 0;
  const unit = s.level === "image" ? "images" : "folders";

  return (
    <article className={`stage ${selected ? "stage--selected" : ""} ${growing || noBots ? "stage--alert" : ""} ${off ? "stage--off" : ""}`}>
      <button className="stage__hit" onClick={onSelect} aria-pressed={selected}>
        <span className="stage__label">{s.label}{off && <span className="badge badge--off">Switched off</span>}</span>
        <span className="stage__big">{(reader ? folderTotal : s.waiting).toLocaleString()}</span>
        <span className="stage__sub">{reader ? "folders found" : `${unit} waiting`}</span>
      </button>
      <Sparkline values={trend} label={reader ? "folders found" : `${unit} waiting`} />
      <dl className="stage__facts">
        {!reader && <div><dt>Working</dt><dd>{s.working.toLocaleString()}</dd></div>}
        <div><dt>{reader ? "Found/min" : "Done/min"}</dt><dd>{s.per_minute}</dd></div>
        {!reader && <div><dt>Failed</dt><dd className={s.failed ? "text-bad" : ""}>{s.failed}</dd></div>}
      </dl>
      <div className="stage__bots">
        <span className="stage__botcount">
          {s.bots_wanted === 0 ? "No bots" : <><strong>{s.bots_running}</strong>/{s.bots_wanted} running</>}
        </span>
        {docker ? <code className="stage__scale" title="Add or remove bots of this stage with Docker">bot-{s.stage}</code> :
        <span className="stepper" role="group" aria-label={`Bots for ${s.label}`}>
          <button className="stepper__btn" aria-label={`Remove a bot from ${s.label}`} title="Remove the newest bot (it finishes its batch first)"
                  disabled={scale.isPending || s.bots_wanted === 0} onClick={() => scale.mutate(s.bots_wanted - 1)}>
            <Icon name="minus" size={16} />
          </button>
          <span className="stepper__value" aria-live="polite">{s.bots_wanted}</span>
          <button className="stepper__btn" aria-label={`Add a bot to ${s.label}`} title="Add a bot to this stage"
                  disabled={scale.isPending || s.bots_wanted >= max} onClick={() => scale.mutate(s.bots_wanted + 1)}>
            <Icon name="plus" size={16} />
          </button>
        </span>}
      </div>
      {(growing || noBots) && (
        <p className="stage__warn"><Icon name="warn" size={16} />
          {noBots ? (docker ? `Items waiting, no bots: scale bot-${s.stage}` : "Items waiting, no bots: press +")
                  : "Line growing: add bots"}</p>
      )}
      {error && <p className="error small">{error}</p>}
    </article>
  );
}

// ---------------------------------------------------------------- the selected stage
function StageDetail({ stage, overview, onChange, docker }) {
  const reader = stage.stage === "reader";
  const [tab, setTab] = useState("bots");
  const tabs = [["bots", `Bots (${stage.bots.length})`], ["settings", "Settings"]];
  if (!reader) tabs.push(["failed", `Failed (${stage.failed})`]);

  return (
    <section className="panel detail" aria-labelledby="detail-title">
      <div className="detail__head">
        <h2 id="detail-title">{stage.label}</h2>
        <div className="tabs" role="tablist">
          {tabs.map(([key, label]) => (
            <button key={key} role="tab" aria-selected={tab === key} className={`tab ${tab === key ? "tab--on" : ""}`}
                    onClick={() => setTab(key)}>{label}</button>
          ))}
        </div>
      </div>
      {reader && tab === "bots" && <Sources overview={overview} />}
      {tab === "bots" && <StageBots stage={stage} onChange={onChange} docker={docker} />}
      {tab === "settings" && <StageSettings stage={stage} onChange={onChange} />}
      {tab === "failed" && <FailedItems stage={stage} onChange={onChange} />}
    </section>
  );
}

function Sources({ overview }) {
  if (overview.reader_mode === "kafka") {
    return (
      <p className="muted small sources">
        Kafka mode: reader bots take one message per vehicle folder from the topic <code>{overview.kafka_topic}</code>.
        Kafka shares the topic's partitions between them, so each folder goes to one reader; a message that can never
        work goes to the failed topic. Switch with <code>ANPR_READER_MODE</code> or <code>reader.mode</code> in{" "}
        <code>config/settings.yaml</code>.
      </p>
    );
  }
  const sources = overview.sources;
  return (
    <p className="muted small sources">
      Reads {sources.map((s, i) => (
        <span key={s.name}>{i > 0 && ", "}<code>{s.path}</code> ({s.accuracy} accuracy, priority {s.priority})</span>
      ))}. Reader bots split the folders between them (shard 1/3, 2/3, 3/3), renumbered when you add or remove one.
      Sources are set in <code>config/settings.yaml</code>.
    </p>
  );
}

function StageBots({ stage, onChange, docker }) {
  const [open, setOpen] = useState(null);
  if (!stage.bots.length) {
    return (
      <div className="empty empty--slim">
        <p>No {stage.label.toLowerCase()} bots yet. Press <strong>+</strong> on the card above to add one (it starts within
          a few seconds), or create one with its own name and API account on the <Link to="/bots">Bots</Link> page.</p>
      </div>
    );
  }
  return (
    <div className="tablewrap tablewrap--flat">
      <table className="table bots">
        <thead>
          <tr><th>Bot</th><th>Status</th><th>Working on</th><th className="num">Done</th>
            <th className="num">Failed</th><th>Last seen</th><th /></tr>
        </thead>
        <tbody>
          {stage.bots.map((bot) => (
            <BotRow key={bot.id} bot={bot} open={open === bot.id} onChange={onChange} docker={docker}
                    onToggle={() => setOpen(open === bot.id ? null : bot.id)} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function BotRow({ bot, open, onToggle, onChange, docker }) {
  return (
    <>
      <tr className={open ? "is-open" : ""}>
        <td>
          <button className="linklike" onClick={onToggle} aria-expanded={open}>{bot.name}</button>
          {bot.shard && <div className="muted small">shard {bot.shard}</div>}
        </td>
        <td><StatusDot bot={bot} docker={docker} /></td>
        <td className="working">{bot.current_task || <span className="muted">Idle</span>}</td>
        <td className="num">{bot.processed.toLocaleString()}</td>
        <td className={`num ${bot.failed ? "text-bad" : ""}`}>{bot.failed}</td>
        <td className="muted small">{bot.state === "stopped" ? "–" : ago(bot.heartbeat_age)}</td>
        <td className="row-actions"><BotActions bot={bot} docker={docker} onChange={onChange} /></td>
      </tr>
      {open && (
        <tr className="details-row">
          <td colSpan={7}><BotEvents bot={bot} /></td>
        </tr>
      )}
    </>
  );
}

// ---------------------------------------------------------------- settings
function StageSettings({ stage, onChange }) {
  const editable = stage.editable;
  const initial = useMemo(() => Object.fromEntries(Object.entries(editable).map(([k, v]) => [k, String(v.value ?? "")])),
                          [editable]);
  const [form, setForm] = useState(initial);
  const [message, setMessage] = useState(null);
  const [errors, setErrors] = useState({});
  const save = useMutation({
    mutationFn: (body) => api(`/pipeline/${stage.stage}/settings/`, { method: "PATCH", body }),
    onSuccess: (r) => {
      setErrors({});
      setForm(Object.fromEntries(Object.keys(editable).map((k) => [k, String(r.settings[k] ?? "")])));
      setMessage("Saved. Bots use the new settings from their next batch, no restart needed.");
      onChange();
    },
    onError: (e) => { setMessage(null); setErrors({ form: e.message }); },
  });
  const keys = Object.keys(editable);
  if (!keys.length && !stage.can_switch_off) return <p className="muted">This stage has no settings that can be changed here.</p>;
  const changed = Object.fromEntries(keys.filter((k) => form[k] !== initial[k]).map((k) => [k, Number(form[k])]));
  const custom = keys.filter((k) => editable[k].value !== editable[k].default);

  return (
    <form className="settings" onSubmit={(e) => { e.preventDefault(); save.mutate(changed); }}>
      {errors.form && <p className="error">{errors.form}</p>}
      {message && <p className="notice">{message}</p>}
      {stage.can_switch_off && <StageSwitch stage={stage} busy={save.isPending}
                                            onToggle={(on) => save.mutate({ enabled: on })} />}
      <div className="formgrid">
        {keys.map((k) => {
          const [label, hint] = SETTING_LABELS[k] ?? [k, ""];
          const meta = editable[k];
          return (
            <label key={k}>
              {label}
              <input type="number" min={meta.min} max={meta.max} step={meta.decimal ? 0.01 : 1}
                     value={form[k]} required
                     onChange={(e) => setForm({ ...form, [k]: e.target.value })} />
              <span className="hint">{hint}. Default {meta.default ?? "none"}
                {meta.value !== meta.default && (
                  <> · <button type="button" className="linklike linklike--sm"
                               onClick={() => save.mutate({ [k]: null })}>reset</button></>
                )}
              </span>
            </label>
          );
        })}
      </div>
      <div className="addbot__actions">
        <button className="btn btn--primary" disabled={!Object.keys(changed).length || save.isPending}>
          {save.isPending ? "Saving…" : "Save settings"}</button>
        {custom.length > 0 && (
          <button type="button" className="btn btn--quiet" disabled={save.isPending}
                  onClick={() => save.mutate(Object.fromEntries(custom.map((k) => [k, null])))}>Reset all to defaults</button>
        )}
      </div>
    </form>
  );
}

// A stage that can be switched off: what happens to its waiting items, in words.
const SWITCH_TEXT = {
  preprocess: {
    unit: "images", goes: "go straight to OCR",
    on: "images are cleaned before OCR", off: "images skip this stage and go straight to OCR",
  },
  llm: {
    unit: "folders", goes: "go to manual correction",
    on: "unclear folders are checked by the LLM", off: "unclear folders go to manual correction",
  },
};

function StageSwitch({ stage, busy, onToggle }) {
  const text = SWITCH_TEXT[stage.stage] ?? SWITCH_TEXT.preprocess;
  const ask = () => {
    if (stage.enabled && !window.confirm(
      `Switch ${stage.label.toLowerCase()} off? The ${stage.waiting.toLocaleString()} waiting ${text.unit} ${text.goes}, ` +
      `and new ${text.unit} skip this stage until you switch it on again.`)) return;
    onToggle(!stage.enabled);
  };
  return (
    <div className="switchrow">
      <label className="switch">
        <input type="checkbox" role="switch" checked={stage.enabled} disabled={busy} onChange={ask} />
        <span className="switch__track" aria-hidden="true" />
        <span>{stage.enabled ? "On" : "Off"}: {stage.enabled ? text.on : text.off}</span>
      </label>
    </div>
  );
}

// ---------------------------------------------------------------- failures
function FailedItems({ stage, onChange }) {
  const queryClient = useQueryClient();
  const failed = useQuery({
    queryKey: ["failed", stage.level],
    queryFn: () => api(`/pipeline/failed/?level=${stage.level}`),
    refetchInterval: 5000,
  });
  const [picked, setPicked] = useState(new Set());
  const [message, setMessage] = useState(null);
  const items = (failed.data ?? []).filter((i) => i.failed_in === stage.stage);
  const retry = useMutation({
    mutationFn: (ids) => api("/pipeline/retry/", { method: "POST", body: { level: stage.level, ids } }),
    onSuccess: (r) => {
      setPicked(new Set());
      setMessage(`${r.moved} item${r.moved === 1 ? "" : "s"} back in the ${stage.label} line` +
                 (r.folders_reopened ? `; ${r.folders_reopened} folder${r.folders_reopened === 1 ? "" : "s"} will be decided again` : "."));
      queryClient.invalidateQueries({ queryKey: ["failed"] });
      onChange();
    },
    onError: (e) => setMessage(e.message),
  });
  const toggle = (id) => setPicked((p) => { const n = new Set(p); n.has(id) ? n.delete(id) : n.add(id); return n; });

  if (failed.isLoading) return <p className="muted">Loading…</p>;
  return (
    <>
      {message && <p className="notice">{message}</p>}
      {!items.length ? (
        <div className="empty empty--slim"><p>Nothing failed in {stage.label.toLowerCase()}.</p></div>
      ) : (
        <>
          <div className="toolbar">
            <span className="muted small">{items.length} failed {stage.level === "image" ? "image" : "folder"}{items.length === 1 ? "" : "s"}
              {items.length >= 200 ? " (newest 200 shown)" : ""}</span>
            <button className="btn btn--sm" disabled={!picked.size || retry.isPending}
                    onClick={() => retry.mutate([...picked])}><Icon name="retry" size={16} /> Retry selected ({picked.size})</button>
            <button className="btn btn--sm btn--primary" disabled={retry.isPending}
                    onClick={() => retry.mutate(items.map((i) => i.id))}><Icon name="retry" size={16} /> Retry all {items.length}</button>
          </div>
          <div className="tablewrap tablewrap--flat">
            <table className="table">
              <thead><tr><th className="check-col"><span className="sr-only">Select</span></th><th>{stage.level === "image" ? "Image" : "Folder"}</th>
                {stage.level === "image" && <th>Folder</th>}<th className="num">Tries</th><th>Error</th></tr></thead>
              <tbody>
                {items.map((i) => (
                  <tr key={i.id}>
                    <td className="check-col"><input type="checkbox" checked={picked.has(i.id)} onChange={() => toggle(i.id)}
                                                     aria-label={`Select ${i.name}`} /></td>
                    <td>{i.name}</td>
                    {stage.level === "image" && <td className="muted">{i.folder}</td>}
                    <td className="num">{i.attempts}</td>
                    <td className="text-bad small">{i.error}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  );
}
