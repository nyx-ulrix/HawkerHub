// Home page ("/"): stall search, near-me search and today's centres.
// Both searches live in the URL, so results can be shared and back/forward works.
import { useEffect, useRef, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import * as api from "../api";
import type { NearbyResult } from "../types";
import { Loaded, SortTh, Stars, Thumb, fmtDay, money, useApp, useForm, useLoad, useTitle } from "../ui";

// Kept in step with RADII in app/routes.py; any other radius gets a 400 from /api/nearby.
const RADII = ["500", "1000", "2000", "5000"]; // metres; the API accepts only these
const STALL_KEYS = ["q", "cuisine", "grade", "open", "sort"];

/** Decorative ink blot beside the heading. */
function Blot() {
  return (
    <svg className="blot" viewBox="0 0 200 200" aria-hidden="true">
      <path fill="#161616" d="M98 14c22-6 44 8 56 26 12 17 29 30 30 52 1 21-14 36-27 51-13 16-27 34-49 39-21 5-42-6-58-19C33 149 12 136 8 114 4 94 18 77 28 60 40 41 76 20 98 14z" />
      <path fill="#F2F0EC" opacity=".18" d="M110 60c14 2 26 15 28 30 2 16-10 27-22 34-13 8-30 6-40-5-11-12-9-30 0-42 8-11 20-19 34-17z" />
    </svg>
  );
}

/** Browser location for "use my location". Coordinates never go in the page URL (only ?near=me). */
function locate(): Promise<{ lat: string; lon: string }> {
  return new Promise((resolve, reject) => {
    const fail = () => reject(new Error("Location not available — type an address instead."));
    if (!navigator.geolocation) return fail();
    navigator.geolocation.getCurrentPosition(
      (p) => resolve({ lat: p.coords.latitude.toFixed(6), lon: p.coords.longitude.toFixed(6) }),
      fail,
      { maximumAge: 300_000, timeout: 15_000 }, // accept a 5-minute-old fix; give up after 15 s
    );
  });
}

/** Home: stall finder (filters in the URL) and the hawker centre photo cards. */
export default function Home() {
  useTitle("find a stall");
  const [params, setParams] = useSearchParams();
  const p = (k: string) => params.get(k) ?? ""; // one query param, "" if absent
  const { flash } = useApp();

  const meta = useLoad(api.getMeta, []);
  const centres = useLoad(api.getCentres, []);

  // Stall search (?q=&cuisine=&grade=&open=1&sort=). Empty ?q= browses the top 50; near-me wins over it.
  const searched = STALL_KEYS.some((k) => params.has(k)) && !params.has("address") && !params.has("near");
  // useLoad compares deps by value, so the filters are joined into one string: one dep that changes
  // whenever any filter does, instead of a list whose length would vary.
  const stallKey = searched ? STALL_KEYS.map(p).join("|") : ""; // changes when any filter does
  const stalls = useLoad(
    () => (searched ? api.getStalls({ q: p("q"), cuisine: p("cuisine"), grade: p("grade"), open: p("open"), sort: p("sort") }) : Promise.resolve(null)),
    [stallKey],
  );

  // Near me: ?address=&radius=  or  ?near=me&radius=
  const nearKey = params.has("address") || params.has("near") ? [p("address"), p("near"), p("radius")].join("|") : "";
  // The browser only sends the address or coordinates. The server geocodes an address (OneMap) and runs
  // the MariaDB procedure sp_stalls_near, which answers stalls in distance order.
  const near = useLoad<NearbyResult | null>(async () => {
    if (!nearKey) return null;
    const radius = p("radius") || "1000";
    // If location is refused, locate() rejects and <Loaded> shows the message.
    if (p("near") === "me") return api.getNearby({ ...(await locate()), radius });
    return api.getNearby({ address: p("address"), radius });
  }, [nearKey]);

  // Form inputs are local state, refilled from the URL when it changes.
  const [f, setF, bind] = useForm({ q: "", cuisine: "", grade: "", open: false, address: "", radius: "1000" });
  useEffect(() => {
    setF({ q: p("q"), cuisine: p("cuisine"), grade: p("grade"), open: p("open") === "1", address: p("address"), radius: p("radius") || "1000" });
  }, [params]);

  // Scroll to the results once per new search; re-sorting (last part of stallKey) does not count.
  const scrolled = useRef("");
  const key = stallKey.replace(/\|[^|]*$/, "") + nearKey;
  const ready = (searched && stalls.data) || (nearKey && (near.data || near.error));
  useEffect(() => {
    if (key && ready && scrolled.current !== key) {
      scrolled.current = key;
      document.getElementById("results")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [key, ready]);

  // Form handlers only write the URL; the loads above do the fetching.
  const findStall = (e: FormEvent) => {
    e.preventDefault();
    const next: Record<string, string> = { q: f.q.trim() }; // q is always set so an empty search browses
    if (f.cuisine) next.cuisine = f.cuisine;
    if (f.grade) next.grade = f.grade;
    if (f.open) next.open = "1";
    setParams(next);
  };
  const findNear = (e: FormEvent) => {
    e.preventDefault();
    if (!f.address.trim()) return flash("Type an address, MRT station or postal code — or use your location.", "error");
    setParams({ address: f.address.trim(), radius: f.radius });
  };
  const useMyLocation = () => setParams({ near: "me", radius: f.radius });

  const totals = meta.data?.totals;
  // The server replaces an unknown ?sort= with "rank", so the header highlight follows its answer.
  const sort = stalls.data?.sort ?? (p("sort") || "rank"); // the sort the server actually used

  return (
    <>
      <Blot />
      <p className="kicker">your field</p>
      <h1>Find a hawker stall</h1>
      <p className="lede">
        low light, long queues, sharp chilli.{" "}
        <em>{totals ? `${totals.stalls.toLocaleString("en-SG")} stalls, ${totals.centres} centres, one rating.` : "every stall, every centre, one rating."}</em>{" "}
        hygiene grades from NEA, taste from the people who queue — collecting what tastes right.
      </p>

      <div className="grid">
        <form className="search" onSubmit={findStall} role="search" aria-label="find a stall">
          <strong>find a stall</strong>
          <label>Name / dish <input {...bind("q")} placeholder="laksa, chicken rice…" /></label>
          <label>Cuisine{" "}
            <select {...bind("cuisine")}>
              <option value="">any</option>
              {/* indent child cuisines by depth */}
              {meta.data?.cuisines.map((c) => (
                <option key={c.cuisine_id} value={c.cuisine_id}>{"   ".repeat(c.depth)}{c.name}</option>
              ))}
            </select>
          </label>
          <label>Grade{" "}
            <select {...bind("grade")}>
              <option value="">any</option>
              {["A", "B", "C", "D"].map((g) => <option key={g}>{g}</option>)}
            </select>
          </label>
          <label><input type="checkbox" checked={f.open} onChange={(e) => setF({ ...f, open: e.target.checked })} /> centre open today</label>
          <button>search</button>
        </form>

        <form className="search" onSubmit={findNear} aria-label="stalls near me">
          <strong>near me</strong>
          <label>Address, MRT or postal code <input {...bind("address")} placeholder="Tanjong Pagar MRT, 069184…" size={26} /></label>
          <label>Within{" "}
            <select {...bind("radius")}>
              {RADII.map((m) => <option key={m} value={m}>{m} m</option>)}
            </select>
          </label>
          <button>find nearby</button>{" "}
          <button type="button" onClick={useMyLocation}>use my location</button>
        </form>
      </div>

      <div id="results" />
      {searched && (
        <Loaded state={stalls}>
          {(d) => d && (
            <>
              <h2>{d.results.length} stall{d.results.length === 1 ? "" : "s"}{p("q") && ` for “${p("q")}”`}</h2>
              {p("q") && <p className="muted"><small>stalls named after “{p("q")}” first, then stalls that have it on the menu</small></p>}
              {!d.results.length ? (
                <p>Nothing matched. Try a dish name (laksa, chicken rice, satay), a cuisine or a grade.</p>
              ) : (
                <table>
                  <thead>
                    <tr>
                      <th><span className="sr">photo</span></th><SortTh label="Stall" k="name" current={sort} /><th>Centre</th><th>Cuisine</th>
                      <SortTh label="Grade" k="grade" current={sort} /><SortTh label="Rating" k="rating" current={sort} />
                      <SortTh label="Reviews" k="reviews" current={sort} /><SortTh label="From" k="price" current={sort} /><th>Today</th>
                    </tr>
                  </thead>
                  <tbody>
                    {d.results.map((r) => (
                      <tr key={r.stall_id}>
                        <Thumb photo={r.photo} name={r.stall_name} />
                        <td><Link to={`/stalls/${r.stall_id}`}>{r.stall_name}</Link> <small>#{r.unit_number}</small></td>
                        <td><Link to={`/centres/${r.centre_id}`}>{r.centre_name}</Link></td>
                        <td>{r.cuisine_name ?? ""}</td>
                        <td>{r.hygiene_grade ?? "–"}</td>
                        <td><Stars mean={r.raw_mean} /></td>
                        <td>{r.review_count}</td>
                        <td>{money(r.cheapest_dish)}</td>
                        <td>{r.centre_open_today ? "open" : "centre closed"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
              <p className="muted">
                <small>
                  sorted by {sort}{sort === "rank" && " (rating weighted by number of reviews)"} · click a column to sort
                </small>
              </p>
            </>
          )}
        </Loaded>
      )}

      {nearKey && (
        <Loaded state={near}>
          {(d) => d && (d.results.length ? (
            <>
              <h2>Within {d.radius} m of {d.origin.label}</h2>
              <table>
                <thead><tr><th><span className="sr">photo</span></th><th>Stall</th><th>Centre</th><th>Grade</th><th>Distance</th></tr></thead>
                <tbody>
                  {d.results.map((r) => (
                    <tr key={r.stall_id}>
                      <Thumb photo={r.photo} name={r.stall_name} />
                      <td><Link to={`/stalls/${r.stall_id}`}>{r.stall_name}</Link></td>
                      <td><Link to={`/centres/${r.centre_id}`}>{r.centre_name}</Link></td>
                      <td>{r.hygiene_grade ?? "–"}</td>
                      <td>{Math.round(r.metres).toLocaleString("en-SG")} m</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          ) : <p>No stalls within {d.radius} m of {d.origin.label}. Try a wider radius.</p>)}
        </Loaded>
      )}

      <h2>Hawker centres today</h2>
      <Loaded state={centres}>
        {(d) => (
          <ul className="centres">
            {d.centres.map((c) => (
              <li key={c.centre_id}>
                <Link to={`/centres/${c.centre_id}`}>
                  {c.photo ? <img src={c.photo.thumb || c.photo.url} alt="" loading="lazy" /> : <span className="nophoto" aria-hidden="true" />}
                  <b>{c.name}</b>
                  <span className={c.status}>
                    {c.status}{c.status === "closed" && c.reason && ` · ${c.reason}${c.ends_on ? ` until ${fmtDay(c.ends_on)}` : ""}`}
                  </span>
                  <small>{c.active_stalls} stalls · next closure {c.next_closure_on ? fmtDay(c.next_closure_on) : "–"}</small>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Loaded>
    </>
  );
}
