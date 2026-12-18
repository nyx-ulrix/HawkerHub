# HawkerHub JSON API

The Flask backend (`app/`) serves this API under `/api` and, in production, the built React app
(`web/dist`) for every other path (SPA fallback to `index.html`). In development, Vite serves the
React app on :5173 and proxies `/api` to Flask on :5000.

Conventions

- JSON in, JSON out. Dates are ISO strings (`2026-09-25`), timestamps ISO with offset. Decimals
  (prices, scores) are JSON numbers. MongoDB ObjectIds are 24-char hex strings.
- Auth is a Flask session cookie (HttpOnly, SameSite=Lax). `POST /api/auth/login` sets it.
- Demo accounts: `demo@hawkerhub.sg` (member), `moderator@hawkerhub.sg` and `admin@hawkerhub.sg` are
  public and read-only. Any write from their session (anything but GET outside `/api/auth/*`) answers
  403 `{"error": "...", "code": "DEMO_READ_ONLY"}` (one `before_request` guard in app/__init__.py).
  The React app keeps a demo visitor's changes in the tab instead (web/src/demo.ts).
- Errors: `{"error": "human readable message"}` with 400 (validation, SIGNAL 45000 business rule,
  CHECK/duplicate/FK violation), 401 (not logged in), 403 (wrong role), 404, 409 (conflict), 503 (a
  database is not running). The message is what the UI shows: a plain sentence describing the problem,
  never an error code, a constraint name, a stack trace or SQL (rule texts: `RULES` in app/__init__.py).
- Coordinates never appear in the UI; they may appear in payloads only where noted.
- `photo` = `{url, thumb, caption, source, credit} | null` — the stall's representative image
  (`stall_profiles.photos[0]`).

## Session

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/me` | – | `{user: {user_id, email, display_name, role, demo} \| null}` |
| POST | `/api/auth/login` | `{email, password}` | `{user}` / 400 "Wrong email or password." |
| POST | `/api/auth/register` | `{email, display_name, password, home_postal_code?}` | `{user}` (logged in) / 400 |
| POST | `/api/auth/demo` | `{role: member\|moderator\|admin}` | `{user}` with `demo: true` (read-only session) / 404 if the data is not loaded |
| POST | `/api/auth/logout` | – | `{ok: true}` |

## Discovery

| Method | Path | Query | Response |
|---|---|---|---|
| GET | `/api/meta` | – | `{cuisines: [{cuisine_id, name, depth, breadcrumb}], tags: [{tag_id, label, category}], totals: {stalls, centres}}` |
| GET | `/api/centres` | – | `{centres: [{centre_id, name, status: "open"\|"closed", reason, ends_on, active_stalls, next_closure_on, photo}]}` (photo: the centre's first photo) |
| GET | `/api/stalls` | `q, cuisine, grade, open=1, sort=rank\|rating\|reviews\|grade\|price\|name` | `{results: [StallCard], sort}` — at most 50; stalls whose name matches `q` first |
| GET | `/api/nearby` | `address` or `lat&lon`, `radius` (500/1000/2000/5000) | `{origin: {label}, radius, results: [StallCard + {metres}]}` / 400 "Could not find '...'" |
| GET | `/api/search` | `q` | `{stalls: [StallCard], dishes: [{dish_id, name, romanised_name, stalls}], reviews: [{review_id, stall_id, stall_name, score, title, body, created_at, photo}]}` (photo: the stall's) |

`StallCard` = `{stall_id, stall_name, unit_number, centre_id, centre_name, cuisine_name, hygiene_grade,
raw_mean, review_count, cheapest_dish, centre_open_today, photo}`.

## Centre

`GET /api/centres/:id?sort=rank|rating|reviews|grade|name` →

```json
{"centre": {"centre_id", "name", "address_myenv", "postal_code", "description", "is_sheltered",
            "no_of_food_stalls", "no_of_market_stalls", "built": "1935" | null, "maps_url": null | "..."},
 "status": {"status", "reason", "starts_on", "ends_on", "active_stalls", "next_closure_on"},
 "photos": [photo],                       // Google Maps photos if fetched, else the NEA photo
 "closures": [{"starts_on", "ends_on", "reason", "remarks"}],
 "stalls": [StallCard + {"rank_in_centre"}], "sort": "rank"}
