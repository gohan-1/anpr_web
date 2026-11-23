import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api.js";
import { SCENARIOS } from "../constants.js";
import AuthImage from "../components/AuthImage.jsx";
import Plate from "../components/Plate.jsx";
import RouteBadge from "../components/RouteBadge.jsx";

// Two modes, one screen:
//   /review       -> the next folder waiting in the queue
//   /folders/:id  -> one specific folder (opened from the Folders page)
export default function Review() {
  const { id } = useParams();
  const mode = id ? "single" : "queue";
  const queryClient = useQueryClient();
  const [plate, setPlate] = useState("");
  const [flash, setFlash] = useState("");
  const [error, setError] = useState("");

  const queryKey = mode === "queue" ? ["review-next"] : ["folder", id];
  const { data: folder, isLoading, error: loadError } = useQuery({
    queryKey,
    queryFn: () => api(mode === "queue" ? "/review/next/" : `/folders/${id}/`),
  });

  // Clear the typed plate and any error when a different folder appears.
  useEffect(() => { setPlate(""); setError(""); }, [folder?.id]);

  const review = useMutation({
    mutationFn: ({ action, plate: value = "" }) =>
      api(`/folders/${folder.id}/review/`, { method: "POST", body: { action, plate: value } }),
    onSuccess: (result) => {
      setFlash(result.message);
      setError("");
      // Tell React Query which cached data is now out of date, so it refetches.
      queryClient.invalidateQueries({ queryKey: ["stats"] });
      queryClient.invalidateQueries({ queryKey: ["folders"] });
      queryClient.invalidateQueries({ queryKey: ["me"] });
      if (mode === "queue") queryClient.invalidateQueries({ queryKey: ["review-next"] });
      else queryClient.setQueryData(["folder", id], result.folder);
    },
    onError: (err) => { setError(err.message); setFlash(""); },
  });

  // Keyboard shortcuts for fast reviewing: A = approve, N = no readable plate.
  useEffect(() => {
    function onKey(e) {
      if (!folder || review.isPending || e.target.closest("input, textarea, select")) return;
      if (e.key === "a" && folder.final_plate) review.mutate({ action: "approve" });
      if (e.key === "n") review.mutate({ action: "reject" });
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [folder, review]);

  if (isLoading) return <p className="muted">Loading…</p>;
  if (loadError) return <p className="error">{loadError.message}</p>;

  if (!folder) {
    return (
      <>
        {flash && <p className="notice" role="status">{flash}</p>}
        <div className="empty">
          <h1>Review queue is clear</h1>
          <p>Every folder the pipeline was unsure about has been checked.</p>
          <Link className="btn" to="/folders">Browse all folders</Link>
        </div>
      </>
    );
  }

  const shownPlate = folder.reviewed_plate || folder.final_plate;
  const candidates = Object.entries(folder.candidates ?? {})
    .map(([value, info]) => ({ value, ...info }))
    .sort((a, b) => (b.final_score ?? 0) - (a.final_score ?? 0));
  const busy = review.isPending;

  return (
    <div className="review">
      {flash && <p className="notice" role="status">{flash}</p>}

      <div className="review__head">
        <div className="review__title">
          <p className="crumbs">
            {mode === "queue" ? `Review queue: ${folder.queue_left} left` : <Link to="/folders">Folders</Link>}
          </p>
          <h1>{folder.name}</h1>
          <p className="reason">
            <RouteBadge route={folder.route} />{" "}
            {folder.scenario && <strong title={SCENARIOS[folder.scenario]}>{folder.scenario}</strong>} {folder.reason}
          </p>
        </div>
        <div className="review__plate">
          <Plate value={shownPlate} />
          <span className="muted small">
            {folder.reviewed_by
              ? `Checked by ${folder.reviewed_by}, ${new Date(folder.reviewed_at).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}`
              : folder.final_score != null && `Pipeline score ${folder.final_score.toFixed(3)}`}
          </span>
        </div>
      </div>

      {error && <p className="error" role="alert">{error}</p>}

      <div className="actions">
        <div className="actions__main">
          {folder.final_plate && (
            <button className="btn btn--primary" disabled={busy} onClick={() => review.mutate({ action: "approve" })}>
              Approve {folder.final_plate}
            </button>
          )}
          <button className="btn" disabled={busy} onClick={() => review.mutate({ action: "reject" })}>
            No readable plate
          </button>
        </div>
        <form className="correct" onSubmit={(e) => { e.preventDefault(); review.mutate({ action: "correct", plate }); }}>
          <label htmlFor="plate-input">Correct plate</label>
          <div className="correct__row">
            <input id="plate-input" value={plate} onChange={(e) => setPlate(e.target.value)}
              autoComplete="off" spellCheck="false" placeholder="MH12AB1234" />
            <button className="btn" disabled={busy || !plate.trim()}>Save plate</button>
          </div>
        </form>
      </div>
      <p className="muted small shortcuts">Shortcuts: <kbd>A</kbd> approve, <kbd>N</kbd> no readable plate.</p>

      {candidates.length > 1 && (
        <section className="block">
          <h2>Plates read in this folder</h2>
          <p className="muted small">Pick one to save it as the correct plate.</p>
          <ul className="candidates">
            {candidates.map((c) => (
              <li key={c.value}>
                <button className="candidate" disabled={busy} onClick={() => review.mutate({ action: "correct", plate: c.value })}>
                  <Plate value={c.value} size="sm" />
                  <span className="small">Score {c.final_score?.toFixed(3)}, read in {c.count} image{c.count === 1 ? "" : "s"}</span>
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <CameraJson file={folder.camera_json_file} data={folder.camera_json} />

      <section className="block">
        <h2>Images in this folder</h2>
        <div className="shots">
          {folder.images.map((img) => <ImageCard key={img.id} img={img} best={img.id === folder.best_image} minQuality={folder.min_quality} />)}
        </div>
      </section>
    </div>
  );
}

// The .json file the camera system put in the folder: its own reading of the plate.
// Shown as-is: the plate fields first, then every other simple value, then the whole file.
function CameraJson({ file, data }) {
  if (!file) return null;
  const root = data?.correction && typeof data.correction === "object" ? data.correction : data;
  const simple = (obj) => Object.entries(obj ?? {}).filter(([, v]) => v === null || typeof v !== "object");
  const anpr = root?.anpr && typeof root.anpr === "object" ? root.anpr : null;
  const show = (v) => (v === null || v === "" ? "–" : String(v));
  const label = (k) => k.replace(/_/g, " ");
  return (
    <section className="block">
      <h2>Camera reading</h2>
      <p className="muted small">From <code>{file}</code>, the file the camera system put in this folder.</p>
      {data == null ? <p className="error small">This file is not valid JSON, so it could not be stored.</p> : (
        <div className="camjson">
          {anpr && (
            <>
              <div className="camjson__plate">
                <Plate value={[anpr.category, anpr.text].filter(Boolean).join(" ")} size="sm" />
                <span className="small">{[anpr.country, anpr.message].filter(Boolean).join(" · ")}</span>
              </div>
              <dl className="camjson__grid">
                {simple(anpr).map(([k, v]) => <div key={k}><dt>{label(k)}</dt><dd>{show(v)}</dd></div>)}
              </dl>
            </>
          )}
          <dl className="camjson__grid">
            {simple(root).map(([k, v]) => <div key={k}><dt>{label(k)}</dt><dd>{show(v)}</dd></div>)}
          </dl>
          <details>
            <summary>Whole file</summary>
            <pre>{JSON.stringify(data, null, 2)}</pre>
          </details>
        </div>
      )}
    </section>
  );
}

// What the OCR API answered for one image, as-is: each plate it found, then the answer's
// own values, then the whole response. Empty values and box coordinates are only in "Whole response".
function ApiResponse({ data }) {
  if (!data || typeof data !== "object" || Object.keys(data).length === 0) return null;
  const isBox = (k) => /^[xy][1-4]$/.test(k);
  const simple = (obj) => Object.entries(obj ?? {})
    .filter(([k, v]) => v !== null && v !== "" && typeof v !== "object" && !isBox(k));
  const label = (k) => k.replace(/_/g, " ");
  const plates = Array.isArray(data.plate_) ? data.plate_ : [];
  return (
    <div className="apires">
      <p className="apires__title">OCR API response</p>
      {Array.isArray(data.plate_) && plates.length === 0 && <p className="muted small">The API found no plate in this image.</p>}
      {plates.map((p, i) => (
        <div key={i} className="apires__plate">
          <div className="camjson__plate">
            <Plate value={[p.category, p.text].filter(Boolean).join(" ")} size="sm" />
            {p.cityName && <span className="small">{p.cityName}</span>}
          </div>
          <dl className="apires__grid">
            {simple(p).map(([k, v]) => <div key={k}><dt>{label(k)}</dt><dd>{String(v)}</dd></div>)}
          </dl>
        </div>
      ))}
      <dl className="apires__grid">
        {simple(data).map(([k, v]) => <div key={k}><dt>{label(k)}</dt><dd>{String(v)}</dd></div>)}
      </dl>
      <details>
        <summary>Whole response</summary>
        <pre>{JSON.stringify(data, null, 2)}</pre>
      </details>
    </div>
  );
}

function ImageCard({ img, best, minQuality }) {
  const muted = img.is_duplicate || img.is_corrupt;
  const pct = (v) => (v == null ? "–" : `${Math.round(v * 100)}%`);
  return (
    <figure className={`shot${best ? " shot--best" : ""}${muted ? " shot--muted" : ""}`}>
      {img.is_corrupt ? <div className="shot__ph shot__ph--bad">This file can’t be opened</div>
                      : <AuthImage imageId={img.id} alt={img.file_name} />}
      <figcaption>
        <div className="shot__top">
          <span className="shot__name">{img.file_name}</span>
          {best && <span className="tag tag--best">Used for decision</span>}
          {img.is_duplicate && <span className="tag">Duplicate</span>}
          {img.is_corrupt && <span className="tag tag--bad">Corrupt</span>}
        </div>
        {!muted && (
          <dl className="stats">
            <div className="stats__plate"><dt>Plate read</dt><dd>{img.plate || "None"}</dd></div>
            <div><dt>Confidence</dt><dd>{pct(img.confidence)}</dd></div>
            <div><dt>Quality</dt><dd className={img.quality != null && img.quality < minQuality ? "low" : ""}>{pct(img.quality)}</dd></div>
            <div><dt>Score</dt><dd>{img.final_score?.toFixed(3) ?? "–"}</dd></div>
          </dl>
        )}
        {img.api_error && <p className="error small">Plate service error: {img.api_error.slice(0, 140)}</p>}
        <ApiResponse data={img.api_response} />
      </figcaption>
    </figure>
  );
}
