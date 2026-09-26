// types.ts: TypeScript shapes of the JSON the API returns (see docs/api.md).
//
// These are compile-time only: they describe what the Flask API sends and let the editor
// catch typos, but nothing checks them at runtime. If an endpoint changes, update both
// docs/api.md and this file. Conventions: dates and timestamps are ISO strings (format
// them with fmtDay / fmtDateTime in ui.tsx); prices and scores are numbers; `| null` marks
// a column that can be empty in the database; MongoDB ids (review_id, reply_id) are strings.

/** Account roles. Admin and stall_owner can open the back office. */
export type Role = "member" | "moderator" | "stall_owner" | "admin";
/** NEA hygiene grade; A is best. */
export type Grade = "A" | "B" | "C" | "D";

/** The logged-in user, from GET /api/me. */
export interface User {
  user_id: number;
  email: string;
  display_name: string;
  role: Role;
}

/** A photo with its credit line. `thumb` is a smaller copy for tables; `source` links to the original. */
export interface Photo {
  url: string;
  thumb: string;
  caption: string | null;
  source: string | null;
  credit: string | null;
}

/**
 * One stall as it appears in any list (search results, centre page, leaderboard).
 * `raw_mean` is the plain average score; `cheapest_dish` is the lowest menu price.
 */
export interface StallCard {
  stall_id: number;
  stall_name: string;
  unit_number: string;
  centre_id: number;
  centre_name: string;
  cuisine_name: string | null;
  hygiene_grade: Grade | null;
  raw_mean: number | null;
  review_count: number;
  cheapest_dish: number | null;
  centre_open_today: boolean;
  photo: Photo | null;
}

/** Sort keys the API accepts. "rank" = rating weighted by number of reviews. */
export type StallSort = "rank" | "rating" | "reviews" | "grade" | "price" | "name";

/** Cuisines form a tree; `depth` is the level (for indenting) and `breadcrumb` the full path. */
export interface Cuisine { cuisine_id: number; name: string; depth: number; breadcrumb: string }
export interface Tag { tag_id: number; label: string; category: string }
export interface Meta { cuisines: Cuisine[]; tags: Tag[]; totals: { stalls: number; centres: number } }

/** A centre with today's status. `reason` and `ends_on` explain a closure. */
export interface CentreToday {
  centre_id: number;
  name: string;
  status: "open" | "closed";
  reason: string | null;
  ends_on: string | null;
  active_stalls: number;
  next_closure_on: string | null;
}

/**
 * Result of GET /api/nearby. `origin.label` is the typed address, or "your location" when
 * browser coordinates were used, so the page never has to show the coordinates themselves.
 */
export interface NearbyResult { origin: { label: string }; radius: number; results: (StallCard & { metres: number })[] }

export interface SearchResult {
  stalls: StallCard[];
  dishes: { dish_id: number; name: string; romanised_name: string | null; stalls: number }[];
  reviews: { review_id: string; stall_id: number; stall_name: string; score: number; title: string | null; body: string; created_at: string }[];
}

export interface Closure { closure_id?: number; starts_on: string; ends_on: string; reason: string; remarks: string | null }

export interface CentreDetail {
  centre: {
    centre_id: number; name: string; address_myenv: string; postal_code: string; description: string | null;
    is_sheltered: boolean; no_of_food_stalls: number; no_of_market_stalls: number; built: string | null; maps_url: string | null;
  };
  status: { status: "open" | "closed"; reason: string | null; starts_on: string | null; ends_on: string | null; active_stalls: number; next_closure_on: string | null };
  photos: Photo[];
  closures: Closure[];
  stalls: (StallCard & { rank_in_centre: number })[];
  sort: StallSort;
}

/** A reply to a review. Replies can have replies, to any depth (a recursive type). */
export interface Reply { reply_id: string; author: string; body: string; created_at: string; replies: Reply[] }

/**
 * A review document from MongoDB, joined with its MariaDB score. `edit_history` keeps
 * earlier versions of the body; `can_delete` is worked out by the server for the current user.
 */
export interface Review {
  review_id: string;
  user_id: number;
  author: string;
  score: number;
  title: string | null;
  body: string;
  dish_tags: string[];
  photos: { url: string; caption?: string | null }[];
  helpful_votes: number;
  created_at: string;
  updated_at: string | null;
  edit_history: { edited_at: string; previous_body: string }[];
  replies: Reply[];
  can_delete: boolean;
}

