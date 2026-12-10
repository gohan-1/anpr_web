import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api.js";
import AuthImage from "../components/AuthImage.jsx";
import Plate from "../components/Plate.jsx";

// Development only. Beside the OCR bots, every image goes to the external preprocessing process.
// An image the process CHANGED is sent to the OCR API once more; that second answer is compared
// with the first one. An image it did NOT change gets no second call and is left out.
//
// Two views:  "Check folders"  one folder at a time: images, both answers, Right / Wrong, the true plate
//             "Results"        how good each side is, and what preprocessing changed
const pct = (v) => (v == null ? "–" : `${Math.round(v * 100)}%`);
const n = (v) => (v == null ? "–" : v.toLocaleString());
const LISTS = [
  { key: "unchecked", label: "To check" },
  { key: "differ", label: "Answers differ" },
  { key: "checked", label: "Checked" },
  { key: "changed", label: "All compared" },
  { key: "unchanged", label: "Not changed" },
];
const OUTCOME = {
  both_right: ["Both right", "is-right"],
  only_ocr: ["Only OCR right", "is-mixed"],
  only_pre: ["Only preprocessing right", "is-mixed"],
  both_wrong: ["Both wrong", "is-wrong"],
  partly: ["One side checked", "is-open"],
  "": ["Not checked", "is-open"],
};

function Outcome({ value }) {
  const [label, tone] = OUTCOME[value ?? ""] ?? OUTCOME[""];
  return <span className={`cmp-chip ${tone}`}>{label}</span>;
}

// One answer in one line: plate code, plate number, country, confidence, and the verdict if there is one.
function Answer({ side, big }) {
  if (side.state === "waiting") return <span className="muted">Not finished yet</span>;
  if (side.state === "failed") return <span className="cmp-chip is-wrong" title={side.error || ""}>Failed</span>;
  if (side.state === "same") return <span className="cmp-chip is-open" title="Preprocessing gave this image back as it was, so OCR was not called again.">Not changed</span>;
  return (
    <span className="cmp-answer">
      {side.number ? (
        <>
          <span className="cmp-code" title="Plate code">{side.code || "no code"}</span>
          <Plate value={side.number} size={big ? "lg" : "sm"} />
          {side.city && <span className="cmp-city" title="Country or emirate">{side.city}</span>}
        </>
      ) : <span className="muted">No plate found</span>}
      {side.confidence != null && <span className="muted small">{pct(side.confidence)} sure</span>}
      {!big && side.right != null && <span className={`cmp-chip ${side.right ? "is-right" : "is-wrong"}`}>{side.right ? "Right" : "Wrong"}</span>}
    </span>
  );
}

// ---------------------------------------------------------------- Results view
function Tile({ value, label, hint, bad }) {
  return (
    <div className={`stat ${bad ? "stat--bad" : ""}`}>
      <span className="stat__value">{value}</span><span className="stat__label">{label}</span>
      {hint && <span className="stat__hint">{hint}</span>}
    </div>
  );
}

function SideDetails({ title, hint, folders, images }) {
  return (
    <section className="panel cmp-side">
      <h2>{title}</h2>
      <p className="muted small">{hint}</p>
      <div className="cmp-score">
        <span className="cmp-score__value">{pct(folders.accuracy)}</span>
        <span className="cmp-score__label">
          {folders.checked
            ? <>of the checked folders right: <b>{n(folders.right)}</b> right, <b>{n(folders.wrong)}</b> wrong</>
            : "No folder checked yet"}
        </span>
      </div>
      <dl className="stats">
        <div><dt>Images right</dt><dd>{images.checked ? `${n(images.right)} of ${n(images.checked)} (${pct(images.accuracy)})` : "–"}</dd></div>
        <div><dt>Images wrong</dt><dd className={images.wrong ? "low" : ""}>{images.checked ? n(images.wrong) : "–"}</dd></div>
        <div><dt>Images read</dt><dd>{n(images.done)} of {n(images.total)}</dd></div>
        <div><dt>Still waiting</dt><dd>{n(images.waiting)}</dd></div>
        <div><dt>Failed</dt><dd className={images.failed ? "low" : ""}>{n(images.failed)}</dd></div>
        <div><dt>No plate found</dt><dd>{n(images.no_plate)}</dd></div>
        <div><dt>Average confidence</dt><dd>{pct(images.average_confidence)}</dd></div>
        <div><dt>Average time per image</dt><dd>{images.average_seconds == null ? "–" : `${images.average_seconds} s`}</dd></div>
      </dl>
    </section>
  );
}

