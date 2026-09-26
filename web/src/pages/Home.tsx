// Home page ("/"): find a stall by name, cuisine or grade, find stalls near a place,
// and see which hawker centres are open today.
//
// Endpoints: GET /api/meta (cuisine list, totals), GET /api/centres (today's status),
// GET /api/stalls (filtered search), GET /api/nearby (distance search).
//
// Key idea: the URL is the source of truth for both searches. Submitting a form only
// changes the query string (?q=laksa&grade=A or ?address=...&radius=1000); the page then
// reads the URL and fetches. So results can be bookmarked or shared, and the browser's
// back and forward buttons move between earlier searches.
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router-dom";
import * as api from "../api";
import type { NearbyResult } from "../types";
import { Loaded, SortTh, Stars, Thumb, fmtDay, money, useApp, useLoad, useTitle } from "../ui";

/** Search radii in metres; the API accepts only these values. */
const RADII = ["500", "1000", "2000", "5000"];

/** Decorative ink-blot graphic beside the heading. Hidden from screen readers. */
function Blot() {
  return (
    <svg className="blot" viewBox="0 0 200 200" aria-hidden="true">
      <path fill="#161616" d="M98 14c22-6 44 8 56 26 12 17 29 30 30 52 1 21-14 36-27 51-13 16-27 34-49 39-21 5-42-6-58-19C33 149 12 136 8 114 4 94 18 77 28 60 40 41 76 20 98 14z" />
      <path fill="#F2F0EC" opacity=".18" d="M110 60c14 2 26 15 28 30 2 16-10 27-22 34-13 8-30 6-40-5-11-12-9-30 0-42 8-11 20-19 34-17z" />
    </svg>
  );
}

/**
 * Gets the browser's location for "use my location".
 *
 * Privacy: the page URL only ever says ?near=me, never the coordinates, so a shared or
 * bookmarked link does not reveal where someone was. The browser is asked again each time
 * such a URL loads. The coordinates go straight to /api/nearby, and the heading shows the
 * server's label "your location" instead of numbers.
 * A cached position up to 5 minutes old is fine; give up after 15 seconds.
 */
function locate(): Promise<{ lat: string; lon: string }> {
  return new Promise((resolve, reject) => {
    if (!navigator.geolocation) return reject(new Error("Location not available — type an address instead."));
    navigator.geolocation.getCurrentPosition(
      (p) => resolve({ lat: p.coords.latitude.toFixed(6), lon: p.coords.longitude.toFixed(6) }),
      () => reject(new Error("Location not available — type an address instead.")),
      { maximumAge: 300_000, timeout: 15_000 },
    );
  });
}

