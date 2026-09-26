// api.ts: the only place the React app talks to the Flask backend.
//
// Each exported function wraps one endpoint from docs/api.md and says what JSON it returns,
// so pages get type-checked data instead of `any`. Every call goes to the same origin under
// /api: in production Flask serves both the page and the API; in development Vite forwards
// /api to Flask (see vite.config.ts). Login uses a session cookie, so no token is handled here.
//
// Errors: a non-2xx response becomes an ApiError whose message is the server's
// {"error": "..."} text, ready to show to the user (see `run` in main.tsx and <Loaded> in ui.tsx).
import type {
  AdminMenu, AdminSlot, AdminStallDetail, AdminStallRow, BestPerCentreRow, CentreDetail, CentreToday, Closure,
  ConsistencyReport, Dish, DishInput, Grade, HygieneRow, Meta, NearbyResult, Preorder, RainRow, Review, ReviewPage,
  SearchResult, Slot, SlotDetail, StallCard, StallDetail, StallInput, StallSort, User,
} from "./types";

/**
 * Thrown for any non-2xx response. `message` is safe to show on screen; `status` lets
 * callers react to specific cases (401 = not logged in, 404 = not found).
 */
export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

/** Query-string values; empty, null and undefined ones are left out of the URL. */
type Query = Record<string, string | number | undefined | null>;

/**
 * Typed fetch wrapper used by every endpoint below. `T` is the JSON shape the caller
 * expects. TypeScript trusts it; nothing checks it at runtime, so it must match docs/api.md.
 */
