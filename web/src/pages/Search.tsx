// Search page ("/search?q="): stall names, dishes and review text. The term lives in the URL.
import { useEffect, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import * as api from "../api";
import { Loaded, Thumb, fmtDay, scoreStars, useLoad, useTitle } from "../ui";

/** Full-text search over stalls (MariaDB FULLTEXT) and reviews (MongoDB $text). */
export default function Search() {
  useTitle("search");
  const [params, setParams] = useSearchParams();
  const q = params.get("q")?.trim() ?? "";
  // The search term lives in the URL (?q=) so results survive a refresh and can be shared; `text` is
  // only the input box. The effect keeps the box in step when the user goes back or forward.
  const [text, setText] = useState(q); // typed text; `q` is what was searched
  useEffect(() => { setText(q); }, [q]);
  // One request answers all three lists: the server runs the MariaDB FULLTEXT queries and the MongoDB
  // $text query and returns them together. An empty term skips the request.
  const state = useLoad(() => (q ? api.search(q) : Promise.resolve(null)), [q]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (text.trim()) setParams({ q: text.trim() });
  };

  return (
    <>
      <p className="kicker">search</p>
      <h1>Stalls, dishes and reviews</h1>
      <form className="search" role="search" onSubmit={submit}>
        <label>Search <input value={text} onChange={(e) => setText(e.target.value)} placeholder="laksa, queue, spicy…" size={32} required /></label>{" "}
        <button>search</button>
      </form>
      {q && (
        <Loaded state={state}>
          {(d) => d && (
            <div className="cols">
              <section>
                <h2>Stalls ({d.stalls.length})</h2>
                <table>
                  <tbody>
                    {d.stalls.map((r) => (
                      <tr key={r.stall_id}>
                        <Thumb photo={r.photo} name={r.stall_name} />
                        <td><Link to={`/stalls/${r.stall_id}`}>{r.stall_name}</Link><br /><small>{r.centre_name}</small></td>
                      </tr>
                    ))}
                    {!d.stalls.length && <tr><td>No stall names match.</td></tr>}
                  </tbody>
                </table>
                <h2>Dishes ({d.dishes.length})</h2>
                <table>
                  <thead><tr><th>Dish</th><th>Sold at</th></tr></thead>
                  <tbody>
                    {d.dishes.map((r) => (
                      <tr key={r.dish_id}>
                        <td>{r.name} {r.romanised_name && <small>{r.romanised_name}</small>}</td>
                        {/* home page stall search for this dish */}
                        <td><Link to={`/?${new URLSearchParams({ q: r.name })}`}>{r.stalls} stall{r.stalls === 1 ? "" : "s"}</Link></td>
                      </tr>
                    ))}
                    {!d.dishes.length && <tr><td colSpan={2}>No dishes match.</td></tr>}
                  </tbody>
                </table>
              </section>
              <section>
                <h2>Reviews mentioning “{q}” ({d.reviews.length})</h2>
                {d.reviews.map((h) => (
                  <article key={h.review_id} className="review with-photo">
                    {h.photo && <img className="thumb" src={h.photo.thumb || h.photo.url} alt={h.stall_name} loading="lazy" />}
                    <p>
                      <Link to={`/stalls/${h.stall_id}`}>{h.stall_name}</Link> · <span className="stars" aria-label={`${h.score} out of 5`}>{scoreStars(h.score)}</span>{" "}
                      {h.title && <em>{h.title}</em>} <small>{fmtDay(h.created_at)}</small>
                    </p>
                    <p className="body">{h.body}</p>
                  </article>
                ))}
                {!d.reviews.length && <p>No reviews mention that.</p>}
              </section>
            </div>
          )}
        </Loaded>
      )}
    </>
  );
}