/** The home page: two search forms, their results, and today's centre list. */
export default function Home() {
  useTitle("find a stall");
  const [params, setParams] = useSearchParams();
  const p = (k: string) => params.get(k) ?? ""; // read one query parameter, "" if absent
  const { flash } = useApp();

  const meta = useLoad(api.getMeta, []);
  const centres = useLoad(api.getCentres, []);

  // Stall search: ?q=&cuisine=&grade=&open=1&sort=
  // An empty ?q= still counts as "searched": it browses the top 50 stalls.
  // A near-me search (?address= or ?near=) takes priority, so only one result list shows.
  const searched = ["q", "cuisine", "grade", "open", "sort"].some((k) => params.has(k)) && !params.has("address") && !params.has("near");
  // One string that changes whenever any filter changes; useLoad refetches when it does.
  const stallKey = searched ? ["q", "cuisine", "grade", "open", "sort"].map(p).join("|") : "";
  const stalls = useLoad(
    () => (searched ? api.getStalls({ q: p("q"), cuisine: p("cuisine"), grade: p("grade"), open: p("open"), sort: p("sort") }) : Promise.resolve(null)),
    [stallKey],
  );

  // Near me: ?address=&radius=  or  ?near=me&radius=
  const nearKey = params.has("address") || params.has("near") ? [p("address"), p("near"), p("radius")].join("|") : "";
  const near = useLoad<NearbyResult | null>(async () => {
    if (!nearKey) return null;
    const radius = p("radius") || "1000";
    // Coordinates are fetched here, at load time, and passed only to the API call (see locate()).
    // If location is refused, locate() rejects and <Loaded> shows its message.
    if (p("near") === "me") return api.getNearby({ ...(await locate()), radius });
    return api.getNearby({ address: p("address"), radius });
  }, [nearKey]);

  // The form inputs are local state (so typing does not trigger a search), but they are
  // refilled from the URL whenever it changes, so back/forward also restores the forms.
  const [f, setF] = useState({ q: "", cuisine: "", grade: "", open: false, address: "", radius: "1000" });
  useEffect(() => {
    setF({ q: p("q"), cuisine: p("cuisine"), grade: p("grade"), open: p("open") === "1", address: p("address"), radius: p("radius") || "1000" });
  }, [params]);

  // Scroll down to the results once per new search. The ref remembers the last search we
  // scrolled for. The sort value (last part of stallKey) is cut off the key, so clicking a
  // column header re-sorts without yanking the page.
  const scrolled = useRef("");
  const key = stallKey.replace(/\|[^|]*$/, "") + nearKey;
  const ready = (searched && stalls.data) || (nearKey && (near.data || near.error));
  useEffect(() => {
    if (key && ready && scrolled.current !== key) {
      scrolled.current = key;
      document.getElementById("results")?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [key, ready]);

  // Form handlers only write the URL. Replacing the whole query string also clears the
  // other search's parameters, and the effects above do the fetching.
  const findStall = (e: FormEvent) => {
    e.preventDefault();
    const next: Record<string, string> = { q: f.q.trim() }; // always set q, even empty, so "search" with no text browses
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
  // Puts only "near=me" in the URL; the coordinates are looked up later by locate().
  const useMyLocation = () => setParams({ near: "me", radius: f.radius });

  const totals = meta.data?.totals;
  // Highlight the sort the server says it used (it falls back to "rank" for unknown values).
  const sort = stalls.data?.sort ?? (p("sort") || "rank");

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
          <label>Name / dish <input value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} placeholder="laksa, chicken rice…" /></label>
          <label>Cuisine{" "}
            <select value={f.cuisine} onChange={(e) => setF({ ...f, cuisine: e.target.value })}>
              <option value="">any</option>
              {/* Cuisines are a tree; indent child cuisines by their depth. */}
              {meta.data?.cuisines.map((c) => (
                <option key={c.cuisine_id} value={c.cuisine_id}>{"   ".repeat(c.depth)}{c.name}</option>
              ))}
            </select>
          </label>
          <label>Grade{" "}
            <select value={f.grade} onChange={(e) => setF({ ...f, grade: e.target.value })}>
              <option value="">any</option>
              {["A", "B", "C", "D"].map((g) => <option key={g}>{g}</option>)}
            </select>
          </label>
          <label><input type="checkbox" checked={f.open} onChange={(e) => setF({ ...f, open: e.target.checked })} /> centre open today</label>
          <button>search</button>
        </form>

        <form className="search" onSubmit={findNear} aria-label="stalls near me">
          <strong>near me</strong>
          <label>Address, MRT or postal code <input value={f.address} onChange={(e) => setF({ ...f, address: e.target.value })} placeholder="Tanjong Pagar MRT, 069184…" size={26} /></label>
          <label>Within{" "}
            <select value={f.radius} onChange={(e) => setF({ ...f, radius: e.target.value })}>
              {RADII.map((m) => <option key={m} value={m}>{m} m</option>)}
            </select>
          </label>
          <button>find nearby</button>{" "}
          <button type="button" onClick={useMyLocation}>use my location</button>
        </form>
      </div>

      {/* Scroll target for new searches. */}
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
                {/* origin.label is the typed address or "your location", never coordinates. */}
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
          <table>
            <thead><tr><th>Centre</th><th>Status</th><th>Stalls</th><th>Next closure</th></tr></thead>
            <tbody>
              {d.centres.map((c) => (
                <tr key={c.centre_id}>
                  <td><Link to={`/centres/${c.centre_id}`}>{c.name}</Link></td>
                  <td className={c.status}>{c.status}{c.status === "closed" && c.reason && ` (${c.reason}${c.ends_on ? ` until ${fmtDay(c.ends_on)}` : ""})`}</td>
                  <td>{c.active_stalls}</td>
                  <td>{c.next_closure_on ? fmtDay(c.next_closure_on) : "–"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Loaded>
    </>
  );
}
