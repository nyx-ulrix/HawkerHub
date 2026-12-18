// Shapes of the JSON the API returns (see docs/api.md). Dates are ISO strings.

// These types are compile-time only: TypeScript trusts that the server sends these shapes and does not
// check them at runtime. When an endpoint changes in app/routes.py or app/admin.py, update the type here
// and the matching entry in docs/api.md together.

/** Admin and stall_owner can open the back office. */
export type Role = "member" | "moderator" | "stall_owner" | "admin";
/** NEA hygiene grade; A is best. */
export type Grade = "A" | "B" | "C" | "D";

/** The logged-in user, from GET /api/me. */
export interface User {
  user_id: string; // CHAR(36) UUID
  email: string;
  display_name: string;
  role: Role;
  /** A public demo account: the server refuses its writes, and the app keeps them in this tab (demo.ts). */
  demo?: boolean;
}

/** `thumb` is a smaller copy; `source` links to the original. */
export interface Photo {
  url: string;
  thumb: string;
  caption: string | null;
  source: string | null;
  credit: string | null;
}

// The common stall shape every list uses (search, centre, leaderboard), so one row component can show any of them.
// It joins MariaDB columns (grade, rating summary, cheapest dish) with the first photo from MongoDB.
/** One stall in any list. `raw_mean` is the plain average score. */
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

/** Cuisines form a tree; `depth` is the level, `breadcrumb` the full path. */
export interface Cuisine { cuisine_id: number; name: string; depth: number; breadcrumb: string }
export interface Tag { tag_id: number; label: string; category: string }
export interface Meta { cuisines: Cuisine[]; tags: Tag[]; totals: { stalls: number; centres: number } }

/** A centre with today's status. */
export interface CentreToday {
  centre_id: number;
  name: string;
  status: "open" | "closed";
  reason: string | null;
  ends_on: string | null;
  active_stalls: number;
  next_closure_on: string | null;
  photo: Photo | null;
}

/** `origin.label` is the typed address or "your location", never coordinates. */
export interface NearbyResult { origin: { label: string }; radius: number; results: (StallCard & { metres: number })[] }

export interface SearchResult {
  stalls: StallCard[];
  dishes: { dish_id: number; name: string; romanised_name: string | null; stalls: number }[];
  reviews: { review_id: string; stall_id: number; stall_name: string; score: number; title: string | null; body: string; created_at: string; photo: Photo | null }[];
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

/** Replies nest to any depth. */
export interface Reply { reply_id: string; author: string; body: string; created_at: string; replies: Reply[] }

// review_id is the MongoDB ObjectId as a hex string; score comes from the MariaDB rating row it links to.
/** A MongoDB review joined with its MariaDB score. */
export interface Review {
  review_id: string;
  user_id: string; // CHAR(36) UUID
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

/** GET /api/stalls/:id. `hours` maps each day to [opens, closes] pairs. */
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

/** Newest first, 10 per page. */
export interface ReviewPage { reviews: Review[]; page: number; pages: number; total: number }

/** A pre-order collection window. */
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
export interface HygieneRow { hygiene_grade: Grade; stalls: number; ratings: number; mean_score: number | null; sd_score: number | null; median_score: number | null; mean_demerits: number | null }
export interface BestPerCentreRow { stall_id: number; stall_name: string; centre_id: number; centre_name: string; hygiene_grade: Grade | null; raw_mean: number | null; review_count: number; photo: Photo | null }
export interface RainRow { hour: string; rain_mm: number; stations: number }

// ---- admin ----
export interface AdminStallRow { stall_id: number; name: string; unit_number: string; centre_name: string; cuisine_name: string | null; hygiene_grade: Grade | null; is_active: boolean }
export interface AdminStall {
  stall_id: number; centre_id: number; cuisine_id: number | null; unit_number: string; name: string;
  trade_type: string | null; monthly_rental: number | null; is_active: boolean;
  hygiene_grade: Grade | null; demerit_points: number | null; grade_awarded_on: string | null;
}
/** Body for creating or updating a stall. */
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
// Mirrors find_orphans() in hawkerhub/consistency.py: the two ways a review can be half written across the stores.
/** Ratings with a missing review (`sql_orphans`) and reviews with no rating (`mongo_orphans`). */
export interface ConsistencyReport {
  sql_orphans: { rating_id: number; user_id: string; stall_id: number; review_doc_id: string }[];
  mongo_orphans: { _id: string; user_id: string; stall_id: number; rating_ref: number | null }[];
  checked_sql: number;
  checked_mongo: number;
}
