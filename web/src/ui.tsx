// ui.tsx: small pieces shared by every page. Calls no endpoints itself.
//
//   - App context: the logged-in user, toast messages and run() (created in main.tsx).
//   - useLoad + <Loaded>: fetch data for a page and show loading / error / 404 / log-in states.
//   - Display helpers: star ratings, photo thumbnails and heroes, sortable table headers.
//   - Formatting: money and dates, always shown in Singapore time whatever the viewer's clock.
import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { ApiError } from "./api";
import type { Photo, User } from "./types";

// ---- app context ----
export type FlashKind = "ok" | "error";
interface AppCtx {
  user: User | null | undefined; // undefined while /api/me is loading
  setUser: (u: User | null) => void;
  flash: (msg: string, kind?: FlashKind) => void;
  /** Run an API call; on failure flash the server's message and resolve undefined. */
  run: <T>(fn: () => Promise<T>, okMsg?: string | ((r: T) => string)) => Promise<T | undefined>;
}
/** App-wide state. The default is a placeholder; <Shell> in main.tsx always provides the real value. */
export const App = createContext<AppCtx>(null as unknown as AppCtx);
/** Read the current user, flash() and run() from any component. */
export const useApp = () => useContext(App);

/**
 * Toast message list. Keeps at most four on screen and removes each one after
 * 4 s (success) or 8 s (error, so there is time to read it).
 */
export function useFlashes() {
  const [items, setItems] = useState<{ id: number; msg: string; kind: FlashKind }[]>([]);
  const dismiss = useCallback((id: number) => setItems((xs) => xs.filter((x) => x.id !== id)), []);
  const flash = useCallback(
    (msg: string, kind: FlashKind = "ok") => {
      const id = Date.now() + Math.random();
      setItems((xs) => [...xs.slice(-3), { id, msg, kind }]);
      setTimeout(() => dismiss(id), kind === "error" ? 8000 : 4000);
    },
    [dismiss],
  );
  return { items, flash, dismiss };
}

/** Renders the toasts in the bottom-right corner. aria-live makes screen readers announce them. */
export function Flashes({ items, dismiss }: ReturnType<typeof useFlashes>) {
  return (
    <div className="toasts" role="status" aria-live="polite">
      {items.map((f) => (
        <div key={f.id} className={`flash ${f.kind}`}>
          {f.msg}
          <button type="button" className="x" aria-label="dismiss" onClick={() => dismiss(f.id)}>×</button>
        </div>
      ))}
    </div>
  );
}

// ---- loading ----
/**
 * Runs `load` (usually an api.ts call) when the component mounts and whenever a value in
 * `deps` changes, like useEffect. Returns { data, error, reload }.
 *
 * After a write, pages call reload() to fetch fresh data from the server instead of
 * patching local state by hand. That way the screen always shows what the database holds.
 */
export function useLoad<T>(load: () => Promise<T>, deps: unknown[]) {
  const [state, setState] = useState<{ data?: T; error?: Error }>({});
  const [tick, setTick] = useState(0); // bumped by reload() to force a new fetch
  useEffect(() => {
    // `live` goes false when deps change or the page unmounts, so a slow, outdated
    // response cannot overwrite a newer one.
    let live = true;
    // Keep the old data on screen while refetching (no flicker); clear any old error.
    setState((s) => ({ data: s.data }));
    load().then(
      (data) => live && setState({ data }),
      (error: Error) => live && setState({ error }),
    );
    return () => { live = false; };
  }, [...deps, tick]);
  return { ...state, reload: () => setTick((t) => t + 1) };
}

/**
 * Shows the right state for a useLoad result: "loading…", a not-found page for 404,
 * a log-in link for 401 (it returns here afterwards), the server's error message otherwise,
 * and finally `children(data)` once the data has arrived.
 */
export function Loaded<T>({ state, children }: { state: { data?: T; error?: Error }; children: (d: T) => ReactNode }) {
  const loc = useLocation();
  const err = state.error;
  if (err) {
    if (err instanceof ApiError && err.status === 404) return <NotFound />;
    if (err instanceof ApiError && err.status === 401)
      return <p><Link to="/login" state={{ from: loc.pathname + loc.search }}>Log in</Link> to see this page.</p>;
    return <p className="flash error">{err.message}</p>;
  }
  if (state.data === undefined) return <p className="muted">loading…</p>;
  return <>{children(state.data)}</>;
}

/** 404 page, used for unknown URLs and for API calls that return 404. */
export function NotFound() {
  useTitle("Not found");
  return (
    <>
      <p className="kicker">404</p>
      <h1>Nothing here</h1>
      <p className="lede">that page has closed for the day. <Link to="/">find a stall</Link> instead.</p>
    </>
  );
}

