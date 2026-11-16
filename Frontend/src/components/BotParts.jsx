// Pieces shared by the Bots and Pipeline pages.
import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { api } from "../api.js";

export const STAGES = [
  ["reader", "Reading", "Finds new vehicle folders (disk scan or Kafka messages) and puts their images in the first line"],
  ["preprocess", "Preprocessing", "Cleans each image for OCR (placeholder for now)"],
  ["ocr", "OCR", "Sends each image to the OCR API with this bot's own account and rate limit"],
  ["llm", "LLM", "Decides folders the OCR wasn't sure about (placeholder for now)"],
  ["trip", "Trip", "Creates the trip for decided folders (placeholder for now)"],
];
export const STAGE_LABEL = Object.fromEntries(STAGES.map(([k, l]) => [k, l]));

// eslint-disable-next-line react-refresh/only-export-components
export function statusOf(bot, docker = false) {
  if (docker && containerStopped(bot)) return { label: "Container stopped", tone: "none" };
  if (docker && isGone(bot)) return { label: "Container gone", tone: "bad" };
  if (docker && !bot.desired_running) return { label: "Paused", tone: "none" };
  if (bot.delete_requested) return { label: "Removing", tone: "warn" };
  if (bot.state === "running") return bot.healthy ? { label: "Running", tone: "ok" } : { label: "Not responding", tone: "bad" };
  if (bot.state === "crashed") return { label: "Crashed", tone: "bad" };
  if (bot.state === "starting") return { label: "Starting", tone: "warn" };
  if (bot.state === "stopping") return { label: "Stopping", tone: "warn" };
  return bot.desired_running ? { label: "Waiting to start", tone: "warn" } : { label: "Stopped", tone: "none" };
}

// eslint-disable-next-line react-refresh/only-export-components
export const ago = (s) => (s == null ? "–" : s < 60 ? `${s}s ago` : s < 3600 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`);

// Docker mode: no heartbeat for over a minute = its container was stopped or removed.
// eslint-disable-next-line react-refresh/only-export-components
export const isGone = (bot) => bot.heartbeat_age == null || bot.heartbeat_age > 60;
// Docker mode: switched on but stopped = its container was stopped, scaled down or replaced
// (a PAUSED bot is switched off). The housekeeper removes such rows after a minute.
// eslint-disable-next-line react-refresh/only-export-components
export const containerStopped = (bot) => bot.state === "stopped" && bot.desired_running;

export function StatusDot({ bot, docker = false }) {
  const s = statusOf(bot, docker);
  return <><span className={`dot dot--${s.tone}`} aria-hidden="true" /> {s.label}</>;
}

export function BotEvents({ bot }) {
  const events = useQuery({ queryKey: ["bot-events", bot.id], queryFn: () => api(`/bots/${bot.id}/events/`), refetchInterval: 3000 });
  return (
    <div className="bot-details">
      <dl className="facts">
        <div><dt>Host</dt><dd>{bot.host || "–"}</dd></div>
        <div><dt>Process id</dt><dd>{bot.pid ?? "–"}</dd></div>
        <div><dt>Started</dt><dd>{bot.started_at ? new Date(bot.started_at).toLocaleString() : "–"}</dd></div>
        <div><dt>Restarts</dt><dd>{bot.restarts}</dd></div>
      </dl>
      {bot.last_error && <p className="error small">Last error: {bot.last_error}</p>}
      <h3>Recent events</h3>
      <ul className="events">
        {(events.data ?? []).map((e) => (
          <li key={e.id} className={`event event--${e.level}`}>
            <time>{new Date(e.created_at).toLocaleTimeString()}</time> {e.message}
          </li>
        ))}
        {events.data?.length === 0 && <li className="muted">No events yet.</li>}
      </ul>
    </div>
  );
}

// Start/Stop/Remove for one bot. Docker mode: a bot IS a container, so Stop/Start only
// pause/resume it, and only the leftover row of a container that is gone can be removed.
export function BotActions({ bot, docker = false, onChange, children }) {
  const [error, setError] = useState("");
  const act = useMutation({
    mutationFn: ({ path, method = "POST" }) => api(path, { method }),
    onSuccess: () => { setError(""); onChange(); },
    onError: (e) => setError(e.message),
  });
  const busy = act.isPending || bot.delete_requested;
  const leftover = docker && (containerStopped(bot) || isGone(bot));    // nothing runs behind this row
  const removable = !docker || leftover;
  const remove = () => {
    const note = docker ? "Its container is gone; this removes the leftover row." :
      bot.state === "running" ? "It finishes its current batch first." : "";
    if (window.confirm(`Remove ${bot.name}? ${note}`)) act.mutate({ path: `/bots/${bot.id}/`, method: "DELETE" });
  };
  return (
    <>
      {leftover ? null : bot.desired_running
        ? <button className="btn btn--sm" disabled={busy} onClick={() => act.mutate({ path: `/bots/${bot.id}/stop/` })}
                  title={docker ? "Stays alive but takes no work" : "Finishes its batch, then stops"}>{docker ? "Pause" : "Stop"}</button>
        : <button className="btn btn--sm btn--primary" disabled={busy} onClick={() => act.mutate({ path: `/bots/${bot.id}/start/` })}>
            {docker ? "Resume" : "Start"}</button>}
      {children}
      {removable && <button className="btn btn--sm btn--quiet btn--danger" disabled={busy} onClick={remove}>Remove</button>}
      {error && <div className="error small">{error}</div>}
    </>
  );
}

// Docker mode: how to add or remove bots.
export function DockerNote({ stage }) {
  return (
    <p className="banner banner--info">
      Bots run as <strong>Docker containers</strong>, one bot per container. Add or remove them with Docker, e.g.{" "}
      <code>make docker-scale STAGE={stage || "ocr"} N=3</code> (it keeps the other stages' counts). Here you can pause, resume and edit them.
    </p>
  );
}