function Results({ s }) {
  const f = s.by_folder;
  const v = f.versus;
  const vi = s.images.versus;
  const net = v.only_pre_right - v.only_ocr_right;
  const share = (x) => (v.checked ? `${pct(x / v.checked)} of checked folders` : "no folder checked yet");
  const sent = s.images.pre.total + s.unchanged.images;
  return (
    <>
      <section className="panel">
        <h2>The answer so far</h2>
        <div className="statrow">
          <Tile value={n(s.folders)} label="Folders compared" hint="at least one image changed" />
          <Tile value={`${n(v.checked)} of ${n(s.folders)}`} label="Checked by a person" hint={s.folders ? `${pct(v.checked / s.folders)} done` : ""} />
          <Tile value={pct(f.ocr.accuracy)} label="OCR right" hint={f.ocr.checked ? `${n(f.ocr.right)} of ${n(f.ocr.checked)} folders` : "nothing checked"} />
          <Tile value={pct(f.pre.accuracy)} label="With preprocessing right" hint={f.pre.checked ? `${n(f.pre.right)} of ${n(f.pre.checked)} folders` : "nothing checked"} />
          <Tile value={v.checked ? `${net > 0 ? "+" : ""}${n(net)}` : "–"} bad={net < 0} label="Effect of preprocessing"
                hint={v.checked ? `${n(v.only_pre_right)} folders made right, ${n(v.only_ocr_right)} made wrong` : "check folders to see it"} />
        </div>
        <p className="muted small">"Effect" counts only checked folders where the two sides differ: folders that preprocessing made right, minus folders it made wrong.</p>
      </section>

      <section className="panel">
        <h2>Checked folders, the four results</h2>
        <div className="statrow statrow--4">
          <Tile value={n(v.both_right)} label="Both right" hint={share(v.both_right)} />
          <Tile value={n(v.only_ocr_right)} label="Only OCR right" hint={`preprocessing made it worse · ${share(v.only_ocr_right)}`} />
          <Tile value={n(v.only_pre_right)} label="Only preprocessing right" hint={`preprocessing made it better · ${share(v.only_pre_right)}`} />
          <Tile value={n(v.both_wrong)} label="Both wrong" hint={share(v.both_wrong)} />
        </div>
      </section>

      <section className="panel">
        <h2>What preprocessing did to the images</h2>
        <div className="statrow statrow--4">
          <Tile value={n(sent)} label="Images sent" hint="to the preprocessing process" />
          <Tile value={n(s.images.pre.total)} label="Changed" hint="read by OCR a second time" />
          <Tile value={n(s.unchanged.images)} label="Not changed" hint={`left out, no second OCR call · ${n(s.unchanged.folders)} whole folders`} />
          <Tile value={n(vi.different)} label="Second answer different" hint={`of ${n(vi.both_done)} changed images read again`} />
        </div>
      </section>

      <div className="cmp-sides">
        <SideDetails title="OCR" hint="The original image, read by the OCR API as the pipeline does it." folders={f.ocr} images={s.images.ocr} />
        <SideDetails title="Preprocessing, then OCR" hint="The changed image, read by the same OCR API." folders={f.pre} images={s.images.pre} />
      </div>
    </>
  );
}

// ---------------------------------------------------------------- Check view
function AnswerCard({ title, hint, side, mark, keys, busy, onMark }) {
  const done = side.state === "done";
  return (
    <div className={`cmp-card ${side.right === true ? "is-right" : side.right === false ? "is-wrong" : ""}`}>
      <div className="cmp-card__head"><h3>{title}</h3><span className="muted small">{hint}</span></div>
      <div className="cmp-card__answer"><Answer side={side} big /></div>
      <div className="cmp-card__buttons" role="group" aria-label={`Your verdict for ${title}`}>
        <button type="button" className={`btn cmp-pick ${mark === true ? "is-right" : ""}`} aria-pressed={mark === true}
                disabled={busy || !done} onClick={() => onMark(mark === true ? null : true)}>
          Right <kbd>{keys[0]}</kbd>
        </button>
        <button type="button" className={`btn cmp-pick ${mark === false ? "is-wrong" : ""}`} aria-pressed={mark === false}
                disabled={busy || !done} onClick={() => onMark(mark === false ? null : false)}>
          Wrong <kbd>{keys[1]}</kbd>
        </button>
      </div>
    </div>
  );
}