async function request<T>(method: string, path: string, body?: unknown, query?: Query): Promise<T> {
  // Drop blank filters so "?q=&grade=" becomes "?" rather than sending empty values.
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(query ?? {})) if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
  const url = `/api${path}${qs.size ? `?${qs}` : ""}`;
  const res = await fetch(url, {
    method,
    credentials: "same-origin", // send the Flask session cookie
    headers: body === undefined ? { Accept: "application/json" } : { Accept: "application/json", "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  // Some error pages (e.g. a proxy failure) are not JSON; treat those as "no body".
  const data = await res.json().catch(() => null);
  if (!res.ok) {
    // Prefer the server's own message. Otherwise fall back to a friendly generic one,
    // so users never see a stack trace or raw status text.
    const msg = data && typeof data.error === "string" ? data.error : res.status >= 500 ? "HawkerHub is having a moment — try again shortly." : `Something went wrong (${res.status}).`;
    throw new ApiError(msg, res.status);
  }
  return data as T;
}

// Short helpers, one per HTTP method. POST and PUT send `{}` when there is no body.
const get = <T>(path: string, query?: Query) => request<T>("GET", path, undefined, query);
const post = <T>(path: string, body: unknown = {}) => request<T>("POST", path, body);
const put = <T>(path: string, body: unknown = {}) => request<T>("PUT", path, body);
const patch = <T>(path: string, body: unknown) => request<T>("PATCH", path, body);
const del = <T>(path: string) => request<T>("DELETE", path);

/** Reply from write endpoints that return nothing else. */
type Ok = { ok: boolean };

// ---- session (/api/me, /api/auth/*) ----
export const getMe = () => get<{ user: User | null }>("/me");
export const login = (email: string, password: string) => post<{ user: User }>("/auth/login", { email, password });
export const register = (b: { email: string; display_name: string; password: string; home_postal_code?: string }) =>
  post<{ user: User }>("/auth/register", b);
export const logout = () => post<Ok>("/auth/logout");

// ---- discovery (home page and search) ----
/** Cuisines and tags for dropdowns, plus site-wide totals. */
export const getMeta = () => get<Meta>("/meta");
/** Every centre with today's open/closed status. */
export const getCentres = () => get<{ centres: CentreToday[] }>("/centres");
/** Filtered, sorted stall list (at most 50). No filters = browse the top 50. */
export const getStalls = (q: { q?: string; cuisine?: string; grade?: string; open?: string; sort?: string }) =>
  get<{ results: StallCard[]; sort: StallSort }>("/stalls", q);
/** Stalls within a radius of an address, or of lat/lon from the browser. The server geocodes the address. */
export const getNearby = (q: { address?: string; lat?: string; lon?: string; radius?: string }) => get<NearbyResult>("/nearby", q);
/** Full-text search across stall names, dishes and review text. */
export const search = (q: string) => get<SearchResult>("/search", { q });

// ---- centre / stall (reviews live in MongoDB, scores in MariaDB; the API joins them) ----
export const getCentre = (id: string, sort?: string) => get<CentreDetail>(`/centres/${id}`, { sort });
export const getStall = (id: string) => get<StallDetail>(`/stalls/${id}`);
export const getReviews = (id: string, page: number) => get<ReviewPage>(`/stalls/${id}/reviews`, { page });
/** Creates the user's review, or edits it if they already have one for this stall. */
export const postReview = (id: string | number, b: { score: number; title?: string; body: string; dish_tags: string[] }) =>
  post<{ review: Review }>(`/stalls/${id}/review`, b);
/** Reply to a review, or to another reply when `parent_reply_id` is given (threads nest). */
export const postReply = (reviewId: string, body: string, parent_reply_id?: string) =>
  post<Ok>(`/reviews/${reviewId}/replies`, parent_reply_id ? { body, parent_reply_id } : { body });
export const deleteReview = (reviewId: string) => del<Ok>(`/reviews/${reviewId}`);
/** One URL, two verbs: PUT adds the favourite, DELETE removes it. */
export const setFavourite = (id: string | number, on: boolean) =>
  request<{ is_favourite: boolean }>(on ? "PUT" : "DELETE", `/stalls/${id}/favourite`);
export const addTag = (id: string | number, tag_id: number) => post<{ tags: string[] }>(`/stalls/${id}/tags`, { tag_id });

// ---- pre-orders ----
/** Upcoming collection slots for one stall. */
export const getSlots = (id: string) =>
  get<{ stall: { stall_id: number; stall_name: string; centre_name: string }; slots: Slot[] }>(`/stalls/${id}/slots`);
/** One slot plus the dishes that can be pre-ordered in it. */
export const getSlot = (id: string) => get<SlotDetail>(`/slots/${id}`);
/** Books a pre-order. The stored procedure sp_book_preorder rejects full slots with a 400. */
export const bookPreorder = (slotId: string, items: { dish_id: number; quantity: number }[]) =>
  post<{ preorder_id: number }>(`/slots/${slotId}/preorders`, { items });
export const getMyPreorders = () => get<{ preorders: Preorder[] }>("/me/preorders");
export const cancelPreorder = (id: number) => post<Ok>(`/me/preorders/${id}/cancel`);

// ---- insights (read-only reports) ----
export const getHygiene = () => get<{ rows: HygieneRow[] }>("/insights/hygiene");
export const getTop = () => get<{ refreshed_at: string | null; rows: (StallCard & { rank: number })[] }>("/insights/top");
export const getBestPerCentre = () => get<{ rows: BestPerCentreRow[] }>("/insights/centres");
export const getWeather = () => get<{ day: string; rows: RainRow[] }>("/insights/weather");
/** Admin only: rebuilds the leaderboard table behind getTop (sp_refresh_stall_scores). */
export const refreshTop = () => post<{ refreshed_at: string }>("/insights/refresh");

// ---- admin (role admin; stall owners may use the slot endpoints) ----
export const adminStalls = (q?: string) => get<{ stalls: AdminStallRow[] }>("/admin/stalls", { q });
export const adminCreateStall = (b: StallInput) => post<{ stall_id: number }>("/admin/stalls", b);
export const adminStall = (id: string) => get<AdminStallDetail>(`/admin/stalls/${id}`);
/** Partial update: the server merges these fields onto the current row. */
export const adminUpdateStall = (id: string, b: StallInput) => patch<Ok>(`/admin/stalls/${id}`, b);
export const adminDeactivate = (id: string | number) => post<Ok>(`/admin/stalls/${id}/deactivate`);
export const adminRecordGrade = (id: string, b: { hygiene_grade: Grade; demerit_points: number; awarded_on: string }) =>
  post<Ok>(`/admin/stalls/${id}/grade`, b);
export const adminMenu = (id: string) => get<AdminMenu>(`/admin/stalls/${id}/menu`);
/** Upsert: adds the dish to the menu, or updates it if it is already there. */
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
/** Cross-store check: MariaDB ratings with no MongoDB review, and MongoDB reviews with no rating. */
export const adminConsistency = () => get<ConsistencyReport>("/admin/consistency");
/** Fixes what adminConsistency found: unlinks orphan ratings and deletes orphan reviews. */
export const adminRepair = () => post<{ sql_cleared: number; mongo_deleted: number }>("/admin/consistency");
