// Every bot, whatever its stage: create one (with its own name and API account), start,
// stop, edit or remove it. The Pipeline page shows the same bots per stage, with + / −.
import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api.js";
import { BotActions, BotEvents, DockerNote, STAGES, STAGE_LABEL, StatusDot, ago, statusOf } from "../components/BotParts.jsx";

const LIVE = 2000;

export default function Bots() {
  const queryClient = useQueryClient();
  const bots = useQuery({ queryKey: ["bots"], queryFn: () => api("/bots/?page_size=500"), refetchInterval: LIVE });
  const pipeline = useQuery({ queryKey: ["pipeline"], queryFn: () => api("/pipeline/"), refetchInterval: 5000 });
  const [filter, setFilter] = useState("all");
  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["bots"] });
    queryClient.invalidateQueries({ queryKey: ["pipeline"] });
  };

  const list = bots.data?.results ?? [];
  const shown = filter === "all" ? list : list.filter((b) => b.stage === filter);
  const realApi = pipeline.data && !pipeline.data.ocr_api_mock;
  const docker = pipeline.data?.bots_managed_by === "docker";
  const waitingForSupervisor = list.some(
    (b) => b.desired_running && b.state !== "running" && (b.heartbeat_age == null || b.heartbeat_age > 15));
  const count = (pred) => list.filter(pred).length;

  return (
    <>
      <header className="pagehead pagehead--row">
        <div>
          <h1>Bots</h1>
          <p className="muted">Every bot works in one stage of the line.{" "}
            {docker ? "Each bot is one Docker container." : <>Create bots here with their own name and API account, or
              press + on a stage of the <Link to="/pipeline">Pipeline</Link> page for a quick one.</>}</p>
        </div>
        {!docker && <AddBot existing={list} onCreated={refresh} realApi={realApi} />}
      </header>
      {docker && <DockerNote stage={filter === "all" ? null : filter} />}

      {waitingForSupervisor && (
        <p className="banner banner--bad" role="alert">
          {docker ? <>Some bots haven’t reported for a while. Are their containers running? <code>docker compose ps</code></>
                  : <>Some bots are switched on but haven’t started. Is the supervisor running? <code>make start-supervisor</code></>}
        </p>
      )}

      <div className="statrow statrow--4">
        <Stat label="Bots" value={list.length} />
        <Stat label="Running" value={count((b) => statusOf(b, docker).label === "Running")} />
        <Stat label={docker ? "Paused" : "Switched off"} value={count((b) => !b.desired_running)} />
        <Stat label="Need attention" value={count((b) => statusOf(b, docker).tone === "bad")}
              tone={count((b) => statusOf(b, docker).tone === "bad") ? "bad" : ""}
              hint={docker ? "not responding or container gone" : "crashed or not responding"} />
      </div>

      <section className="panel">
        <div className="tabs tabs--wide" role="tablist" aria-label="Filter by stage">
          {[["all", "All"], ...STAGES].map(([key, label]) => (
            <button key={key} role="tab" aria-selected={filter === key} className={`tab ${filter === key ? "tab--on" : ""}`}
                    onClick={() => setFilter(key)}>
              {label} <span className="tab__n">{key === "all" ? list.length : count((b) => b.stage === key)}</span>
            </button>
          ))}
        </div>
        {bots.isLoading ? <p className="muted">Loading…</p>
          : shown.length === 0 ? (
            <div className="empty empty--slim"><p>No {filter === "all" ? "" : `${STAGE_LABEL[filter]} `}bots yet. Use <strong>Add bot</strong> above.</p></div>
          ) : <BotTable bots={shown} onChange={refresh} realApi={realApi} docker={docker} />}
      </section>
    </>
  );
}

function Stat({ label, value, hint, tone = "" }) {
  return (
    <div className={`stat ${tone && `stat--${tone}`}`}>
      <span className="stat__value">{value}</span>
      <span className="stat__label">{label}</span>
      {hint && <span className="stat__hint">{hint}</span>}
    </div>
  );
}