```

## Stall

`GET /api/stalls/:id` →

```json
{"stall": StallCard + {"grade_awarded_on", "demerit_points", "is_suspended", "is_active", "favourite_count", "tags": ["..."]},
 "photos": [photo],
 "menu": [{"dish_id", "name", "romanised_name", "price", "is_signature", "is_available"}],
 "top_dishes": [{"name", "mentions"}],
 "hours": {"mon": [["06:30","14:00"]], ..., "sun": []} | null, "today": "thu", "open_now": true | false | null,
 "grades": [{"awarded_on", "hygiene_grade", "demerit_points"}],
 "is_favourite": false, "my_review": null | Review}
```

`GET /api/stalls/:id/reviews?page=1` → `{reviews: [Review], page, pages, total}` (newest first, 10 per page)

`Review` = `{review_id, user_id, author, score, title, body, dish_tags, photos, helpful_votes, created_at,
updated_at, edit_history: [{edited_at, previous_body}], replies: [Reply], can_delete}`;
`Reply` = `{reply_id, author, body, created_at, replies: [Reply]}` (nested to any depth).

| Method | Path | Body | Response | Role |
|---|---|---|---|---|
| POST | `/api/stalls/:id/review` | `{score 1-5, title?, body, dish_tags: [name]}` | `{review}` — creates or edits the user's review (cross-store protocol in `app/reviews.py`) | member |
| POST | `/api/reviews/:oid/replies` | `{body, parent_reply_id?}` | `{ok}` | member |
| DELETE | `/api/reviews/:oid` | – | `{ok}` (author, moderator or admin) | member |
| PUT / DELETE | `/api/stalls/:id/favourite` | – | `{is_favourite}` | member |
| POST | `/api/stalls/:id/tags` | `{tag_id}` | `{tags: [label]}` / 400 "This stall is already tagged with that." | member |

## Pre-orders

| Method | Path | Body | Response | Role |
|---|---|---|---|---|
| GET | `/api/stalls/:id/slots` | – | `{stall: {stall_id, stall_name, centre_name, photo}, slots: [{slot_id, opens_at, closes_at, capacity, booked, seats_left, is_full}]}` (future only) | – |
| GET | `/api/slots/:id` | – | `{slot: {slot_id, stall_id, stall_name, centre_name, opens_at, closes_at, capacity, booked, seats_left, is_full, is_future}, menu: [{dish_id, name, price}]}` (available dishes) | – |
| POST | `/api/slots/:id/preorders` | `{items: [{dish_id, quantity}]}` | `{preorder_id}` / 400 "Slot is full" etc. (`sp_book_preorder`) | member |
| GET | `/api/me/preorders` | – | `{preorders: [{preorder_id, stall_id, stall_name, centre_name, opens_at, closes_at, status, total_amount, placed_at, items: [{name, quantity, unit_price}]}]}` | member |
| POST | `/api/me/preorders/:id/cancel` | – | `{ok}` (`sp_cancel_preorder`) | member |

## Insights

| Method | Path | Response |
|---|---|---|
| GET | `/api/insights/hygiene` | `{rows: [{hygiene_grade, stalls, ratings, mean_score, sd_score, median_score, mean_demerits}]}` |
| GET | `/api/insights/top` | `{refreshed_at, rows: [StallCard + {rank}]}` (20, from `mv_stall_scores`) |
| GET | `/api/insights/centres` | `{rows: [{stall_id, stall_name, centre_id, centre_name, hygiene_grade, raw_mean, review_count, photo}]}` (best stall per centre) |
| GET | `/api/insights/weather` | `{day: "2026-09-21", rows: [{hour: "07:00", rain_mm, stations}]}` |
| POST | `/api/insights/refresh` | `{refreshed_at}` — admin only (`sp_refresh_stall_scores`) |

## Admin (role admin; stall slots also stall_owner)

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/admin/stalls?q=` | – | `{stalls: [{stall_id, name, unit_number, centre_name, cuisine_name, hygiene_grade, is_active}]}` |
| POST | `/api/admin/stalls` | `{centre_id, cuisine_id?, unit_number, name, trade_type?, monthly_rental?, is_active?}` | `{stall_id}` |
| GET | `/api/admin/stalls/:id` | – | `{stall, centres: [{centre_id, name}], cuisines}` — `stall` = the raw row `{stall_id, centre_id, cuisine_id, unit_number, name, licence_no, hygiene_grade, grade_awarded_on, demerit_points, suspension_start, suspension_end, trade_type, monthly_rental, tender_awarded_on, is_active, grades: [{awarded_on, hygiene_grade, demerit_points}]}` |
| PATCH | `/api/admin/stalls/:id` | any of the same fields (partial; merged onto the current row) | `{ok}` |
| POST | `/api/admin/stalls/:id/deactivate` | – | `{ok}` |
| POST | `/api/admin/stalls/:id/grade` | `{hygiene_grade, demerit_points, awarded_on}` | `{ok}` (`sp_record_grade`) |
| GET | `/api/admin/stalls/:id/menu` | – | `{stall, menu, dishes}` |
| PUT | `/api/admin/stalls/:id/menu/:dish_id` | `{price, is_signature, is_available}` | `{ok}` (upsert) |
| DELETE | `/api/admin/stalls/:id/menu/:dish_id` | – | `{ok}` |
| GET / POST | `/api/admin/stalls/:id/slots` | `{opens_at, closes_at, capacity}` | `{slots}` / `{slot_id}` (`sp_add_slot`, overlap -> 400) |
| GET / POST | `/api/admin/dishes` | `{name, romanised_name?, description?}` | `{dishes}` / `{dish_id}` |
| PATCH | `/api/admin/dishes/:id` | any of the same (partial) | `{ok}` |
| GET | `/api/admin/centres` | – | `{centres}` |
| GET / POST | `/api/admin/centres/:id/closures` | `{starts_on, ends_on, reason, remarks?}` | `{centre, closures}` / `{closure_id}` (`sp_add_closure`) |
| GET / POST | `/api/admin/consistency` | – | `{sql_orphans: [{rating_id, user_id, stall_id, review_doc_id}], mongo_orphans: [{_id, user_id, stall_id, rating_ref}], checked_sql, checked_mongo}` / POST repairs: `{sql_cleared, mongo_deleted}` |

