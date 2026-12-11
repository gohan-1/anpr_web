// The assembly line as a live road map. Items drive along the roads between the stages; the blocks
// standing before a stage are its line (a traffic jam = a line that is too long). Click a stage to
// see it in depth: every bot and what it holds right now, waits, speeds, OCR call quality.
// On the right: the folders that were just read, as they come in.
// Nothing can be changed here: bots and settings are on the Pipeline page.
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api.js";
import Plate from "../components/Plate.jsx";
import { ago } from "../components/BotParts.jsx";

const LIVE = 2000;             // the picture refreshes every 2 seconds
const SPEED_WINDOW = 20000;    // "speed now" = items finished over the last 20 seconds
const MINUTES = 30;            // length of the speed bars

// Where everything stands on the map (a 1200 x 420 drawing)
const AT = { reader: [70, 200], preprocess: [330, 200], ocr: [590, 200], llm: [820, 80], trip: [960, 200] };
const ROADS = {
  toPreprocess: "M130,200 L270,200",
  toOcr: "M390,200 L530,200",
  toTrip: "M650,200 L900,200",
  toLlm: "M650,185 C690,185 675,80 715,80 L760,80",
  llmToTrip: "M880,80 C960,80 960,90 960,150",
  toManual: "M650,215 C690,215 675,350 715,350 L760,350",
  toDiscard: "M620,262 L620,405 C620,440 650,440 690,440 L760,440",
  toWrongDirection: "M600,262 L600,455 C600,488 632,488 665,488 L935,488 C965,488 965,488 965,472",
  toDone: "M1020,200 L1110,200",
};

export default function Flow() {
  const overview = useQuery({ queryKey: ["pipeline"], queryFn: () => api("/pipeline/"), refetchInterval: LIVE });
  const live = useQuery({ queryKey: ["pipeline-live"], queryFn: () => api("/pipeline/live/"), refetchInterval: 3000 });
  const history = useQuery({ queryKey: ["pipeline-history", MINUTES], refetchInterval: 10000,
                             queryFn: () => api(`/pipeline/history/?minutes=${MINUTES}`) });
  const speeds = useSpeeds(overview.data, overview.dataUpdatedAt);
  const motion = useMotionAllowed();
  const [selected, setSelected] = useState("ocr");

  if (overview.isLoading) return <p className="muted">Loading…</p>;
  if (overview.error) return <p className="error">{overview.error.message}</p>;
  const data = overview.data;
  const stages = Object.fromEntries(data.stages.map((s) => [s.stage, s]));
  const speedOf = (s) => speeds.stages[s.stage] ?? s.per_minute / 60;
  const limits = Object.fromEntries(data.stages.map((s, i) => [s.stage, limitOf(data.stages, i)]));
  const slowest = slowestOf(data.stages, speedOf);
  const current = stages[selected] ?? data.stages[0];
  const age = Math.max(0, Math.round((Date.now() - overview.dataUpdatedAt) / 1000));
  const waitingImages = stages.preprocess.waiting + stages.ocr.waiting;

  return (
    <>
      <header className="pagehead pagehead--row">
        <div>
          <h1>Live flow</h1>
          <p className="muted">Items drive left to right. The blocks standing before a stage are its line. Click a stage
            for its details. To add bots or change settings, open the <Link to="/pipeline">Pipeline</Link> page.</p>
        </div>
        <span className={`live ${overview.isError ? "live--bad" : ""}`}>
          <span className="live__dot" aria-hidden="true" /> {overview.isError ? "Connection lost" : `Live · updated ${age}s ago`}
        </span>
      </header>

      <section className="lf-top" aria-label="Summary">
        <Tile label="Folders being read" value={(data.folders.reading ?? 0).toLocaleString()} />
        <Tile label="Images waiting" value={waitingImages.toLocaleString()} />
        <Tile label="Images read / second" value={rate(speedOf(stages.ocr))} note={`${stages.ocr.per_minute} / min over 5 min`} />
        <Tile label="Slowest point" tone={slowest ? "warn" : "ok"}
              value={slowest ? slowest.stage.label : "None"}
              note={slowest ? (slowest.eta ? `${duration(slowest.eta)} to clear its line` : "its line is not moving") : "no line is long"} />
      </section>

      <div className="lf-board">
        <Board stages={stages} speedOf={speedOf} limits={limits} live={live.data} folders={data.folders} history={history.data}
               selected={current.stage} onSelect={setSelected} motion={motion} />
        <ul className="lf-key" aria-label="What the map shows">
          <li><span className="lf-key__image" /> image</li>
          <li><span className="lf-key__folder" /> folder</li>
          <li><span className="lf-key__tile" /><span className="lf-key__tile lf-key__tile--warn" /><span className="lf-key__tile lf-key__tile--bad" /> waiting
            in line: normal, nearly full, over the limit</li>
          <li><span className="lf-dot lf-dot--busy" /> bot working</li>
          <li><span className="lf-dot lf-dot--idle" /> nothing to do</li>
          <li><span className="lf-dot lf-dot--waiting" /> waiting</li>
          <li><span className="lf-dot lf-dot--bad" /> not responding</li>
          <li><span className="lf-dot lf-dot--off" /> stopped</li>
        </ul>
      </div>

      <div className="lf-cols">
        <StageDetail key={current.stage} stage={current} speed={speedOf(current)} botSpeeds={speeds.bots}
                     limit={limits[current.stage]} live={live.data} history={history.data}
                     folderTotal={Object.values(data.folders).reduce((a, b) => a + b, 0)} />
        <Feed live={live.data} sure={stages.ocr.settings?.trip_if_confidence_at_least} />
      </div>
    </>
  );
}

