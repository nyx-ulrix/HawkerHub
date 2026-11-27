// Shared pieces for every page: app context, data loading, display helpers and formatting.
import { createContext, useCallback, useContext, useEffect, useState, type ChangeEvent, type ReactNode } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { ApiError } from "./api";
import type { Photo, User } from "./types";

// Nothing here calls fetch: data comes from api.ts and every page gets the same few building blocks,
// so loading states, errors, toasts and dates look and behave the same everywhere.

// ---- app context ----
type FlashKind = "ok" | "error";
interface AppCtx {
  user: User | null | undefined; // undefined while /api/me is loading
  setUser: (u: User | null) => void;
  flash: (msg: string, kind?: FlashKind) => void;
  /** Run an API call; on failure flash the server's message and resolve undefined. */
  run: <T>(fn: () => Promise<T>, okMsg?: string | ((r: T) => string)) => Promise<T | undefined>;
}
// One context for the whole app instead of a state library: the only shared state is who is logged
// in and the toast queue, and both change rarely.
export const App = createContext<AppCtx>(null as unknown as AppCtx); // <Shell> in main.tsx provides the value
/** Read the shared session, toasts and run() helper. */
export const useApp = () => useContext(App);

/** Toasts: at most four, each removed after 4 s (8 s for errors). */
// The id mixes the time with a random part so two toasts in the same millisecond still get unique keys.
// slice(-3) keeps the newest three before adding one, so the stack never grows past four.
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

/** The toast stack (polite live region for screen readers). */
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

// ---- forms ----
/** Form state plus bind(k), which gives an input or select its value and onChange. */
// Inputs keep their values as strings; pages convert to numbers when they build the request body.
export function useForm<T extends Record<string, unknown>>(init: T) {
  const [f, setF] = useState(init);
  const bind = (k: keyof T) => ({
    value: f[k] as string,
    onChange: (e: ChangeEvent<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>) => setF({ ...f, [k]: e.target.value }),
  });
  return [f, setF, bind] as const;
}

// ---- loading ----
/** Runs `load` on mount and when `deps` change. reload() fetches again after a write. */
// How a page loads data: `const st = useLoad(() => api.getStall(id), [id])`, then `<Loaded state={st}>`.
// - deps works like a useEffect dependency list: a new id or ?sort= fetches again.
// - The `live` flag guards against a race: if the user moves on before an old request answers, that
//   late answer is ignored instead of replacing the newer page's data.
// - Old data stays visible during a reload, so a write followed by reload() doesn't blank the page.
export function useLoad<T>(load: () => Promise<T>, deps: unknown[]) {
  const [state, setState] = useState<{ data?: T; error?: Error }>({});
  const [tick, setTick] = useState(0); // bumped by reload()
  useEffect(() => {
    let live = true; // stops an outdated response overwriting a newer one
    setState((s) => ({ data: s.data })); // keep old data on screen, clear old error
    load().then(
      (data) => live && setState({ data }),
      (error: Error) => live && setState({ error }),
    );
    return () => { live = false; };
  }, [...deps, tick]);
  return { ...state, reload: () => setTick((t) => t + 1) };
}

/** Shows loading, 404, a log-in link for 401, the error message, or children(data). */
// The 401 link passes the current path as router state so the login page can send the user back here.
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

/** Fallback page for unknown routes. */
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

/** Sets the tab title to "<t> — HawkerHub". */
export function useTitle(t: string | undefined) {
  useEffect(() => {
    document.title = t ? `${t} — HawkerHub` : "HawkerHub";
  }, [t]);
}

// ---- display helpers ----
/** Average rating as text stars, e.g. ★★★½☆ 3.6 · 12. */
// Rounds down to whole stars and adds a half star from .5 up; the exact mean is shown beside it.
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

/** Whole score 1-5 as stars, e.g. ★★★☆☆. */
export const scoreStars = (n: number) => "★".repeat(n) + "☆".repeat(Math.max(0, 5 - n));

/** Table cell with a small photo; stays empty when there is none so columns line up. */
export function Thumb({ photo, name }: { photo: Photo | null | undefined; name: string }) {
  return (
    <td className="thumbcell">
      {photo && <img className="thumb" src={photo.thumb || photo.url} alt={photo.caption || name} loading="lazy" />}
    </td>
  );
}

/** Sortable column header: a link that sets ?sort=k and keeps the other query params. */
export function SortTh({ label, k, current }: { label: string; k: string; current: string | undefined }) {
  const [params] = useSearchParams();
  const next = new URLSearchParams(params);
  next.set("sort", k);
  next.delete("page"); // a new order starts from page 1
  return (
    <th aria-sort={current === k ? "descending" : undefined}>
      <Link to={`?${next}`} className={current === k ? "on" : undefined} preventScrollReset>{label}</Link>
    </th>
  );
}

/** Large photo with caption and credit. */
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

/** Big photo plus a row of thumbnails; clicking a thumbnail shows it big. */
export function Photos({ photos, alt }: { photos: Photo[]; alt: string }) {
  const [shown, setShown] = useState(0);
  const big = photos[Math.min(shown, photos.length - 1)];
  if (!big) return null;
  return (
    <>
      <Hero photo={big} alt={alt} />
      {photos.length > 1 && (
        <div className="gallery" role="list" aria-label={`${alt} photos`}>
          {photos.map((ph, i) => (
            <button key={ph.url} type="button" role="listitem" className={i === shown ? "on" : undefined}
                    onClick={() => setShown(i)} aria-label={`show photo ${i + 1} of ${photos.length}`}>
              <img src={ph.thumb || ph.url} alt="" loading="lazy" />
            </button>
          ))}
        </div>
      )}
    </>
  );
}

/** "$4.50", or "" when there is no price. */
export const money = (n: number | string | null | undefined) => (n === null || n === undefined ? "" : `$${Number(n).toFixed(2)}`);

// Dates are always shown in Singapore time; unparseable text is shown as is.
// The API sends ISO timestamps. Formatting with an explicit Asia/Singapore time zone means a visitor
// whose computer is set to another zone still sees hawker opening times and slots in local SG time.
const sgFormat = (opts: Intl.DateTimeFormatOptions) => {
  const f = new Intl.DateTimeFormat("en-GB", { ...opts, timeZone: "Asia/Singapore" });
  return (iso: string | null | undefined) => {
    if (!iso) return "";
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? iso : f.format(d);
  };
};
const day = { day: "numeric", month: "short", year: "numeric" } as const;
const time = { hour: "2-digit", minute: "2-digit", hourCycle: "h23" } as const;
export const fmtDay = sgFormat(day); // 25 Sep 2026
export const fmtDateTime = sgFormat({ ...day, ...time }); // 25 Sep 2026, 12:30
export const fmtTime = sgFormat(time); // 12:30

/** Roles that see the Admin link (the API does the real check). */
// Stall owners count as staff because they manage their own collection slots.
export const isStaff = (u: User | null | undefined) => !!u && (u.role === "admin" || u.role === "stall_owner");