## Implementation notes (what the tables do not say)

- Flags are JSON booleans: `centre_open_today`, `is_active`, `is_suspended`, `is_signature`,
  `is_available`, `is_full`, `is_sheltered`. Timestamps: MariaDB values carry `+08:00`, MongoDB values
  (review / reply / edit times) carry `+00:00`; both are ISO 8601, so `new Date(...)` handles either.
- `GET /api/stalls` with no filters lists the top 50 by `sort` (browse). Unknown `sort` falls back to `rank`.
- `GET /api/nearby`: `lat&lon` wins over `address`; `origin.label` is the address text, or
  `"your location"` for coordinates. At most 50 results, nearest first. 400 for a radius outside
  500/1000/2000/5000 or when neither an address nor lat and lon is given.
- Centre: `built` is a 4-digit year string; each closure also has `closure_id`.
- Stall: `open_now` is false when the stall's hours say open but its centre is closed today;
  `top_dishes` lists only dishes mentioned in at least one review. `menu` items and review
  `photos` may carry extra fields (review photos: `{url, caption, width, height, bytes}`).
- `POST /api/stalls/:id/review`: 400 "A score and a review body are required." when either is missing.
  `POST /api/reviews/:oid/replies`: 400 for an empty body, 404 for an unknown review or `parent_reply_id`.
  `DELETE /api/reviews/:oid`: 403 when the user is neither the author nor a moderator/admin.
- Register: 400 "That email is already registered." / "That display name is taken." for duplicates.
- Admin stall slots: `opens_at` / `closes_at` are ISO datetimes; without an offset they are Singapore
  time (what `<input type="datetime-local">` sends). Menu PUT: `is_available` defaults to true.
  Closures GET: `centre` = `{centre_id, name}`; `reason` defaults to `cleaning`.
- 401 is "Please log in first.", 403 "You do not have permission for that.". A database error the API
  does not recognise is a 500 with a generic message (logged server-side); a database that is not
  running gives 503 "Can't reach the database…". The app starts the local databases itself on startup.
