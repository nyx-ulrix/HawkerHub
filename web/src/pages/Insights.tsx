// Insights ("/insights" and "/insights/:section"): read-only reports built from database
// queries, answering "does the crowd taste what the inspector sees?".
//
//   hygiene  GET /api/insights/hygiene   ratings per NEA grade (view v_hygiene_vs_sentiment)
//   top      GET /api/insights/top       top 20 from the precomputed table mv_stall_scores;
//                                        admins rebuild it with POST /api/insights/refresh
//   centres  GET /api/insights/centres   best stall in each centre (RANK() window function)
//   weather  GET /api/insights/weather   hourly NEA rainfall for one day (MongoDB aggregation)
import { Link, useParams } from "react-router-dom";
import * as api from "../api";
import { Loaded, NotFound, Stars, Thumb, fmtDateTime, fmtDay, useApp, useLoad, useTitle } from "../ui";

const Back = () => <p><Link to="/insights">← all insights</Link></p>;

/** Picks the report from the :section part of the URL; no section = the index; unknown = 404. */
export default function Insights() {
  const { section } = useParams();
  const body = !section ? <Index /> : section === "hygiene" ? <Hygiene /> : section === "top" ? <Top />
    : section === "centres" ? <BestPerCentre /> : section === "weather" ? <Weather /> : null;
  if (!body) return <NotFound />;
  return (
    <>
      <p className="kicker">insights</p>
      {body}
      {section && <Back />}
    </>
  );
}

/** Menu of the four reports. Loads the weather report only to show its date on the card. */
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

/** Per grade: number of stalls and ratings, mean and median rating, mean demerit points. */
function Hygiene() {
  useTitle("hygiene vs taste");
  const state = useLoad(api.getHygiene, []);
  return (
    <>
      <h1>Hygiene vs taste</h1>
      <p className="lede">stalls with a better NEA grade also get better ratings — the gap between A and D is about a full star.</p>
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

/**
 * Leaderboard. The list is a snapshot taken at `refreshed_at`, not live, so new reviews
 * only appear after a refresh. Admins get a button that rebuilds it and then reloads the list.
 */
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

/** The top-ranked stall of each hawker centre. */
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
            <thead><tr><th>Stall</th><th>Centre</th><th>Grade</th><th>Rating</th><th>Reviews</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.stall_id}>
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

/** Rainfall per hour for the one sample day in the loaded weather data. */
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
