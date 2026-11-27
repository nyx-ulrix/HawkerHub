// Insights ("/insights" and "/insights/:section"): read-only reports.
import { Link, useParams } from "react-router-dom";
import * as api from "../api";
import { Loaded, NotFound, Stars, Thumb, fmtDateTime, fmtDay, useApp, useLoad, useTitle } from "../ui";

/** Report by :section; none = the index, unknown = 404. */
// One route with a :section param instead of five routes, so the shared header and back link live in
// one place. Each report loads its own data only when it is shown.
export default function Insights() {
  const { section } = useParams();
  const body = !section ? <Index /> : section === "hygiene" ? <Hygiene /> : section === "top" ? <Top />
    : section === "centres" ? <BestPerCentre /> : section === "weather" ? <Weather /> : null;
  if (!body) return <NotFound />;
  return (
    <>
      <p className="kicker">insights</p>
      {body}
      {section && <p><Link to="/insights">← all insights</Link></p>}
    </>
  );
}

/** Menu of the reports; loads the weather report only for its date. */
function Index() {
  useTitle("insights");
  const weather = useLoad(api.getWeather, []);
  return (
    <>
      <h1>Insights</h1>
      <p className="lede">the question behind hawkerhub: <em>does the crowd taste what the inspector sees?</em></p>
      <div className="grid">
        <Link className="cardlink" to="/insights/hygiene"><b>Hygiene vs taste</b>Average rating for every NEA grade, A to D.</Link>
        <Link className="cardlink" to="/insights/top"><b>Top rated stalls</b>The twenty best-rated stalls across Singapore.</Link>
        <Link className="cardlink" to="/insights/centres"><b>Best stall per centre</b>The number one stall in each hawker centre.</Link>
        <Link className="cardlink" to="/insights/weather">
          <b>Rain, hour by hour</b>NEA rainfall across Singapore{weather.data ? ` on ${fmtDay(weather.data.day)}` : ""}.
        </Link>
      </div>
    </>
  );
}

/** Average rating by NEA hygiene grade (SQL view). */
function Hygiene() {
  useTitle("hygiene vs taste");
  const state = useLoad(api.getHygiene, []);
  return (
    <>
      <h1>Hygiene vs taste</h1>
      <p className="lede">stalls with a better NEA grade also get better ratings — the gap between A and D is about a full star.</p>
      <p className="muted">note: the stall grades and ratings are generated, with a grade effect built in, so this page shows the query recovering a known effect rather than a real-world finding.</p>
      <Loaded state={state}>
        {({ rows }) => (
          <table>
            <thead><tr><th>Grade</th><th>Stalls</th><th>Ratings</th><th>Average rating</th><th>Typical rating</th><th>Avg demerit points</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.hygiene_grade}>
                  <td><strong>{r.hygiene_grade}</strong></td><td>{r.stalls}</td><td>{r.ratings}</td>
                  <td><Stars mean={r.mean_score} /></td>
                  <td>{r.median_score !== null ? `${r.median_score}★` : "–"}</td>
                  <td>{r.mean_demerits !== null ? Number(r.mean_demerits).toFixed(1) : "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Loaded>
    </>
  );
}

/** Leaderboard snapshot from `refreshed_at`; admins can rebuild it. */
// The leaderboard reads mv_stall_scores, a table that stands in for a materialised view (MariaDB has
// none). It is a snapshot: new reviews don't move it until sp_refresh_stall_scores runs again, which
// is why the page shows refreshed_at. The refresh button is shown to admins only, and the endpoint
// itself is admin-only.
function Top() {
  useTitle("top rated stalls");
  const { user, run } = useApp();
  const state = useLoad(api.getTop, []);
  const refresh = async () => {
    if (await run(api.refreshTop, "Leaderboard refreshed.")) state.reload();
  };
  return (
    <>
      <h1>Top rated stalls</h1>
      <p className="lede">ranked by rating weighted by number of reviews, so one five-star review cannot beat a hundred.</p>
      <Loaded state={state}>
        {({ refreshed_at, rows }) => (
          <>
            <p className="muted">
              {refreshed_at && <small>updated {fmtDateTime(refreshed_at)} </small>}
              {user?.role === "admin" && <button type="button" onClick={refresh}>refresh leaderboard</button>}
            </p>
            <table>
              <thead><tr><th>#</th><th><span className="sr">photo</span></th><th>Stall</th><th>Centre</th><th>Rating</th><th>Reviews</th></tr></thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={r.stall_id}>
                    <td>{r.rank ?? i + 1}</td>
                    <Thumb photo={r.photo} name={r.stall_name} />
                    <td><Link to={`/stalls/${r.stall_id}`}>{r.stall_name}</Link></td>
                    <td><Link to={`/centres/${r.centre_id}`}>{r.centre_name}</Link></td>
                    <td><Stars mean={r.raw_mean} /></td>
                    <td>{r.review_count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </Loaded>
    </>
  );
}

/** Top-rated stall in each centre (window-function view). */
function BestPerCentre() {
  useTitle("best stall per centre");
  const state = useLoad(api.getBestPerCentre, []);
  return (
    <>
      <h1>Best stall per centre</h1>
      <p className="lede">the number one stall in each hawker centre, by the people who queue there.</p>
      <Loaded state={state}>
        {({ rows }) => (
          <table>
            <thead><tr><th><span className="sr">photo</span></th><th>Stall</th><th>Centre</th><th>Grade</th><th>Rating</th><th>Reviews</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.stall_id}>
                  <Thumb photo={r.photo} name={r.stall_name} />
                  <td><Link to={`/stalls/${r.stall_id}`}>{r.stall_name}</Link></td>
                  <td><Link to={`/centres/${r.centre_id}`}>{r.centre_name}</Link></td>
                  <td>{r.hygiene_grade ?? "–"}</td>
                  <td><Stars mean={r.raw_mean} /></td>
                  <td>{r.review_count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Loaded>
    </>
  );
}

/** Latest day's rainfall by hour (MongoDB time-series pipeline). */
function Weather() {
  useTitle("rain, hour by hour");
  const state = useLoad(api.getWeather, []);
  return (
    <>
      <h1>Rain, hour by hour</h1>
      <Loaded state={state}>
        {({ day, rows }) => (
          <>
            <p className="lede">{fmtDay(day)} — total rainfall across NEA's stations. rainy lunch hours are quiet hours at open-air centres.</p>
            <table>
              <thead><tr><th>Hour</th><th>Rain (mm)</th><th>Stations reporting</th></tr></thead>
              <tbody>
                {rows.map((r) => <tr key={r.hour}><td>{r.hour}</td><td>{r.rain_mm}</td><td>{r.stations}</td></tr>)}
                {!rows.length && <tr><td colSpan={3}>No readings for that day.</td></tr>}
              </tbody>
            </table>
          </>
        )}
      </Loaded>
    </>
  );
}