// ---------------------------------------------------------------- small helpers
const kindOf = (s) => (s.stage === "reader" || s.level === "folder" ? "folder" : "image");
const unitOf = (s) => (s.stage === "reader" || s.level === "folder" ? "folders" : "images");

function duration(seconds) {
  if (seconds == null) return "–";
  if (seconds < 90) return `${Math.max(0, Math.round(seconds))} s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} min`;
  return `${(seconds / 3600).toFixed(1)} h`;
}

function rate(perSecond) {
  if (!perSecond) return "0";
  return perSecond >= 10 ? Math.round(perSecond).toLocaleString() : perSecond.toFixed(perSecond >= 1 ? 1 : 2);
}

// The limit of a stage's line: the stage before it stops taking work while more than this wait here
// ("pause when next line is over" on the Pipeline page). Stages switched off are skipped.
function limitOf(stages, i) {
  for (let j = i - 1; j >= 0; j--) {
    if (!stages[j].enabled) continue;
    return stages[j].settings?.pause_if_next_line_over || null;
  }
  return null;
}

// The stage whose line needs the longest to clear at its current speed.
function slowestOf(stages, speedOf) {
  let worst = null;
  for (const s of stages) {
    if (s.stage === "reader" || !s.enabled || s.waiting < 50) continue;
    const speed = speedOf(s);
    const wait = speed > 0 ? s.waiting / speed : Infinity;
    if (wait > 60 && (!worst || wait > worst.wait)) worst = { stage: s, wait, eta: Number.isFinite(wait) ? wait : null };
  }
  return worst;
}

function lightOf(bot) {
  if (bot.state !== "running") return { tone: "off", label: bot.current_task ? "paused" : "stopped" };
  if (!bot.healthy) return { tone: "bad", label: "not responding" };
  if (!bot.current_task) return { tone: "idle", label: "nothing to do" };
  if (/^(wait|paus|idle|sleep|no )/i.test(bot.current_task)) return { tone: "waiting", label: "waiting" };
  return { tone: "busy", label: "working" };
}

// Speed right now, per stage and per bot: how much the "processed" counters grew over the last 20 seconds.
function useSpeeds(data, stamp) {
  const samples = useRef({});
  const [speeds, setSpeeds] = useState({ stages: {}, bots: {} });
  useEffect(() => {
    if (!data) return;
    const now = Date.now(), out = { stages: {}, bots: {} };
    const measure = (key, total) => {
      let list = samples.current[key] ?? [];
      if (list.length && total < list[list.length - 1].total) list = [];      // counter went back: start again
      list = [...list, { at: now, total }].filter((p) => now - p.at <= SPEED_WINDOW);
      samples.current[key] = list;
      const seconds = (now - list[0].at) / 1000;
      return seconds >= 4 ? (total - list[0].total) / seconds : undefined;    // undefined: not measured yet
    };
    for (const s of data.stages) {
      const speed = measure(`stage:${s.stage}`, s.bots.reduce((sum, b) => sum + b.processed, 0));
      if (speed !== undefined) out.stages[s.stage] = speed;
      for (const b of s.bots) {
        const own = measure(`bot:${b.id}`, b.processed);
        if (own !== undefined) out.bots[b.id] = own;
      }
    }
    setSpeeds(out);
  }, [data, stamp]);
  return speeds;
}