/** A dish on a stall's menu, with that stall's price. */
export interface MenuItem { dish_id: number; name: string; romanised_name: string | null; price: number; is_signature: boolean; is_available: boolean }
export type Day = "mon" | "tue" | "wed" | "thu" | "fri" | "sat" | "sun";

/**
 * Everything on a stall page (GET /api/stalls/:id). `hours` maps each day to a list of
 * [opens, closes] pairs; `open_now` is null when hours are unknown. `my_review` is the
 * logged-in user's own review, if any.
 */
export interface StallDetail {
  stall: StallCard & {
    grade_awarded_on: string | null; demerit_points: number | null; is_suspended: boolean; is_active: boolean;
    favourite_count: number; tags: string[];
  };
  photos: Photo[];
  menu: MenuItem[];
  top_dishes: { name: string; mentions: number }[];
  hours: Record<Day, [string, string][]> | null;
  today: Day;
  open_now: boolean | null;
  grades: { awarded_on: string; hygiene_grade: Grade; demerit_points: number }[];
  is_favourite: boolean;
  my_review: Review | null;
}

/** One page of reviews, newest first, 10 per page. */
export interface ReviewPage { reviews: Review[]; page: number; pages: number; total: number }

/** A pre-order collection window. `seats_left` = capacity - booked. */
export interface Slot { slot_id: number; opens_at: string; closes_at: string; capacity: number; booked: number; seats_left: number; is_full: boolean }
export interface SlotDetail {
  slot: Slot & { stall_id: number; stall_name: string };
  menu: { dish_id: number; name: string; price: number }[];
}

export interface Preorder {
  preorder_id: number; stall_id: number; stall_name: string; centre_name: string; opens_at: string; closes_at: string;
  status: "pending" | "confirmed" | "collected" | "cancelled" | string;
  total_amount: number; placed_at: string; items: { name: string; quantity: number; unit_price: number }[];
}

// ---- insights ----
/** One row per NEA grade: how stalls with that grade are rated. */
export interface HygieneRow { hygiene_grade: Grade; stalls: number; ratings: number; mean_score: number | null; sd_score: number | null; median_score: number | null; mean_demerits: number | null }
export interface BestPerCentreRow { stall_id: number; stall_name: string; centre_id: number; centre_name: string; hygiene_grade: Grade | null; raw_mean: number | null; review_count: number }
export interface RainRow { hour: string; rain_mm: number; stations: number }

// ---- admin ----
// Admin types mirror raw table rows more closely than the public ones above.
export interface AdminStallRow { stall_id: number; name: string; unit_number: string; centre_name: string; cuisine_name: string | null; hygiene_grade: Grade | null; is_active: boolean }
export interface AdminStall {
  stall_id: number; centre_id: number; cuisine_id: number | null; unit_number: string; name: string;
  trade_type: string | null; monthly_rental: number | null; is_active: boolean;
  hygiene_grade: Grade | null; demerit_points: number | null; grade_awarded_on: string | null;
}
/** Body for creating or updating a stall. Optional fields may be left out on update. */
export interface StallInput {
  centre_id: number; cuisine_id?: number | null; unit_number: string; name: string;
  trade_type?: string | null; monthly_rental?: number | null; is_active?: boolean;
}
export interface AdminStallDetail {
  stall: AdminStall;
  centres: { centre_id: number; name: string }[];
  cuisines: Cuisine[];
  grades?: { awarded_on: string; hygiene_grade: Grade; demerit_points: number; recorded_at?: string }[];
}
export interface Dish { dish_id: number; name: string; romanised_name: string | null; description: string | null }
export interface DishInput { name: string; romanised_name?: string | null; description?: string | null }
export interface AdminMenu { stall: AdminStall; menu: MenuItem[]; dishes: Dish[] }
export interface AdminSlot { slot_id: number; opens_at: string; closes_at: string; capacity: number; booked: number; is_future: boolean }
/**
 * Cross-database check. `sql_orphans`: MariaDB ratings pointing at a missing MongoDB review.
 * `mongo_orphans`: MongoDB reviews with no matching MariaDB rating.
 */
export interface ConsistencyReport {
  sql_orphans: { rating_id: number; user_id: number; stall_id: number; review_doc_id: string }[];
  mongo_orphans: { _id: string; user_id: number; stall_id: number; rating_ref: number | null }[];
  checked_sql: number;
  checked_mongo: number;
}