// ---------------------------------------------------------------- the list
function BotTable({ bots, onChange, realApi, docker }) {
  const [open, setOpen] = useState(null);
  return (
    <div className="tablewrap tablewrap--flat">
      <table className="table bots">
        <thead>
          <tr><th>Bot</th><th>Stage</th><th>Status</th><th>Working on</th><th className="num">Done</th>
            <th className="num">Failed</th><th>Last seen</th><th /></tr>
        </thead>
        <tbody>
          {bots.map((bot) => (
            <BotRow key={bot.id} bot={bot} open={open === bot.id} realApi={realApi} onChange={onChange} docker={docker}
                    onToggle={() => setOpen(open === bot.id ? null : bot.id)} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function BotRow({ bot, open, onToggle, onChange, realApi, docker }) {
  const ocr = bot.stage === "ocr";
  return (
    <>
      <tr className={open ? "is-open" : ""}>
        <td>
          <button className="linklike" onClick={onToggle} aria-expanded={open}>{bot.name}</button>
          <div className="muted small">
            {bot.shard ? `shard ${bot.shard}`
              : ocr ? (bot.has_account ? `${bot.api_username}${bot.rate_limit ? ` · ${bot.rate_limit}/s` : ""}`
                                       : <span className={realApi ? "text-bad" : ""}>no API account{realApi ? " (needed)" : ""}</span>)
              : ""}
          </div>
        </td>
        <td><span className={`stagepill stagepill--${bot.stage}`}>{STAGE_LABEL[bot.stage] ?? bot.stage}</span></td>
        <td><StatusDot bot={bot} docker={docker} /></td>
        <td className="working">{bot.current_task || <span className="muted">Idle</span>}</td>
        <td className="num">{bot.processed.toLocaleString()}</td>
        <td className={`num ${bot.failed ? "text-bad" : ""}`}>{bot.failed}</td>
        <td className="muted small">{bot.state === "stopped" ? "–" : ago(bot.heartbeat_age)}</td>
        <td className="row-actions">
          <BotActions bot={bot} docker={docker} onChange={onChange}>
            <button className="btn btn--sm btn--quiet" onClick={onToggle}>{open ? "Close" : "Edit"}</button>
          </BotActions>
        </td>
      </tr>
      {open && (
        <tr className="details-row">
          <td colSpan={8}>
            <div className="botedit">
              <EditBot bot={bot} onChange={onChange} docker={docker} />
              <BotEvents bot={bot} />
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

function EditBot({ bot, onChange, docker }) {
  const [form, setForm] = useState({ api_username: bot.api_username, password: "", rate_limit: String(bot.rate_limit) });
  const [message, setMessage] = useState(null);
  const save = useMutation({
    mutationFn: (body) => api(`/bots/${bot.id}/`, { method: "PATCH", body }),
    onSuccess: () => { setForm((f) => ({ ...f, password: "" })); setMessage({ ok: true, text: "Saved. The bot uses it from its next batch." }); onChange(); },
    onError: (e) => setMessage({ ok: false, text: e.message }),
  });
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value });
  const submit = (e) => {
    e.preventDefault();
    const body = { api_username: form.api_username.trim(), rate_limit: Number(form.rate_limit) || 0 };
    if (form.password) body.password = form.password;
    save.mutate(body);
  };
  return (
    <form className="addbot addbot--inline" onSubmit={submit}>
      <h3>Settings of {bot.name}</h3>
      {message && <p className={message.ok ? "notice" : "error"}>{message.text}</p>}
      <div className="formgrid">
        <label>API username<input value={form.api_username} onChange={set("api_username")} autoComplete="off"
                                  placeholder={bot.stage === "ocr" ? "OCR API account" : "not needed for this stage"} /></label>
        <label>New API password<input type="password" value={form.password} onChange={set("password")} autoComplete="new-password"
                                      placeholder={bot.has_account ? "leave empty to keep" : ""} /></label>
        <label>Rate limit (calls/s, 0 = none)<input type="number" min={0} step="0.5" value={form.rate_limit} onChange={set("rate_limit")} /></label>
      </div>
      <p className="hint">{docker
        ? "Applies until the container restarts; then envs/.env.ocr (BOT_API_USERNAME, BOT_RATE_LIMIT) applies again."
        : "The stage can’t change: remove the bot and add one to the other stage. Clear the username to remove the account."}</p>
      <button className="btn btn--sm btn--primary" disabled={save.isPending}>{save.isPending ? "Saving…" : "Save"}</button>
    </form>
  );
}

// ---------------------------------------------------------------- add a bot
function nextName(stage, existing) {
  const names = new Set(existing.map((b) => b.name));
  let n = 1;
  while (names.has(`${stage}-${n}`)) n += 1;
  return `${stage}-${n}`;
}

function AddBot({ existing, onCreated, realApi }) {
  const [open, setOpen] = useState(false);
  const [form, setForm] = useState({ stage: "ocr", name: "", api_username: "", password: "", rate_limit: 0, start: true });
  const [error, setError] = useState("");
  const create = useMutation({
    mutationFn: async () => {
      const { start, ...body } = form;
      const bot = await api("/bots/", { method: "POST", body: {
        ...body, name: body.name.trim() || nextName(body.stage, existing), rate_limit: Number(body.rate_limit) || 0 } });
      if (start) await api(`/bots/${bot.id}/start/`, { method: "POST" });
      return bot;
    },
    onSuccess: () => { setForm({ ...form, name: "", api_username: "", password: "", rate_limit: 0 }); setError(""); setOpen(false); onCreated(); },
    onError: (e) => setError(e.message),
  });
  const set = (key) => (e) => setForm({ ...form, [key]: e.target.type === "checkbox" ? e.target.checked : e.target.value });
  const ocr = form.stage === "ocr";

  if (!open) return <button className="btn btn--primary" onClick={() => setOpen(true)}>Add bot</button>;
  return (
    <form className="addbot addbot--card" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
      <h2>New bot</h2>
      {error && <p className="error">{error}</p>}
      <fieldset className="stagepick">
        <legend>Stage</legend>
        {STAGES.map(([key, label, about]) => (
          <label key={key} className={`stagepick__opt ${form.stage === key ? "is-on" : ""}`}>
            <input type="radio" name="stage" value={key} checked={form.stage === key} onChange={set("stage")} />
            <strong>{label}</strong><span>{about}</span>
          </label>
        ))}
      </fieldset>
      <div className="formgrid">
        <label>Name<input value={form.name} onChange={set("name")} placeholder={nextName(form.stage, existing)}
                          pattern="[A-Za-z0-9_\-]+" title="Letters, numbers, - and _ only" /></label>
        {ocr && <>
          <label>API username<input value={form.api_username} onChange={set("api_username")} autoComplete="off"
                                    required={realApi} placeholder={realApi ? "" : "optional while the API is mocked"} /></label>
          <label>API password<input type="password" value={form.password} onChange={set("password")} autoComplete="new-password"
                                    required={realApi || Boolean(form.api_username)} /></label>
          <label>Rate limit (calls/s, 0 = none)<input type="number" min={0} step="0.5" value={form.rate_limit} onChange={set("rate_limit")} /></label>
        </>}
      </div>
      {ocr && <p className="hint">Each OCR bot calls the OCR API with its own account; the rate limit protects that account’s limit.</p>}
      <label className="check"><input type="checkbox" checked={form.start} onChange={set("start")} /> Start it right away</label>
      <div className="addbot__actions">
        <button className="btn btn--primary" disabled={create.isPending}>{create.isPending ? "Adding…" : "Add bot"}</button>
        <button type="button" className="btn btn--quiet" onClick={() => setOpen(false)}>Cancel</button>
      </div>
    </form>
  );
}