/** Sets the browser tab title to "<t> — HawkerHub" (just "HawkerHub" while t is undefined). */
export function useTitle(t: string | undefined) {
  useEffect(() => {
    document.title = t ? `${t} — HawkerHub` : "HawkerHub";
  }, [t]);
}

// ---- display helpers ----
/** Average rating as text stars (e.g. ★★★½☆ 3.6 · 12), rounded down to the nearest half. */
export function Stars({ mean, count }: { mean: number | null | undefined; count?: number }) {
  if (mean === null || mean === undefined) return <span className="stars"><small>no ratings yet</small></span>;
  const full = Math.floor(mean);
  const half = mean - full >= 0.5 ? 1 : 0;
  return (
    <span className="stars" title={`${mean.toFixed(1)} out of 5`}>
      {"★".repeat(full)}{half ? "½" : ""}{"☆".repeat(Math.max(0, 5 - full - half))}{" "}
      <small>{mean.toFixed(1)}{count !== undefined && ` · ${count}`}</small>
    </span>
  );
}

/** A single whole-number score (1-5) as filled and empty stars, e.g. ★★★☆☆. */
export const scoreStars = (n: number) => "★".repeat(n) + "☆".repeat(Math.max(0, 5 - n));

/** Table cell with a small stall photo; the cell stays (empty) so columns line up when there is none. */
export function Thumb({ photo, name }: { photo: Photo | null | undefined; name: string }) {
  return (
    <td className="thumbcell">
      {photo && <img className="thumb" src={photo.thumb || photo.url} alt={photo.caption || name} loading="lazy" />}
    </td>
  );
}

/**
 * Sortable column header. It is a plain link that sets ?sort=<k> and keeps the rest of the
 * query string (search text, filters), so a sorted list can be bookmarked or shared. The
 * page reads ?sort= and asks the API to sort; nothing is sorted in the browser.
 * `current` is the sort the server actually used, which gets the "on" style and an arrow.
 */
export function SortTh({ label, k, current }: { label: string; k: string; current: string | undefined }) {
  const [params] = useSearchParams();
  const next = new URLSearchParams(params);
  next.set("sort", k);
  next.delete("page"); // a new order starts again from page 1
  return (
    <th aria-sort={current === k ? "descending" : undefined}>
      {/* preventScrollReset keeps the table in view instead of jumping to the top. */}
      <Link to={`?${next}`} className={current === k ? "on" : undefined} preventScrollReset>{label}</Link>
    </th>
  );
}

/** Large photo at the top of a centre or stall page, with caption and photographer credit. */
export function Hero({ photo, alt }: { photo: Photo; alt: string }) {
  return (
    <figure className="hero">
      <img src={photo.url} alt={photo.caption || alt} />
      <figcaption>
        {photo.caption || alt}
        {photo.credit && <> · photo {photo.source ? <a href={photo.source} target="_blank" rel="noreferrer">{photo.credit}</a> : photo.credit}</>}
      </figcaption>
    </figure>
  );
}

/** Price as "$4.50"; empty string when there is no price. Accepts strings in case a decimal arrives as text. */
export const money = (n: number | string | null | undefined) => (n === null || n === undefined ? "" : `$${Number(n).toFixed(2)}`);

// Dates are shown in Singapore time, not the viewer's own time zone. MariaDB timestamps
// arrive as +08:00 and MongoDB ones as +00:00; formatting both in Asia/Singapore makes them agree.
const SG = "Asia/Singapore";
const dayFmt = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: SG });
const dtFmt = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: SG });
const timeFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: SG });

/** ISO string to Date, or null if it cannot be parsed (the formatters then show the raw text). */
function parse(iso: string) {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}
/** 25 Sep 2026 */
export const fmtDay = (iso: string | null | undefined) => (iso ? (parse(iso) ? dayFmt.format(parse(iso)!) : iso) : "");
/** 25 Sep 2026, 12:30 */
export const fmtDateTime = (iso: string | null | undefined) => (iso ? (parse(iso) ? dtFmt.format(parse(iso)!) : iso) : "");
/** 12:30 */
export const fmtTime = (iso: string | null | undefined) => (iso ? (parse(iso) ? timeFmt.format(parse(iso)!) : iso) : "");

/** True for roles that see the Admin link. This only hides UI; the API enforces the real permission check. */
export const isStaff = (u: User | null | undefined) => !!u && (u.role === "admin" || u.role === "stall_owner");
