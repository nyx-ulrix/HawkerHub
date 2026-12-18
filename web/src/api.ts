// The only place the app calls the Flask API (/api, same origin; login uses a session cookie).
// How the frontend talks to the server:
// - Every call is a relative URL under /api. In production Flask serves both the built React files
//   and the API from one origin; in development the Vite server on :5173 proxies /api to Flask
//   (see vite.config.ts). Same origin means no CORS setup and the session cookie just works.
// - Login state lives in Flask's signed session cookie (HttpOnly, SameSite=Lax). JavaScript never
//   sees or stores a token; the browser attaches the cookie and the server decides who you are.
// - Every error from Flask is JSON of the form {error: "plain sentence"} (the error handlers in
//   app/__init__.py), so the UI can show the server's own wording instead of a status code.
// Page components never call fetch directly; they import the named functions at the bottom of this file.
import type {
  AdminMenu, AdminSlot, AdminStallDetail, AdminStallRow, BestPerCentreRow, CentreDetail, CentreToday, Closure,
  ConsistencyReport, Dish, DishInput, Grade, HygieneRow, Meta, NearbyResult, Preorder, RainRow, Review, ReviewPage,
  Photo, SearchResult, Slot, SlotDetail, StallCard, StallDetail, StallInput, StallSort, User,
} from "./types";
import * as demo from "./demo";

/** Thrown for any non-2xx response; `message` is safe to show on screen. */
// Keeping the status lets callers react to it: <Loaded> shows a 404 page or a log-in link for 401,
// and run() in main.tsx clears the user on 401 because the session has gone.
export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

// Query-string values; undefined, null and "" are dropped so unset filters don't reach the server.
type Query = Record<string, string | number | undefined | null>;

// Shown when the server gives no message of its own (e.g. it is not running).
const FALLBACK: Record<number, string> = {
  400: "That request wasn't accepted. Check what you entered and try again.",
  401: "Please log in first.",
  403: "You don't have permission to do that.",
  404: "That page or item doesn't exist.",
  500: "HawkerHub couldn't complete that. Please try again in a moment.",
  502: "Can't reach the HawkerHub server. Make sure it's running (start.bat) and try again.",
  503: "HawkerHub is starting up or its database isn't running. Try again in a moment.",
  504: "The server took too long to answer. Please try again.",
};