const SOURCE = { ocr: "Taken from the OCR answer you marked right.", pre: "Taken from the preprocessing answer you marked right.", typed: "Typed by a person." };

function TruePlate({ folder, busy, onSave }) {
  const [code, setCode] = useState(folder.truth_code);
  const [number, setNumber] = useState(folder.truth);
  const [city, setCity] = useState(folder.truth_city);
  useEffect(() => { setCode(folder.truth_code); setNumber(folder.truth); setCity(folder.truth_city); },
            [folder.id, folder.truth, folder.truth_code, folder.truth_city]);
  const same = code === folder.truth_code && number === folder.truth && city === folder.truth_city;
  return (
    <form className="cmp-true" onSubmit={(e) => { e.preventDefault(); onSave({ plate: number, code, city }); }}>
      <h3>True plate</h3>
      <p className="muted small">{folder.truth ? SOURCE[folder.truth_source] ?? "" : "Filled by itself when you mark a side right. Type it only when both are wrong, or to correct it."}</p>
      <div className="cmp-true__fields">
        <label>Code<input className="cmp-true__code" value={code} autoComplete="off" onChange={(e) => setCode(e.target.value.toUpperCase())} /></label>
        <label>Number<input value={number} autoComplete="off" onChange={(e) => setNumber(e.target.value.toUpperCase())} /></label>
        <label>Country<input value={city} autoComplete="off" list="cmp-countries" onChange={(e) => setCity(e.target.value)} /></label>
        <button className="btn btn--primary" disabled={busy || !number || same}>Save plate</button>
        {folder.checked && <button type="button" className="btn btn--quiet" disabled={busy} onClick={() => onSave({ plate: "" })}>Clear check</button>}
      </div>
    </form>
  );
}

function FolderCheck({ folder, position, busy, onMark, onTruth, onStep }) {
  return (
    <section className="panel cmp-detail" aria-label={`Folder ${folder.name}`}>
      <div className="cmp-detail__head">
        <div>
          <h2>{folder.name}</h2>
          <p className="muted small">{folder.images.length} image{folder.images.length === 1 ? "" : "s"}, {folder.images_changed} changed by preprocessing · <Outcome value={folder.outcome} /></p>
        </div>
        <div className="cmp-detail__nav">
          <button type="button" className="btn btn--sm" disabled={!position.hasPrev} onClick={() => onStep(-1)}>Previous <kbd>↑</kbd></button>
          <span className="muted small">{position.index + 1} of {position.total}</span>
          <button type="button" className="btn btn--sm" disabled={!position.hasNext} onClick={() => onStep(1)}>Next <kbd>↓</kbd></button>
        </div>
      </div>

      <div className="cmp-cards">
        <AnswerCard title="OCR" hint="original image" side={folder.ocr} mark={folder.ocr_right} keys={["1", "2"]} busy={busy}
                    onMark={(v) => onMark({ ocr_right: v })} />
        <AnswerCard title="Preprocessing, then OCR" hint="changed image" side={folder.pre} mark={folder.pre_right} keys={["3", "4"]} busy={busy}
                    onMark={(v) => onMark({ pre_right: v })} />
      </div>

      <TruePlate folder={folder} busy={busy} onSave={onTruth} />

      <h3>Images</h3>
      <div className="cmp-images">
        {folder.images.map((i) => (
          <figure key={i.id} className={`cmp-image ${i.changed ? "is-changed" : ""}`}>
            <div className="cmp-image__pair">
              <div><span className="cmp-image__tag">Original</span>
                <AuthImage imageId={i.id} path={`/compare/images/${i.id}/file/`} alt={`${folder.name} ${i.file_name}, original`} /></div>
              {i.changed && (
                <div><span className="cmp-image__tag">After preprocessing</span>
                  <AuthImage imageId={`${i.id}-changed`} path={`/compare/images/${i.id}/file/?changed=1`} alt={`${folder.name} ${i.file_name}, after preprocessing`} /></div>
              )}
            </div>
            <figcaption>
              <div className="shot__name small">{i.file_name}</div>
              <div className="cmp-pair"><span className="muted small">OCR</span><Answer side={i.ocr} /></div>
              <div className="cmp-pair"><span className="muted small">After preprocessing</span><Answer side={i.pre} /></div>
            </figcaption>
          </figure>
        ))}
      </div>
    </section>
  );
}

