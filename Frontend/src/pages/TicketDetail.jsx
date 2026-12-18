import { Link, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api.js";
import AuthImage from "../components/AuthImage.jsx";
import { PlateCell, TypeChip, typeOf, when } from "../components/TicketParts.jsx";

// One ticket: the plate each reader gave, what happened in order, and every image with what OCR read on it.
function Read({ title, hint, plate, empty }) {
  return (
    <div className="tk-read">
      <span className="tk-read__title">{title}</span>
      <div className="tk-read__plate"><PlateCell plate={plate} size="lg" empty={empty} /></div>
      <span className="muted small">{hint}</span>
    </div>
  );
}

export default function TicketDetail() {
  const { type, id } = useParams();
  const { data, isLoading, error } = useQuery({ queryKey: ["ticket", id], queryFn: () => api(`/tickets/folder/${id}/`) });
  const back = typeOf(type);

  if (isLoading) return <p className="muted">Loading…</p>;
  if (error) return <><p className="error">{error.message}</p><Link className="btn" to="/tickets">All ticket types</Link></>;
  const person = [...data.manual].reverse().find((m) => m.action);
  const best = data.images.reduce((top, i) => ((i.plate.confidence ?? -1) > (top?.plate.confidence ?? -1) ? i : top), null);

  return (
    <div className="tk">
      <p className="tk-crumb"><Link to="/tickets">Tickets</Link> / {back ? <Link to={`/tickets/${type}`}>{back.label}</Link> : "Ticket"} / {data.name}</p>
      <h1 className="tk-name">{data.name}</h1>
      <p className="tk-tags">
        {data.types.map((t) => <Link key={t} to={`/tickets/${t}`}><TypeChip type={t} /></Link>)}
        <span className="chip">Now: {data.stage_label}</span>
        <span className="chip">{data.accuracy} accuracy</span>
        <span className="chip">{data.images.length} images</span>
      </p>

      <section className="panel">
        <h2>Where it was taken</h2>
        {data.site.location || data.site.entrance || data.site.camera_ip ? (
          <dl className="tk-facts tk-facts--row">
            <div><dt>Location</dt><dd>{data.site.location || "–"}{data.site.location_id && <span className="muted small"> (id {data.site.location_id})</span>}</dd></div>
            <div><dt>Gate / area</dt><dd>{data.site.entrance || "–"}{data.site.access_point_id && <span className="muted small"> (access point {data.site.access_point_id})</span>}</dd></div>
            <div><dt>Gate type</dt><dd>{data.site.gate ? (data.site.gate === "exit" ? "Exit" : "Entry") : "–"}</dd></div>
            <div><dt>Camera</dt><dd>{data.site.camera_ip || "–"}</dd></div>
            <div><dt>Event time (camera)</dt><dd>{data.site.event_time || "–"}</dd></div>
          </dl>
        ) : <p className="muted">The folder's .json file does not say where it was taken.</p>}
      </section>

      <section className="panel">
        <h2>Who read what</h2>
        <div className="tk-reads">
          <Read title="Site camera" plate={data.site.camera_plate?.number ? data.site.camera_plate : null}
                empty={data.site.camera_plate?.message ? "No plate" : "Not in the .json"}
                hint={data.site.camera_plate?.message ? `message: ${data.site.camera_plate.message}` : "the camera's own read, before our OCR"} />
          <Read title="OCR" plate={data.ocr} empty="No plate found" hint={data.reason || "the best read of all images"} />
          <Read title="LLM" plate={data.llm} empty={data.llm_calls.length ? "No plate" : "Not asked"}
                hint={data.llm_calls.length ? `${data.llm_calls.length} request${data.llm_calls.length === 1 ? "" : "s"}` : "OCR did not send it to the LLM"} />
          <Read title="Person" plate={person?.plate} empty={data.manual.length ? (person ? person.action_label : "Not decided yet") : "Not needed"}
                hint={person ? `${person.action_label} by ${person.entered_by || "unknown"}` : data.manual.length ? "waiting in manual review" : "never came to manual review"} />
          <Read title="Trip" plate={data.trip?.plate} empty="No trip"
                hint={data.trip ? `${data.trip.source_label}${data.trip.sent_at ? ", sent" : ", not sent yet"}` : "no trip was made"} />
        </div>
        {data.error && <p className="error small">Failed in {data.failed_in || "a stage"}: {data.error}</p>}
      </section>

      <div className="tk-two">
        <section className="panel">
          <h2>What happened</h2>
          <ol className="tk-timeline">
            {data.timeline.map((e, i) => (
              <li key={i}><span className="tk-timeline__when">{when(e.at)}</span><span className="tk-timeline__what">{e.what}</span>
                {e.note && <span className="muted small">{e.note}</span>}</li>
            ))}
          </ol>
        </section>

        <section className="panel">
          <h2>Details</h2>
          <dl className="tk-facts">
            <div><dt>Folder</dt><dd className="small">{data.path}</dd></div>
            <div><dt>Came from</dt><dd>{data.source || "–"}</dd></div>
            <div><dt>OCR sent it to</dt><dd>{data.route ? <TypeChip type={data.route} /> : "not decided yet"}</dd></div>
            <div><dt>Why</dt><dd className="small">{data.reason || "–"}</dd></div>
            <div><dt>Direction</dt><dd>{data.direction
              ? <>{data.direction} at an {data.is_exit ? "exit" : "entry"} gate{" "}
                  {data.wrong_direction ? <span className="chip chip--failed">Wrong direction</span> : <span className="chip chip--done">Right</span>}</>
              : <span className="muted">Not in the camera file, not checked</span>}</dd></div>
            {data.wrong_direction && <div><dt>Right at this gate</dt><dd className="small">{data.wrong_direction.expected}</dd></div>}
          </dl>
          {data.llm_calls.length > 0 && (
            <>
              <h3>LLM requests</h3>
              <table className="table">
                <thead><tr><th>Asked</th><th>Answer</th><th>Model</th></tr></thead>
                <tbody>
                  {data.llm_calls.map((c) => (
                    <tr key={c.request_id}><td className="small">{when(c.asked_at)}</td>
                      <td>{!c.answered_at ? <span className="muted">No answer yet</span> : c.ok ? <PlateCell plate={c.plate} /> : <span className="chip chip--failed" title={c.error}>Failed</span>}</td>
                      <td className="small">{c.model || "–"}</td></tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </section>
      </div>

      <section className="panel">
        <h2>Images</h2>
        <p className="muted small">Each image with what OCR read on it. The folder's plate is the most confident read.</p>
        <div className="shots">
          {data.images.map((i) => (
            <figure key={i.id} className={`shot ${best && i.id === best.id && i.plate.number ? "shot--best" : ""} ${i.duplicate ? "shot--muted" : ""}`}>
              <AuthImage imageId={i.id} path={`/tickets/images/${i.id}/file/`} alt={`${data.name} ${i.file_name}`} />
              <figcaption>
                <div className="shot__top"><span className="shot__name small">{i.file_name}</span>
                  {best && i.id === best.id && i.plate.number && <span className="chip chip--done">Best read</span>}
                  {i.duplicate && <span className="chip">Duplicate, skipped</span>}
                  {i.stage === "failed" && <span className="chip chip--failed" title={i.error}>Failed</span>}</div>
                <PlateCell plate={i.plate} empty={i.duplicate ? "Not read" : "No plate found"} />
                {i.seconds != null && <div className="muted small">{i.seconds} s{i.read_by ? ` · ${i.read_by}` : ""}</div>}
              </figcaption>
            </figure>
          ))}
        </div>
      </section>
    </div>
  );
}