// People who switched animations off in their system get a still picture.
function useMotionAllowed() {
  const [allowed, setAllowed] = useState(() => !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
  useEffect(() => {
    const query = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    if (!query) return;
    const change = () => setAllowed(!query.matches);
    query.addEventListener("change", change);
    return () => query.removeEventListener("change", change);
  }, []);
  return allowed;
}

// meter: 0 to 1, drawn as a bar under the value (how full, how sure)
function Tile({ label, value, note, tone, meter }) {
  return (
    <div className={`lf-tile ${tone ? `lf-tile--${tone}` : ""}`}>
      <span className="lf-tile__label">{label}</span>
      <strong className="lf-tile__value">{value}</strong>
      {meter != null && <span className="lf-meter"><span style={{ width: `${Math.min(1, Math.max(0, meter)) * 100}%` }} /></span>}
      {note && <span className="lf-tile__note">{note}</span>}
    </div>
  );
}

// ---------------------------------------------------------------- the map
function Board({ stages, speedOf, limits, live, folders, history, selected, onSelect, motion }) {
  const routed = live?.routed_last_minute ?? { trip: 0, llm: 0, manual: 0, discard: 0, wrong_direction: 0 };
  const oldest = (name) => live?.stages?.[name]?.oldest_waiting_seconds;
  const pre = stages.preprocess;
  // with preprocessing switched off the reader's images go straight to the OCR line
  const intoOcr = pre.enabled ? speedOf(pre) : speedOf(stages.reader);
  const station = (name) => (
    <Station stage={stages[name]} at={AT[name]} speed={speedOf(stages[name])} selected={selected === name}
             trend={history?.stages?.[name]?.done}
             onSelect={() => onSelect(name)} />
  );
  return (
    <div className="lf-board__scroll">
      <svg className="lf-map" viewBox="0 0 1200 500" role="group" aria-label="The assembly line">
        <defs>
          <pattern id="lf-grid" width="24" height="24" patternUnits="userSpaceOnUse">
            <circle cx="1" cy="1" r="1" className="lf-map__grid" />
          </pattern>
          <filter id="lf-glow" x="-100%" y="-100%" width="300%" height="300%">
            <feGaussianBlur stdDeviation="2.2" result="blur" />
            <feMerge><feMergeNode in="blur" /><feMergeNode in="SourceGraphic" /></feMerge>
          </filter>
        </defs>
        <rect width="1200" height="500" fill="url(#lf-grid)" />
        <Road d={ROADS.toPreprocess} speed={speedOf(stages.reader)} motion={motion} kind="image" />
        <Road d={ROADS.toOcr} speed={intoOcr} motion={motion} kind="image" />
        <Road d={ROADS.toTrip} speed={routed.trip / 60} motion={motion} kind="folder" />
        <Road d={ROADS.toLlm} speed={routed.llm / 60} motion={motion} kind="folder" />
        <Road d={ROADS.llmToTrip} speed={speedOf(stages.llm)} motion={motion} kind="folder" />
        <Road d={ROADS.toManual} speed={routed.manual / 60} motion={motion} kind="folder" />
        <Road d={ROADS.toDiscard} speed={(routed.discard ?? 0) / 60} motion={motion} kind="folder" />
        <Road d={ROADS.toWrongDirection} speed={(routed.wrong_direction ?? 0) / 60} motion={motion} kind="folder" />
        <Road d={ROADS.toDone} speed={speedOf(stages.trip)} motion={motion} kind="folder" />

        {pre.enabled && <Line x={270} y={200} stage={pre} limit={limits.preprocess} oldest={oldest("preprocess")} center />}
        <Line x={530} y={200} stage={stages.ocr} limit={limits.ocr} oldest={oldest("ocr")} center />
        <Line x={900} y={200} stage={stages.trip} limit={limits.trip} oldest={oldest("trip")} />
        <Line x={760} y={80} stage={stages.llm} limit={limits.llm} oldest={oldest("llm")} max={4} />

        <text x={740} y={184} className="lf-map__hint" textAnchor="middle">plate is sure</text>
        <text x={662} y={126} className="lf-map__hint" textAnchor="end">not sure</text>
        <text x={704} y={286} className="lf-map__hint">low</text>
        <text x={608} y={350} className="lf-map__hint" textAnchor="end">no plate / very low</text>

        {station("reader")}{station("preprocess")}{station("ocr")}{station("llm")}{station("trip")}

        <g className="lf-sink lf-sink--warn">
          <rect x={760} y={320} width={120} height={62} rx={10} />
          <text x={820} y={342} className="lf-map__label" textAnchor="middle">Manual review</text>
          <text x={820} y={370} className="lf-map__count" textAnchor="middle">{(folders.manual ?? 0).toLocaleString()}</text>
        </g>
        <g className="lf-sink lf-sink--none">
          <rect x={760} y={410} width={120} height={62} rx={10} />
          <text x={820} y={432} className="lf-map__label" textAnchor="middle">Discarded</text>
          <text x={820} y={460} className="lf-map__count" textAnchor="middle">{(folders.discard ?? 0).toLocaleString()}</text>
        </g>
        <g className="lf-sink lf-sink--bad">
          <rect x={900} y={410} width={130} height={62} rx={10} />
          <text x={965} y={432} className="lf-map__label" textAnchor="middle">Wrong direction</text>
          <text x={965} y={460} className="lf-map__count" textAnchor="middle">{(folders.wrong_direction ?? 0).toLocaleString()}</text>
        </g>
        <g className="lf-sink lf-sink--ok">
          <rect x={1110} y={169} width={80} height={62} rx={10} />
          <text x={1150} y={191} className="lf-map__label" textAnchor="middle">Done</text>
          <text x={1150} y={219} className="lf-map__count" textAnchor="middle">{(folders.done ?? 0).toLocaleString()}</text>
        </g>
      </svg>
    </div>
  );
}

// Steps, not a smooth scale: the animation only restarts when the speed changes a lot.
const LEVELS = [[20, 6, 0.9], [5, 5, 1.3], [1, 4, 2], [0.2, 2, 3], [0, 1, 4.5]];   // [more than /s, items, seconds]

// kind: what drives here. Images are blue dots, folders are white plates.
function Road({ d, speed, motion, kind }) {
  const level = speed > 0 ? LEVELS.find(([least]) => speed > least) : null;
  return (
    <g className={`lf-road lf-road--${kind} ${level ? "lf-road--on" : ""}`}>
      <path d={d} className="lf-road__bed" />
      {level && <path d={d} className="lf-road__lane" />}
      <path d={d} className="lf-road__mid" />
      {motion && level && Array.from({ length: level[1] }, (_, i) => {
        const move = <animateMotion dur={`${level[2]}s`} begin={`${((-level[2] * i) / level[1]).toFixed(2)}s`}
                                    repeatCount="indefinite" path={d} rotate="auto" />;
        return kind === "image"
          ? <circle key={`${level[1]}-${i}`} r={4.5} className="lf-road__item" filter="url(#lf-glow)">{move}</circle>
          : <rect key={`${level[1]}-${i}`} x={-7} y={-4} width={14} height={8} rx={2} className="lf-road__item"
                  filter="url(#lf-glow)">{move}</rect>;
      })}
    </g>
  );
}

// How many blocks stand in a line. With a limit: 10 blocks = the limit.
// Without: every block is about 3 times more (9 waiting = 2 blocks, 999 = 6, 99,999 = 10).
function blocksOf(waiting, limit, max) {
  if (!waiting) return 0;
  const share = limit ? waiting / limit : Math.log10(waiting + 1) / 5;
  return Math.max(1, Math.min(max, Math.round(share * max)));
}

// center: the texts sit in the middle of a short road, not at its end
function Line({ x, y, stage: s, limit, oldest, max = 10, center = false }) {
  const [tx, anchor] = center ? [x - 70, "middle"] : [x - 6, "end"];
  const notes = [limit ? `${Math.round((s.waiting / limit) * 100)}%${center ? "" : " of limit"}` : "",
                 s.waiting > 0 && oldest != null ? `oldest ${duration(oldest)}` : ""].filter(Boolean);
  const blocks = blocksOf(s.waiting, limit, max);
  const tone = limit && s.waiting >= limit ? "bad" : limit && s.waiting >= limit * 0.8 ? "warn" : "";
  return (
    <g className={`lf-line lf-line--${kindOf(s)} ${tone ? `lf-line--${tone}` : ""}`}>
      {Array.from({ length: blocks }, (_, i) => (
        <rect key={i} x={x - 6 - (i + 1) * 11} y={y - 7} width={9} height={14} rx={2} className="lf-line__block" />
      ))}
      <text x={tx} y={y - 16} textAnchor={anchor} className="lf-line__count">{s.waiting.toLocaleString()} waiting</text>
      {notes.length > 0 && <text x={tx} y={y + 26} textAnchor={anchor} className="lf-map__hint">{notes.join(" · ")}</text>}
    </g>
  );
}

// The small curve at the bottom of a stage: what it finished per minute over the last half hour.
function trendPath(values, x, y, width, height) {
  const top = Math.max(...values, 1), step = width / (values.length - 1);
  const points = values.map((v, i) => `${(x + i * step).toFixed(1)},${(y - (v / top) * height).toFixed(1)}`);
  return { line: `M${points.join(" L")}`, area: `M${x},${y} L${points.join(" L")} L${x + width},${y} Z` };
}

function Station({ stage: s, at: [x, y], speed, selected, onSelect, trend }) {
  const curve = trend && trend.length > 1 && trend.some((v) => v > 0) ? trendPath(trend, x - 50, y + 57, 100, 16) : null;
  const lights = s.bots.map((b) => ({ bot: b, ...lightOf(b) }));
  const busy = lights.filter((l) => l.tone === "busy").length;
  const shown = lights.slice(0, 7);
  const left = x - (shown.length * 14 - 4) / 2;
  const classes = ["lf-station", `lf-station--${kindOf(s)}`, selected && "is-selected", !s.enabled && "is-off", busy > 0 && "is-busy",
                   lights.some((l) => l.tone === "bad") && "is-bad"].filter(Boolean).join(" ");
  return (
    <g className={classes} role="button" tabIndex={0} aria-pressed={selected}
       aria-label={`${s.label}: ${rate(speed)} per second, ${busy} of ${s.bots.length} bots working. Show details`}
       onClick={onSelect} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onSelect(); } }}>
      <rect x={x - 60} y={y - 56} width={120} height={118} rx={12} className="lf-station__box" />
      <rect x={x - 20} y={y - 58} width={40} height={5} rx={2.5} className="lf-station__kind" />
      {curve && <path d={curve.area} className="lf-station__area" />}
      {curve && <path d={curve.line} className="lf-station__trend" />}
      <text x={x} y={y - 34} textAnchor="middle" className="lf-map__label">{s.label}</text>
      <text x={x} y={y - 6} textAnchor="middle" className="lf-station__rate">
        {rate(speed)}<tspan className="lf-station__unit"> /s</tspan>
      </text>
      <text x={x} y={y + 11} textAnchor="middle" className="lf-map__hint">
        {!s.enabled ? "switched off" : s.bots.length ? `${busy} of ${s.bots.length} working` : "no bots"}
      </text>
      {shown.map((l, i) => (
        <rect key={l.bot.id} x={left + i * 14} y={y + 20} width={10} height={10} rx={2.5} className={`lf-light lf-light--${l.tone}`}>
          <title>{`${l.bot.name}: ${l.label}${l.bot.current_task ? ` · ${l.bot.current_task}` : ""}`}</title>
        </rect>
      ))}
      {lights.length > shown.length && (
        <text x={left + shown.length * 14} y={y + 29} className="lf-map__hint">+{lights.length - shown.length}</text>
      )}
      {s.failed > 0 && (
        <g>
          <title>{`${s.failed} failed in this stage`}</title>
          <circle cx={x + 56} cy={y - 52} r={12} className="lf-station__failed" />
          <text x={x + 56} y={y - 48} textAnchor="middle" className="lf-station__failedn">{s.failed > 99 ? "99+" : s.failed}</text>
        </g>
      )}
    </g>
  );
}