// ---------------------------------------------------------------- the page
export default function Compare() {
  const [params, setParams] = useSearchParams();
  const view = params.get("view") === "results" ? "results" : "check";
  const show = LISTS.some((t) => t.key === params.get("show")) ? params.get("show") : "unchecked";
  const page = Number(params.get("page") ?? 1);
  const [search, setSearch] = useState(params.get("q") ?? "");
  const [selected, setSelected] = useState(null);       // id of the folder shown on the right
  const client = useQueryClient();

  function update(changes) {
    const next = new URLSearchParams(window.location.search);
    for (const [key, value] of Object.entries(changes)) value ? next.set(key, value) : next.delete(key);
    if (!("page" in changes) && !("view" in changes)) next.delete("page");
    setParams(next, { replace: true });
  }

  useEffect(() => {
    if (search === (params.get("q") ?? "")) return;
    const timer = setTimeout(() => update({ q: search }), 300);
    return () => clearTimeout(timer);
  }, [search]); // eslint-disable-line react-hooks/exhaustive-deps

  const query = new URLSearchParams({ show, page: String(page), ...(params.get("q") && { q: params.get("q") }) });
  const { data, isLoading, error } = useQuery({
    queryKey: ["compare", query.toString()],
    queryFn: () => api(`/compare/?${query}`),
    placeholderData: keepPreviousData,
    refetchInterval: 15000,
  });
  // body: {ocr_right} / {pre_right} (a verdict for one side) or {plate, code, city} (the typed true plate)
  const save = useMutation({
    mutationFn: ({ id, body }) => api(`/compare/folders/${id}/truth/`, { method: "POST", body }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["compare"] }),
  });

  const rows = data?.results ?? [];
  // A folder just checked leaves the "To check" list on the next load; keep showing it until you move on.
  const [kept, setKept] = useState(null);
  const index = rows.findIndex((f) => f.id === selected);
  const current = index >= 0 ? rows[index] : (kept && kept.id === selected ? kept : rows[0]);
  useEffect(() => { if (index >= 0) setKept(rows[index]); }, [index, rows]);
  const at = current ? Math.max(rows.findIndex((f) => f.id === current.id), 0) : 0;
  const pages = data ? Math.max(1, Math.ceil(data.count / data.page_size)) : 1;

  function step(by) {
    const next = rows[(rows.some((f) => f.id === current?.id) ? at : -1) + by] ?? (by > 0 ? rows[0] : null);
    if (next) setSelected(next.id);
  }

  // Keyboard: 1 / 2 = OCR right / wrong, 3 / 4 = preprocessing right / wrong, arrows = other folder.
  useEffect(() => {
    if (view !== "check") return undefined;
    function onKey(e) {
      if (!current || save.isPending || e.ctrlKey || e.metaKey || e.altKey) return;
      if (["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName)) return;
      const mark = { 1: ["ocr", true], 2: ["ocr", false], 3: ["pre", true], 4: ["pre", false] }[e.key];
      if (mark && current[mark[0]].state === "done") {
        const key = `${mark[0]}_right`;
        save.mutate({ id: current.id, body: { [key]: current[key] === mark[1] ? null : mark[1] } });
      } else if (e.key === "ArrowDown") { e.preventDefault(); step(1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); step(-1); }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const s = data?.summary;
  const cities = [...new Set(rows.flatMap((f) => [f.ocr.city, f.pre.city, f.truth_city]).filter(Boolean))];

  return (
    <div className="cmp">
      <h1>OCR against preprocessing</h1>
      <p className="muted">Beside OCR, every image goes to the preprocessing process. A changed image is read by OCR once more, and the two answers are compared here. An image that was not changed gets no second OCR call and is left out.</p>

      {error && <p className="error">{error.message}</p>}
      {save.error && <p className="error">{save.error.message}</p>}
      {s && !s.enabled && <p className="cmp-note">Compare mode is off, so no new image is sent to preprocessing. Switch it on in <code>config/settings.yaml</code> (<code>compare.enabled</code>) and run <code>make compare-up</code>.</p>}
      {s && s.enabled && s.mock && <p className="cmp-note">Preprocessing is a <b>stand-in</b> (mock) for now: it changes about half of the images with simple steps (more contrast, sharper). The second OCR answers are real, but they judge the stand-in, not your real preprocessing.</p>}

      {s && s.enabled && s.ocr_mock && <p className="cmp-note">The <b>second OCR answers are pretend answers</b> (<code>compare.preprocess.ocr_mock</code> is on). They test the flow only: do not judge preprocessing from them.</p>}
      <div className="cmp-views" role="tablist" aria-label="View">
        <button type="button" role="tab" aria-selected={view === "check"} className={view === "check" ? "is-on" : ""} onClick={() => update({ view: "" })}>
          Check folders{s ? ` · ${n(s.folders - s.folders_checked)} to do` : ""}
        </button>
        <button type="button" role="tab" aria-selected={view === "results"} className={view === "results" ? "is-on" : ""} onClick={() => update({ view: "results" })}>
          Results{s ? ` · ${n(s.folders_checked)} checked` : ""}
        </button>
      </div>

      {isLoading && <p className="muted">Loading…</p>}
      {s && view === "results" && <Results s={s} />}

      {data && view === "check" && (
        <div className="cmp-work">
          <section className="panel cmp-list" aria-label="Folders">
            <label className="sr-only" htmlFor="cmp-show">Which folders</label>
            <select id="cmp-show" value={show} onChange={(e) => update({ show: e.target.value === "unchecked" ? "" : e.target.value })}>
              {LISTS.map((t) => <option key={t.key} value={t.key}>{t.label} ({n(data.counts[t.key])})</option>)}
            </select>
            <label className="sr-only" htmlFor="cmp-q">Search</label>
            <input id="cmp-q" type="search" placeholder="Plate or folder name" value={search} onChange={(e) => setSearch(e.target.value)} />
            {rows.length === 0 ? (
              <p className="muted small cmp-list__empty">{data.counts.all === 0 ? "No image has been through preprocessing yet. Start the worker with make compare-up."
                : show === "unchecked" ? "Nothing left to check in this list." : "No folder in this list."}</p>
            ) : (
              <ul>
                {rows.map((f) => (
                  <li key={f.id}>
                    <button type="button" className={current?.id === f.id ? "is-on" : ""} aria-current={current?.id === f.id} onClick={() => setSelected(f.id)}>
                      <span className="cmp-list__name">{f.name}</span>
                      <span className="cmp-list__plates">
                        <span>{f.ocr.plate || "no plate"}</span><span aria-hidden="true">→</span>
                        <span className={f.same === false ? "is-diff" : ""}>{f.pre.state === "done" ? (f.pre.plate || "no plate") : f.pre.state === "same" ? "not changed" : "waiting"}</span>
                      </span>
                      <Outcome value={f.outcome} />
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {pages > 1 && (
              <nav className="cmp-list__pager" aria-label="Pages">
                <button className="btn btn--sm" disabled={data.page <= 1} onClick={() => update({ page: String(data.page - 1) })}>Previous</button>
                <span className="muted small">Page {data.page} of {pages}</span>
                <button className="btn btn--sm" disabled={data.page >= pages} onClick={() => update({ page: String(data.page + 1) })}>Next</button>
              </nav>
            )}
          </section>

          {current ? (
            <FolderCheck folder={current} busy={save.isPending}
                         position={{ index: at, total: rows.length, hasPrev: at > 0, hasNext: at < rows.length - 1 }}
                         onMark={(body) => save.mutate({ id: current.id, body })}
                         onTruth={(body) => save.mutate({ id: current.id, body })}
                         onStep={step} />
          ) : (
            <section className="panel cmp-detail"><p className="muted">Pick a folder on the left.</p></section>
          )}
          <datalist id="cmp-countries">{cities.map((c) => <option key={c} value={c} />)}</datalist>
        </div>
      )}
    </div>
  );
}