/** Typed fetch wrapper; `T` must match docs/api.md (not checked at runtime). */
// Steps: build the query string, send the request with the cookie, try to parse JSON, then either
// throw an ApiError with the best message available or hand back the parsed body.
// The message order is: the server's {error} text, a fallback for that exact status, then a generic
// 5xx or 4xx sentence. A proxy error (502/504) or a stopped server has no JSON body, which is why the
// fallbacks exist at all.
async function request<T>(method: string, path: string, body?: unknown, query?: Query): Promise<T> {
  // A demo visitor's writes stay in this tab (demo.ts); sign-in and sign-out still go to the server.
  if (demo.active() && !path.startsWith("/auth/")) {
    if (method !== "GET") return (await demo.write(method, path, body, load)) as T;
    const mine = await demo.local(path, load);
    if (mine !== undefined) return demo.read(path, mine) as T;
  }
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(query ?? {})) if (v != null && v !== "") qs.set(k, String(v)); // skip blanks
  const res = await fetch(`/api${path}${qs.size ? `?${qs}` : ""}`, {
    method,
    credentials: "same-origin", // send the Flask session cookie
    headers: body === undefined ? { Accept: "application/json" } : { Accept: "application/json", "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => null); // non-JSON body counts as none
  if (!res.ok) {
    const msg = data && typeof data.error === "string" ? data.error : FALLBACK[res.status] ?? (res.status >= 500 ? FALLBACK[500] : FALLBACK[400]);
    throw new ApiError(msg, res.status);
  }
  return (demo.active() && method === "GET" ? demo.read(path, data) : data) as T;
}
const load = (path: string) => request<any>("GET", path);

// POST and PUT send `{}` when there is no body.
// One-line helpers so each endpoint below reads as "verb + path + typed result".
const get = <T>(path: string, query?: Query) => request<T>("GET", path, undefined, query);
const post = <T>(path: string, body: unknown = {}) => request<T>("POST", path, body);
const put = <T>(path: string, body: unknown = {}) => request<T>("PUT", path, body);
const patch = <T>(path: string, body: unknown) => request<T>("PATCH", path, body);
const del = <T>(path: string) => request<T>("DELETE", path);

type Ok = { ok: boolean };

// Endpoint wrappers, grouped like the Flask blueprints. Return types mirror the JSON in docs/api.md.
// ---- session (/api/me, /api/auth/*) ----
export const getMe = () => get<{ user: User | null }>("/me");
// login and register both answer with the user; the server sets the session cookie on the response.
export const login = (email: string, password: string) => post<{ user: User }>("/auth/login", { email, password });
export const register = (b: { email: string; display_name: string; password: string; home_postal_code?: string }) =>
  post<{ user: User }>("/auth/register", b);
export const logout = () => post<Ok>("/auth/logout");
/** "Try the demo": signs in as the read-only demo account for a role. */
export const demoLogin = (role: "member" | "moderator" | "admin") => post<{ user: User }>("/auth/demo", { role });

// ---- discovery (home page and search) ----
/** Cuisines and tags for dropdowns, plus site-wide totals. */
export const getMeta = () => get<Meta>("/meta");
/** Every centre with today's open/closed status. */
export const getCentres = () => get<{ centres: CentreToday[] }>("/centres");
/** Filtered, sorted stall list (at most 50). No filters = browse the top 50. */
export const getStalls = (q: { q?: string; cuisine?: string; grade?: string; open?: string; sort?: string }) =>
  get<{ results: StallCard[]; sort: StallSort }>("/stalls", q);
/** Stalls within a radius of an address or of lat/lon. */
export const getNearby = (q: { address?: string; lat?: string; lon?: string; radius?: string }) => get<NearbyResult>("/nearby", q);
// /nearby: the server geocodes the address (or uses lat/lon) and runs the MariaDB sp_stalls_near
// procedure, so the browser only sends the inputs.
/** Full-text search across stall names, dishes and review text. */
export const search = (q: string) => get<SearchResult>("/search", { q });

// ---- centre / stall ----
export const getCentre = (id: string, sort?: string) => get<CentreDetail>(`/centres/${id}`, { sort });
export const getStall = (id: string) => get<StallDetail>(`/stalls/${id}`);
export const getReviews = (id: string, page: number) => get<ReviewPage>(`/stalls/${id}/reviews`, { page });
// Reviews live in two stores: the score is a MariaDB rating row and the text is a MongoDB document.
// The server handles that write order; the client sees one call and one result.
/** Creates the user's review, or edits it if they have one. */
export const postReview = (id: string | number, b: { score: number; title?: string; body: string; dish_tags: string[] }) =>
  post<{ review: Review }>(`/stalls/${id}/review`, b);
/** Reply to a review, or to a reply when `parent_reply_id` is given. */
export const postReply = (reviewId: string, body: string, parent_reply_id?: string) =>
  post<Ok>(`/reviews/${reviewId}/replies`, parent_reply_id ? { body, parent_reply_id } : { body });
export const deleteReview = (reviewId: string) => del<Ok>(`/reviews/${reviewId}`);
/** PUT adds the favourite, DELETE removes it. */
export const setFavourite = (id: string | number, on: boolean) =>
  request<{ is_favourite: boolean }>(on ? "PUT" : "DELETE", `/stalls/${id}/favourite`);
export const addTag = (id: string | number, tag_id: number) => post<{ tags: string[] }>(`/stalls/${id}/tags`, { tag_id });

// ---- pre-orders ----
/** Upcoming collection slots for one stall. */
export const getSlots = (id: string) =>
  get<{ stall: { stall_id: number; stall_name: string; centre_name: string; photo: Photo | null }; slots: Slot[] }>(`/stalls/${id}/slots`);
/** One slot plus the dishes that can be pre-ordered in it. */
export const getSlot = (id: string) => get<SlotDetail>(`/slots/${id}`);
// Booking is checked on the server inside a transaction that locks the slot row, so two people
// can't both take the last place. The UI's own counts are only a hint.
/** Books a pre-order; full slots get a 400. */
export const bookPreorder = (slotId: string, items: { dish_id: number; quantity: number }[]) =>
  post<{ preorder_id: number }>(`/slots/${slotId}/preorders`, { items });
export const getMyPreorders = () => get<{ preorders: Preorder[] }>("/me/preorders");
export const cancelPreorder = (id: number) => post<Ok>(`/me/preorders/${id}/cancel`);

// ---- insights (read-only reports) ----
export const getHygiene = () => get<{ rows: HygieneRow[] }>("/insights/hygiene");
export const getTop = () => get<{ refreshed_at: string | null; rows: (StallCard & { rank: number })[] }>("/insights/top");
export const getBestPerCentre = () => get<{ rows: BestPerCentreRow[] }>("/insights/centres");
export const getWeather = () => get<{ day: string; rows: RainRow[] }>("/insights/weather");
/** Admin only: rebuilds the leaderboard behind getTop. */
export const refreshTop = () => post<{ refreshed_at: string }>("/insights/refresh");

// ---- admin (role admin; stall owners may use the slot endpoints) ----
export const adminStalls = (q?: string) => get<{ stalls: AdminStallRow[] }>("/admin/stalls", { q });
export const adminCreateStall = (b: StallInput) => post<{ stall_id: number }>("/admin/stalls", b);
export const adminStall = (id: string) => get<AdminStallDetail>(`/admin/stalls/${id}`);
/** Partial update of the stall row. */
export const adminUpdateStall = (id: string, b: StallInput) => patch<Ok>(`/admin/stalls/${id}`, b);
export const adminDeactivate = (id: string | number) => post<Ok>(`/admin/stalls/${id}/deactivate`);
export const adminRecordGrade = (id: string, b: { hygiene_grade: Grade; demerit_points: number; awarded_on: string }) =>
  post<Ok>(`/admin/stalls/${id}/grade`, b);
export const adminMenu = (id: string) => get<AdminMenu>(`/admin/stalls/${id}/menu`);
/** Adds the dish to the menu, or updates it if already there. */
export const adminSaveMenuItem = (id: string, dishId: number, b: { price: number; is_signature: boolean; is_available: boolean }) =>
  put<Ok>(`/admin/stalls/${id}/menu/${dishId}`, b);
export const adminRemoveMenuItem = (id: string, dishId: number) => del<Ok>(`/admin/stalls/${id}/menu/${dishId}`);
export const adminSlots = (id: string) => get<{ slots: AdminSlot[] }>(`/admin/stalls/${id}/slots`);
export const adminAddSlot = (id: string, b: { opens_at: string; closes_at: string; capacity: number }) =>
  post<{ slot_id: number }>(`/admin/stalls/${id}/slots`, b);
export const adminDishes = () => get<{ dishes: Dish[] }>("/admin/dishes");
export const adminCreateDish = (b: DishInput) => post<{ dish_id: number }>("/admin/dishes", b);
export const adminUpdateDish = (id: number, b: DishInput) => patch<Ok>(`/admin/dishes/${id}`, b);
export const adminCentres = () => get<{ centres: CentreToday[] }>("/admin/centres");
export const adminClosures = (id: string) => get<{ centre: { centre_id: number; name: string }; closures: Closure[] }>(`/admin/centres/${id}/closures`);
export const adminAddClosure = (id: string, b: { starts_on: string; ends_on: string; reason: string; remarks?: string }) =>
  post<{ closure_id: number }>(`/admin/centres/${id}/closures`, b);
// Consistency check across the two stores (hawkerhub/consistency.py on the server).
/** Ratings with no review text, and reviews with no rating. */
export const adminConsistency = () => get<ConsistencyReport>("/admin/consistency");
/** Unlinks orphan ratings and deletes orphan reviews. */
export const adminRepair = () => post<{ sql_cleared: number; mongo_deleted: number }>("/admin/consistency");