// ---------------------------------------------------------------- one stage in depth
function StageDetail({ stage: s, speed, botSpeeds, limit, live, history, folderTotal }) {
  const reader = s.stage === "reader";
  const unit = unitOf(s);
  const oldest = live?.stages?.[s.stage]?.oldest_waiting_seconds;
  const eta = !reader && s.waiting > 0 && speed > 0 ? s.waiting / speed : null;
  const ocr = s.stage === "ocr" ? live?.ocr : null;
  const full = limit ? s.waiting / limit : null;

  return (
    <section className={`panel lf-detail lf-detail--${kindOf(s)}`} aria-label={`${s.label} in depth`}>
      <h2><span className="lf-detail__swatch" aria-hidden="true" />{s.label} <span className="muted lf-detail__sub">{s.enabled ? `works on ${unit}` : "switched off"}</span></h2>

      <div className="lf-tiles">
        {reader ? <Tile label="Folders found so far" value={folderTotal.toLocaleString()} />
                : <Tile label="Waiting in its line" value={s.waiting.toLocaleString()}
                        tone={full >= 1 ? "bad" : full >= 0.8 ? "warn" : undefined} meter={limit ? full : undefined}
                        note={limit ? `${Math.round(full * 100)}% of the limit ${limit.toLocaleString()}` : "this line has no limit"} />}
        {!reader && <Tile label="Being worked on" value={s.working.toLocaleString()} />}
        {!reader && <Tile label="Oldest one has waited" value={s.waiting ? duration(oldest) : "–"} />}
        <Tile label="Speed now" value={`${rate(speed)} / s`} note={`${s.per_minute} / min over 5 min`} />
        {!reader && <Tile label="Line clears in" value={eta ? duration(eta) : s.waiting ? "not moving" : "empty"}
                          tone={s.waiting && !eta ? "bad" : undefined} />}
        <Tile label="Failed" value={s.failed.toLocaleString()} tone={s.failed ? "bad" : undefined} />
      </div>

      {ocr && ocr.sample > 0 && (
        <>
          <h3 className="lf-detail__h">OCR calls: the newest {ocr.sample} images read</h3>
          <div className="lf-tiles">
            <Tile label="Average time" value={ocr.avg_ms == null ? "–" : `${ocr.avg_ms.toLocaleString()} ms`} />
            <Tile label="Slowest" value={ocr.slowest_ms == null ? "–" : `${ocr.slowest_ms.toLocaleString()} ms`} />
            <Tile label="Needed a retry" value={ocr.retried} tone={ocr.retried ? "warn" : undefined} />
            <Tile label="No plate found" value={ocr.no_plate} />
            <Tile label="Average confidence" value={ocr.avg_confidence == null ? "–" : `${Math.round(ocr.avg_confidence * 100)}%`}
                  meter={ocr.avg_confidence ?? undefined} tone={ocr.avg_confidence == null ? undefined : "ok"} />
          </div>
        </>
      )}

      <h3 className="lf-detail__h">Finished per minute, last {MINUTES} minutes</h3>
      <SpeedBars history={history?.stages?.[s.stage]} minutes={history?.minutes} unit={unit} />

      <h3 className="lf-detail__h">Bots</h3>
      {s.bots.length === 0 ? <p className="muted">This stage has no bots.</p> : (
        <div className="tablewrap tablewrap--flat">
          <table className="table">
            <thead><tr><th>Bot</th><th>Doing now</th><th>Holding</th><th className="num">Speed</th>
              <th className="num">Done</th><th className="num">Failed</th><th>Last signal</th></tr></thead>
            <tbody>
              {s.bots.map((b) => {
                const light = lightOf(b), held = live?.holding?.[b.name];
                const fastest = Math.max(...s.bots.map((x) => botSpeeds[x.id] ?? 0), 0.001);
                return (
                  <tr key={b.id}>
                    <td className="lf-botname"><span className={`lf-dot lf-dot--${light.tone}`} /> {b.name}</td>
                    <td>{b.current_task || <span className="muted">{light.label}</span>}</td>
                    <td>{held ? (
                      <span title={held.items.join(", ")}>
                        {held.count} {held.count === 1 ? unit.slice(0, -1) : unit}, oldest {duration(held.oldest_seconds)}
                        <span className="lf-held">
                          {held.items.slice(0, 3).map((name) => <span key={name} className="lf-held__item">{name}</span>)}
                          {held.count > 3 && <span className="lf-held__more">+{held.count - 3}</span>}
                        </span>
                      </span>) : <span className="muted">nothing</span>}</td>
                    <td className="num lf-botspeed">
                      {botSpeeds[b.id] === undefined ? "–" : `${rate(botSpeeds[b.id])} / s`}
                      <span className="lf-meter"><span style={{ width: `${((botSpeeds[b.id] ?? 0) / fastest) * 100}%` }} /></span>
                    </td>
                    <td className="num">{b.processed.toLocaleString()}</td>
                    <td className="num">{b.failed.toLocaleString()}</td>
                    <td>{ago(b.heartbeat_age)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// Finished per minute; failures sit on top in red. Hover a bar for its numbers.
function SpeedBars({ history, minutes, unit }) {
  const [hover, setHover] = useState(null);
  if (!history || !minutes) return <div className="lf-bars lf-bars--empty">collecting…</div>;
  const totals = history.done.map((d, i) => d + history.failed[i]);
  const top = Math.max(...totals, 1);
  const sum = history.done.reduce((a, b) => a + b, 0);
  const at = (i) => new Date(minutes[i]).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return (
    <figure className="lf-bars" onMouseLeave={() => setHover(null)}>
      <div className="lf-bars__plot" role="img"
           aria-label={`${sum.toLocaleString()} ${unit} finished in the last ${minutes.length} minutes, at most ${top.toLocaleString()} in one minute`}>
        {totals.map((total, i) => (
          <span key={minutes[i]} className={`lf-bars__col ${hover === i ? "lf-bars__col--on" : ""}`} onMouseEnter={() => setHover(i)}>
            {history.failed[i] > 0 && <span className="lf-bars__bad" style={{ height: `${Math.max(3, (history.failed[i] / top) * 100)}%` }} />}
            {history.done[i] > 0 && <span className="lf-bars__ok" style={{ height: `${Math.max(3, (history.done[i] / top) * 100)}%` }} />}
          </span>
        ))}
      </div>
      <figcaption className="lf-bars__cap">
        <span>{at(0)}</span>
        <span>{hover == null ? `${sum.toLocaleString()} ${unit} in ${minutes.length} min · most in one minute: ${top.toLocaleString()}`
                             : `${at(hover)} · ${history.done[hover].toLocaleString()} done${history.failed[hover] ? ` · ${history.failed[hover]} failed` : ""}`}</span>
        <span>now</span>
      </figcaption>
    </figure>
  );
}

// ---------------------------------------------------------------- folders as they are read
const SENT_TO = {
  needs_trip: ["to trip", "done"], trip_running: ["to trip", "done"], done: ["trip made", "done"],
  needs_llm: ["to LLM", "llm"], llm_running: ["to LLM", "llm"], manual: ["manual review", "manual"], discard: ["discarded", "none"], wrong_direction: ["wrong direction", "failed"], failed: ["failed", "failed"],
};

// sure: the confidence from which a plate goes straight to trip (the OCR stage's setting)
function Feed({ live, sure }) {
  const seen = useRef(null);
  const rows = live?.recent ?? [];
  const fresh = seen.current ? rows.filter((r) => !seen.current.has(r.id)).map((r) => r.id) : [];
  useEffect(() => { if (live) seen.current = new Set(rows.map((r) => r.id)); });   // after drawing: next time they are old

  return (
    <section className="panel lf-feed" aria-label="Folders just read">
      <h2>Just read</h2>
      {rows.length === 0 && <p className="muted">No folder was read in the last 30 minutes.</p>}
      <ol className="lf-feed__list">
        {rows.map((r) => {
          const [label, chip] = SENT_TO[r.stage] ?? [r.stage, ""];
          return (
            <li key={r.id} className={`lf-feed__row lf-feed__row--${chip || "none"} ${fresh.includes(r.id) ? "lf-feed__row--new" : ""}`} title={r.reason}>
              <Plate value={r.plate} size="sm" />
              <div className="lf-feed__main">
                <Link to={`/folders?q=${encodeURIComponent(r.name)}`} className="lf-feed__name">{r.name}</Link>
                <span className="lf-feed__meta">
                  {r.confidence != null && (
                    <span className={`lf-sure ${r.confidence >= sure ? "lf-sure--ok" : "lf-sure--warn"}`}>
                      <span className="lf-meter"><span style={{ width: `${r.confidence * 100}%` }} /></span>
                      {Math.round(r.confidence * 100)}%
                    </span>
                  )}
                  {r.images} images · took {duration(r.seconds_to_read)}{r.city ? ` · ${r.city}` : ""}
                </span>
              </div>
              <div className="lf-feed__side">
                <span className={`chip lf-chip--${chip || "none"} ${chip && chip !== "llm" ? `chip--${chip}` : ""}`}>{label}</span>
                <time className="lf-feed__when">{ago(Math.max(0, Math.round((new Date(live.now) - new Date(r.read_at)) / 1000)))}</time>
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
