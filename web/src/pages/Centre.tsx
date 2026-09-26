// Centre page ("/centres/:id"): photos, today's status, address, the centre's stalls
// (ranked and sortable), and this year's scheduled closures.
//
// Endpoint: GET /api/centres/:id?sort=. Sorting is done by the server: clicking a column
// header (SortTh) changes ?sort= in the URL, which refetches.
import { Link, useParams, useSearchParams } from "react-router-dom";
import * as api from "../api";
import { Hero, Loaded, SortTh, Stars, Thumb, fmtDay, useLoad, useTitle } from "../ui";

/** One hawker centre and its stalls. */
export default function Centre() {
  const { id = "" } = useParams();
  const [params] = useSearchParams();
  const sortParam = params.get("sort") ?? undefined; // undefined lets the server use its default ("rank")
  const state = useLoad(() => api.getCentre(id, sortParam), [id, sortParam]);
  useTitle(state.data?.centre.name);

  return (
    <Loaded state={state}>
      {({ centre, status, photos, closures, stalls, sort }) => (
        <>
          {/* First photo is the large hero; the rest become a thumbnail strip. */}
          {photos[0] && <Hero photo={photos[0]} alt={centre.name} />}
          {photos.length > 1 && (
            <div className="gallery">
              {photos.slice(1).map((ph, i) => (
                <a key={i} href={ph.source || ph.url} target="_blank" rel="noreferrer">
                  <img src={ph.thumb || ph.url} alt={ph.caption || `${centre.name}, photo ${i + 2}`} loading="lazy" />
                </a>
              ))}
            </div>
          )}
          <p className="kicker">hawker centre</p>
          <h1>{centre.name}</h1>
          <div className="signals">
            <div className={`signal${status.status === "open" ? " ink" : ""}`}><b>{status.status}</b><span>today</span></div>
            <div className="signal"><b>{status.active_stalls}</b><span>stalls open</span></div>
            <div className="signal"><b>{centre.no_of_market_stalls}</b><span>market stalls</span></div>
            <div className="signal"><b>{status.next_closure_on ? fmtDay(status.next_closure_on) : "–"}</b><span>next closure</span></div>
          </div>
          <p>
            {centre.address_myenv}
            {centre.maps_url && <> · <a href={centre.maps_url} target="_blank" rel="noreferrer">open in Google Maps</a></>}
            {centre.built && ` · built ${centre.built}`}
            {` · ${centre.is_sheltered ? "sheltered" : "open air"}`}
          </p>
          {status.status === "closed" && (
            <p className="closed">closed{status.reason && ` for ${status.reason}`}{status.ends_on && ` until ${fmtDay(status.ends_on)}`}</p>
          )}
          {centre.description && <p className="lede">{centre.description}</p>}

          <h2>Stalls</h2>
          <table>
            <thead>
              <tr>
                <th>#</th><th><span className="sr">photo</span></th><SortTh label="Stall" k="name" current={sort} /><th>Cuisine</th>
                <SortTh label="Grade" k="grade" current={sort} /><SortTh label="Rating" k="rating" current={sort} /><SortTh label="Reviews" k="reviews" current={sort} />
              </tr>
            </thead>
            <tbody>
              {stalls.map((r) => (
                <tr key={r.stall_id}>
                  <td>{r.rank_in_centre}</td>
                  <Thumb photo={r.photo} name={r.stall_name} />
                  <td><Link to={`/stalls/${r.stall_id}`}>{r.stall_name}</Link></td>
                  <td>{r.cuisine_name ?? ""}</td>
                  <td>{r.hygiene_grade ?? "–"}</td>
                  <td><Stars mean={r.raw_mean} /></td>
                  <td>{r.review_count}</td>
                </tr>
              ))}
              {!stalls.length && <tr><td colSpan={7}>No stalls listed yet.</td></tr>}
            </tbody>
          </table>
          <p className="muted"><small># is the stall's rank within this centre (rating weighted by number of reviews) · click a column to sort</small></p>

          <h2>Closures this year</h2>
          <table>
            <thead><tr><th>From</th><th>Reopens</th><th>Reason</th><th>Remarks</th></tr></thead>
            <tbody>
              {closures.map((c, i) => (
                <tr key={i}><td>{fmtDay(c.starts_on)}</td><td>{fmtDay(c.ends_on)}</td><td>{c.reason}</td><td>{c.remarks ?? ""}</td></tr>
              ))}
              {!closures.length && <tr><td colSpan={4}>No closures scheduled.</td></tr>}
            </tbody>
          </table>
        </>
      )}
    </Loaded>
  );
}
