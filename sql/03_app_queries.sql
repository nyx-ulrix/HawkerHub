-- ============================================================================
--  HawkerHub — every SQL statement the JSON API runs (MariaDB 11)
--  INF2003 Database Systems
--
--  This file is the single source of truth for the web application's SQL. app/queries.py reads it
--  once at import and exposes each block below by its name (queries.stall_search, ...); a name the
--  code asks for that is not in this file is an error, never a silent empty string.
--
--  Format: each block starts with a line `-- name: <identifier>`, followed by comment lines that
--  document it, followed by the SQL. The block ends at the next `-- name:` line. Comment lines are
--  dropped by the loader; everything else is the statement (a trailing `;` is stripped).
--
--  Placeholders
--    %s   a bound parameter (PyMySQL). Every value that comes from a request is bound this way;
--         nothing a user types is ever concatenated into SQL.
--    {}   only in the *_in blocks and stall_search_cuisine: replaced by the right number of %s
--         placeholders ("%s,%s,%s") for an IN list, so the values themselves are still bound.
--
--  Fragments: the stall search is assembled from the constant fragments in section 2
--  (stall_search + WHERE fragments joined with AND + ORDER BY one whitelisted sort_* block +
--  stall_search_limit). Only fragments from this file are ever joined, so the assembled text is
--  always one of a fixed, finite set of statements.
--
--  Stored procedures the API calls with cursor.callproc (defined in sql/01_schema.sql, part 3):
--    sp_upsert_rating, sp_book_preorder, sp_cancel_preorder, sp_record_grade, sp_add_slot,
--    sp_add_closure, sp_refresh_stall_scores, sp_cuisine_descendants, sp_stalls_near.
--  Their OUT parameters are read back with the out_* blocks.
--
--  These statements need parameters, so this file is documentation plus the loader's input, not a
--  script to pipe into the mariadb client. To try one by hand, substitute values for %s, e.g.
--      .localdb\mariadb\bin\mariadb -h127.0.0.1 -P3307 -uhawkerhub -phawkerhub hawkerhub
--
--  Sections: 1 session · 2 discovery · 3 centre · 4 stall · 5 pre-orders · 6 insights · 7 admin
-- ============================================================================


-- ============================================================================
-- 1. SESSION (login, register)
-- ============================================================================

-- name: user_by_email
-- Login lookup. Parameter: email. app_user.email has a case-insensitive collation
-- (utf8mb4_general_ci) and the UNIQUE index uq_user_email, so "Demo@HawkerHub.sg" finds the same
-- row with one index probe. The bcrypt hash is compared in Python (bcrypt.checkpw), never in SQL.
SELECT user_id, email, password_hash, display_name, role
  FROM app_user
 WHERE email = %s;

-- name: user_insert
-- Register. Parameters: email, bcrypt hash, display_name, home_postal_code (or NULL).
-- user_id comes from the column default (UUID()), role defaults to 'member'. The constraints do the
-- validation: uq_user_email / uq_user_display_name (1062), ck_user_email_shape, ck_user_postal and
-- ck_user_hash_not_plain (4025: a plaintext password can never be stored).
INSERT INTO app_user (email, password_hash, display_name, home_postal_code)
VALUES (%s, %s, %s, %s);

-- name: user_touch_login
-- Record the time of a successful login. Parameter: user_id (primary key).
UPDATE app_user SET last_login_at = NOW() WHERE user_id = %s;

-- name: user_names_in
-- Display names for the authors of a page of reviews and their replies (the review documents in
-- MongoDB carry only user_id). {} = one %s per user id; primary-key lookups.
SELECT user_id, display_name FROM app_user WHERE user_id IN ({});


-- ============================================================================
-- 2. DISCOVERY (filters, centre list, stall search, near me, keyword search)
-- ============================================================================

-- name: totals
-- Headline counts for the home page: active stalls and hawker centres. Two index-only COUNTs
-- (ix_stall_centre_active covers is_active).
SELECT (SELECT COUNT(*) FROM stall WHERE is_active = 1) AS stalls,
       (SELECT COUNT(*) FROM hawker_centre)             AS centres;

-- name: cuisine_tree
-- The cuisine filter: every cuisine with its depth and breadcrumb ("Chinese > Hainanese"), from the
-- recursive view v_cuisine_tree. Ordered so each root is followed by its subtree.
SELECT cuisine_id, name, depth, breadcrumb
  FROM v_cuisine_tree
 ORDER BY root_id, breadcrumb;

-- name: all_tags
-- The tag picker and the tag filter: every community tag with its category.
SELECT tag_id, label, category FROM tag ORDER BY category, label;

-- name: centres_today
-- Every hawker centre with today's status (open / closed, the closure reason and reopening date),
-- the number of active stalls and the next scheduled closure. Reads v_centre_status_today, which
-- LEFT JOINs the closure covering CURDATE() (ix_closure_centre) and counts stalls with
-- ix_stall_centre_active. Coordinates are deliberately not selected: they never reach the UI.
SELECT centre_id, name, status, reason, starts_on, ends_on, active_stalls, next_closure_on
  FROM v_centre_status_today
 ORDER BY name;

-- name: stall_search
-- Every stall card on the home page. Reads the v_stall_directory view (one row per stall with centre,
-- cuisine, hygiene grade, Bayesian score, favourite count and cheapest dish) and joins the stall
-- table again so the FULLTEXT fragments below can MATCH on s.name (a FULLTEXT index can only be
-- used on the base table, not through the view). The WHERE clause is stall_search_active plus any of
-- the stall_search_* filters, joined with AND; then ORDER BY [stall_search_name_first, ] sort_<key>;
-- then stall_search_limit.
SELECT d.* FROM v_stall_directory d JOIN stall s ON s.stall_id = d.stall_id

-- name: stall_search_active
-- Always applied: closed-down stalls (is_active = 0) never appear in search results.
d.is_active = 1

-- name: stall_search_name
-- Keyword filter. Parameters: the BOOLEAN MODE query twice (app/routes.py boolean_query turns
-- "chicken rice" into "+chicken* +rice*": every word required, prefix match, punctuation dropped).
-- A stall matches if its own name matches (FULLTEXT ix_stall_name_ft) OR it sells a dish whose name
-- or romanised name matches (FULLTEXT ix_dish_name_ft, then stall_dish via ix_stall_dish_dish).
(MATCH(s.name) AGAINST (%s IN BOOLEAN MODE)
 OR d.stall_id IN (SELECT sd.stall_id
                     FROM stall_dish sd JOIN dish di ON di.dish_id = sd.dish_id
                    WHERE MATCH(di.name, di.romanised_name) AGAINST (%s IN BOOLEAN MODE)))

-- name: stall_search_cuisine
-- Cuisine filter. {} = one %s per cuisine id: the chosen cuisine plus every descendant returned by
-- CALL sp_cuisine_descendants(root) (recursive CTE), so "Chinese" also finds Hainanese stalls.
-- Uses ix_stall_cuisine.
d.cuisine_id IN ({})

-- name: stall_search_grade
-- NEA hygiene grade filter. Parameter: 'A'..'D' (validated in Python first). Uses ix_stall_grade.
d.hygiene_grade = %s

-- name: stall_search_open
-- "Open today" filter: the view's centre_open_today flag is NOT EXISTS a closure window covering
-- CURDATE() for the stall's centre (ix_closure_centre).
d.centre_open_today = 1

-- name: stall_search_name_first
-- Leading ORDER BY term when there is a keyword. Parameter: the same BOOLEAN MODE query. Stalls
-- whose NAME matches sort before stalls that merely sell a matching dish, so "laksa" lists the laksa
-- stalls first and then everyone else who has laksa on the menu.
(MATCH(s.name) AGAINST (%s IN BOOLEAN MODE) > 0) DESC

-- name: sort_rank
-- Sort keys. The API accepts sort=rank|rating|reviews|grade|price|name and maps each to one of these
-- constant blocks (a whitelist: user input never reaches ORDER BY). Every key ends with the stall
-- name so the order is total and pages are stable.
-- rank: Bayesian score (v_stall_scores: a few 5-star reviews cannot beat a hundred 4.5s).
d.bayesian_score DESC, d.stall_name

-- name: sort_rating
-- rating: plain average score, more reviews first on a tie.
d.raw_mean DESC, d.review_count DESC, d.stall_name

-- name: sort_reviews
-- reviews: most reviewed first.
d.review_count DESC, d.stall_name

-- name: sort_grade
-- grade: A before D, ungraded stalls last (IS NULL sorts false = 0 first).
d.hygiene_grade IS NULL, d.hygiene_grade, d.stall_name

-- name: sort_price
-- price: cheapest available dish first, stalls without a menu last.
d.cheapest_dish IS NULL, d.cheapest_dish, d.stall_name

-- name: sort_name
-- Sorts by stall name, alphabetically.
d.stall_name

-- name: stall_search_limit
-- At most 50 cards per search; the UI asks the user to narrow the search rather than paginate.
LIMIT 50

-- name: stall_cards_in
-- Stall cards for a known list of stalls: the results of CALL sp_stalls_near (near me) and of the
-- FULLTEXT keyword search. {} = one %s per stall id; primary-key lookups through v_stall_directory.
-- The caller keeps its own order (distance or relevance).
SELECT d.* FROM v_stall_directory d WHERE d.stall_id IN ({});

-- name: centre_locate
-- Offline fallback for the near-me search when OneMap is unreachable or finds nothing: a hawker centre
-- by exact postal code or by part of its name. Parameters: the address text, then '%text%'.
-- The largest matching centre wins. The coordinates are used as the search origin only; the API never
-- returns them.
SELECT latitude, longitude
  FROM hawker_centre
 WHERE postal_code = %s OR name LIKE %s
 ORDER BY no_of_food_stalls DESC
 LIMIT 1;

-- name: ft_stalls
-- Keyword search, stalls: FULLTEXT ix_stall_name_ft in BOOLEAN MODE, most relevant first.
-- Parameters: the BOOLEAN MODE query twice (once for the score, once for the filter).
SELECT stall_id, name, MATCH(name) AGAINST (%s IN BOOLEAN MODE) AS relevance
  FROM stall
 WHERE MATCH(name) AGAINST (%s IN BOOLEAN MODE)
 ORDER BY relevance DESC
 LIMIT 20;

-- name: ft_dishes
-- Keyword search, dishes: FULLTEXT ix_dish_name_ft over (name, romanised_name), with the number of
-- stalls that sell each dish (ix_stall_dish_dish). Parameters: the BOOLEAN MODE query twice.
SELECT d.dish_id, d.name, d.romanised_name,
       MATCH(d.name, d.romanised_name) AGAINST (%s IN BOOLEAN MODE) AS relevance,
       (SELECT COUNT(*) FROM stall_dish sd WHERE sd.dish_id = d.dish_id) AS stalls
  FROM dish d
 WHERE MATCH(d.name, d.romanised_name) AGAINST (%s IN BOOLEAN MODE)
 ORDER BY relevance DESC
 LIMIT 20;

-- name: stall_names_in
-- Stall names for the review hits of the MongoDB $text search (the documents carry only stall_id).
-- {} = one %s per stall id; primary-key lookups.
SELECT stall_id, name FROM stall WHERE stall_id IN ({});


-- ============================================================================
-- 3. CENTRE PAGE
-- ============================================================================

-- name: centre
-- One hawker centre's facts. Parameter: centre_id (primary key). photo_url is the NEA photo, used
-- when no Google Maps photos were fetched for the centre. No coordinates, no geometry.
SELECT centre_id, name, address_myenv, postal_code, description, is_sheltered,
       no_of_food_stalls, no_of_market_stalls, photo_url
  FROM hawker_centre
 WHERE centre_id = %s;

-- name: centre_status
-- Today's status for one centre (see centres_today). Parameter: centre_id.
SELECT status, reason, starts_on, ends_on, active_stalls, next_closure_on
  FROM v_centre_status_today
 WHERE centre_id = %s;

-- name: centre_closures
-- Every closure window of one centre, oldest first. Parameter: centre_id. Uses ix_closure_centre
-- (centre_id, starts_on, ends_on), so the ORDER BY needs no sort.
SELECT closure_id, starts_on, ends_on, reason, remarks
  FROM centre_closure
 WHERE centre_id = %s
 ORDER BY starts_on;

-- name: centre_ranked
-- The stalls of one centre as cards, each with its rank inside the centre. Parameter: centre_id.
-- RANK() over the Bayesian score, computed on the one centre's rows: the same number as
-- v_stall_rank_in_centre.rank_in_centre (RANK() OVER (PARTITION BY centre_id ...)), but the filter is
-- applied before the window, so MariaDB ranks ~70 rows instead of every stall in Singapore
-- (measured ~20 ms vs ~100 ms). Sorting by the other keys is done in Python on these rows.
SELECT d.*, RANK() OVER (ORDER BY d.bayesian_score DESC) AS rank_in_centre
  FROM v_stall_directory d
 WHERE d.centre_id = %s AND d.is_active = 1
 ORDER BY rank_in_centre, d.stall_name;


-- ============================================================================
-- 4. STALL PAGE, REVIEWS, FAVOURITES, TAGS
-- ============================================================================

-- name: stall_dir
-- One stall's directory row (card fields plus grade date, demerits, suspension flag, favourites).
-- Parameter: stall_id. Also used as the existence check before every write to a stall.
SELECT * FROM v_stall_directory WHERE stall_id = %s;

-- name: stall_menu
-- A stall's full menu, signature dishes first. Parameter: stall_id. stall_dish primary key
-- (stall_id, dish_id) gives the rows; dish by primary key.
SELECT d.dish_id, d.name, d.romanised_name, d.description, sd.price, sd.is_signature, sd.is_available
  FROM stall_dish sd JOIN dish d ON d.dish_id = sd.dish_id
 WHERE sd.stall_id = %s
 ORDER BY sd.is_signature DESC, d.name;

-- name: stall_grades
-- The stall's NEA grade history, newest first. Parameter: stall_id. Uses ix_grade_hist_stall
-- (stall_id, awarded_on DESC), an index in exactly this order.
SELECT awarded_on, hygiene_grade, demerit_points
  FROM stall_grade_history
 WHERE stall_id = %s
 ORDER BY awarded_on DESC;

-- name: stall_tags
-- The tags on one stall. Parameter: stall_id (stall_tag primary key prefix).
SELECT t.tag_id, t.label, t.category
  FROM stall_tag st JOIN tag t ON t.tag_id = st.tag_id
 WHERE st.stall_id = %s
 ORDER BY t.label;

-- name: tag_add
-- Tag a stall. Parameters: stall_id, tag_id, the tagging user's id (provenance). The composite
-- primary key (stall_id, tag_id) refuses a duplicate (1062, shown as "already tagged"); the foreign
-- keys refuse an unknown tag (1452).
INSERT INTO stall_tag (stall_id, tag_id, tagged_by) VALUES (%s, %s, %s);

-- name: is_favourite
-- Has this user saved this stall? Parameters: user_id, stall_id (favourite primary key).
SELECT 1 FROM favourite WHERE user_id = %s AND stall_id = %s;

-- name: favourite_add
-- Save a stall. Parameters: user_id, stall_id. INSERT IGNORE makes PUT idempotent: saving twice is
-- not an error.
INSERT IGNORE INTO favourite (user_id, stall_id) VALUES (%s, %s);

-- name: favourite_del
-- Unsave a stall. Parameters: user_id, stall_id. Deleting a missing row is not an error either.
DELETE FROM favourite WHERE user_id = %s AND stall_id = %s;

-- name: out_rating_id
-- OUT parameter of CALL sp_upsert_rating(user, stall, score, review_doc_id, @rating_id): the id of the
-- rating row (new or updated), stored in the MongoDB review as rating_ref (cross-store link, step 2 of
-- the protocol in app/reviews.py). PyMySQL names the OUT variable @_<procedure>_<position>.
SELECT @_sp_upsert_rating_4 AS rating_id;

-- name: rating_delete_by_doc
-- Step 2 of deleting a review: remove the rating row that points at the (already deleted) MongoDB
-- document. Parameter: the ObjectId hex. Uses ix_rating_doc.
DELETE FROM rating WHERE review_doc_id = %s;


-- ============================================================================
-- 5. PRE-ORDERS
-- ============================================================================

-- name: stall_slots
-- A stall's future collection slots with seats left. Parameter: stall_id. Reads v_slot_availability
-- (seats_left = capacity - booked, is_full, is_future = opens_at > NOW()); rows come from
-- ix_slot_stall_window (stall_id, opens_at, closes_at), already in opens_at order.
SELECT slot_id, opens_at, closes_at, capacity, booked, seats_left, is_full
  FROM v_slot_availability
 WHERE stall_id = %s AND is_future = 1
 ORDER BY opens_at;

-- name: slot
-- One collection slot with its availability and where to collect it (the pre-order page header).
-- Parameter: slot_id (primary key of collection_slot inside the view, then stall and centre by
-- primary key).
SELECT v.slot_id, v.stall_id, v.stall_name, h.name AS centre_name, v.opens_at, v.closes_at,
       v.capacity, v.booked, v.seats_left, v.is_full
  FROM v_slot_availability v
  JOIN stall s         ON s.stall_id = v.stall_id
  JOIN hawker_centre h ON h.centre_id = s.centre_id
 WHERE v.slot_id = %s;

-- name: stall_menu_available
-- What can be pre-ordered: the stall's available dishes and prices. Parameter: stall_id.
-- sp_book_preorder prices each item from the same stall_dish rows and refuses anything else.
SELECT d.dish_id, d.name, sd.price
  FROM stall_dish sd JOIN dish d ON d.dish_id = sd.dish_id
 WHERE sd.stall_id = %s AND sd.is_available = 1
 ORDER BY d.name;

-- name: out_preorder_id
-- OUT parameter of CALL sp_book_preorder(user, slot, items_json, @preorder_id).
SELECT @_sp_book_preorder_3 AS preorder_id;

-- name: my_preorders
-- The member's pre-orders, newest first, with stall, centre and the collection window. Parameter:
-- user_id. Uses ix_preorder_user_recent (user_id, placed_at DESC). At most 100.
SELECT p.preorder_id, p.status, p.total_amount, p.placed_at,
       s.stall_id, s.name AS stall_name, h.name AS centre_name, cs.opens_at, cs.closes_at
  FROM preorder p
  JOIN stall s            ON s.stall_id = p.stall_id
  JOIN hawker_centre h    ON h.centre_id = s.centre_id
  JOIN collection_slot cs ON cs.slot_id = p.slot_id
 WHERE p.user_id = %s
 ORDER BY p.placed_at DESC, p.preorder_id DESC
 LIMIT 100;

-- name: my_preorder_items
-- Every line item of the member's pre-orders (grouped per pre-order in Python). Parameter: user_id.
-- unit_price is the price frozen at booking time, not today's menu price.
SELECT pi.preorder_id, d.name, pi.quantity, pi.unit_price
  FROM preorder_item pi
  JOIN preorder p ON p.preorder_id = pi.preorder_id
  JOIN dish d     ON d.dish_id = pi.dish_id
 WHERE p.user_id = %s
 ORDER BY pi.preorder_id, d.name;


-- ============================================================================
-- 6. INSIGHTS
-- ============================================================================

-- name: hygiene_vs_sentiment
-- The project's analysis question: per NEA grade, how many stalls and ratings, mean / standard
-- deviation / median score and mean demerit points (view v_hygiene_vs_sentiment, MEDIAN() OVER).
SELECT hygiene_grade, stalls, ratings, mean_score, sd_score, median_score, mean_demerits
  FROM v_hygiene_vs_sentiment;

-- name: mv_top20
-- Leaderboard: the 20 best stalls by Bayesian score from the materialised table mv_stall_scores
-- (ix_mv_bayesian, refreshed by CALL sp_refresh_stall_scores), joined to v_stall_directory for the
-- card fields. Score and review count come from the materialised row, so the list is exactly the
-- snapshot taken at refreshed_at.
SELECT d.stall_id, d.stall_name, d.unit_number, d.centre_id, d.centre_name, d.cuisine_name,
       d.hygiene_grade, m.raw_mean, m.review_count, d.cheapest_dish, d.centre_open_today
  FROM mv_stall_scores m
  JOIN v_stall_directory d ON d.stall_id = m.stall_id
 ORDER BY m.bayesian_score DESC, m.stall_name
 LIMIT 20;

-- name: mv_refreshed
-- When the leaderboard snapshot was taken.
SELECT MAX(refreshed_at) AS refreshed_at FROM mv_stall_scores;

-- name: window_leaderboard
-- Best stall per centre: rank_in_centre = 1 from the window-function view v_stall_rank_in_centre
-- (RANK() OVER (PARTITION BY centre_id ORDER BY bayesian_score DESC)), reviewed stalls only, the 20
-- strongest centre champions.
SELECT stall_id, stall_name, centre_id, centre_name, hygiene_grade, raw_mean, review_count
  FROM v_stall_rank_in_centre
 WHERE rank_in_centre = 1 AND review_count > 0
 ORDER BY bayesian_score DESC, stall_name
 LIMIT 20;


-- ============================================================================
-- 7. ADMIN
-- ============================================================================

-- name: admin_stalls
-- The admin stall list, newest first, filtered by name. Parameter: '%text%' ('%%' lists all).
-- Includes inactive stalls (the admin can see what was deactivated). At most 100.
SELECT s.stall_id, s.name, s.unit_number, h.name AS centre_name, c.name AS cuisine_name,
       s.hygiene_grade, s.is_active
  FROM stall s
  JOIN hawker_centre h ON h.centre_id = s.centre_id
  LEFT JOIN cuisine c  ON c.cuisine_id = s.cuisine_id
 WHERE s.name LIKE %s
 ORDER BY s.stall_id DESC
 LIMIT 100;

-- name: admin_stall
-- One stall row for the edit form. Parameter: stall_id (primary key).
SELECT stall_id, centre_id, cuisine_id, unit_number, name, licence_no, hygiene_grade, grade_awarded_on,
       demerit_points, suspension_start, suspension_end, trade_type, monthly_rental, tender_awarded_on, is_active
  FROM stall
 WHERE stall_id = %s;

-- name: centres_all
-- Centre picker for the stall form.
SELECT centre_id, name FROM hawker_centre ORDER BY name;

-- name: stall_insert
-- Create a stall. Parameters: centre_id, cuisine_id (or NULL), unit_number, name, trade_type (or NULL),
-- monthly_rental (or NULL), is_active. Guarded by fk_stall_centre / fk_stall_cuisine (1452),
-- uq_stall_unit_in_centre (1062), ck_stall_trade_type and ck_stall_rental (4025).
INSERT INTO stall (centre_id, cuisine_id, unit_number, name, trade_type, monthly_rental, is_active)
VALUES (%s, %s, %s, %s, %s, %s, %s);

-- name: stall_update
-- Edit a stall. Parameters: the seven stall_insert values, then stall_id. The API merges a partial
-- PATCH body onto the current row first, so every column is always written. Same constraints as
-- stall_insert. Hygiene grade is not edited here: it changes only through CALL sp_record_grade,
-- which also appends the history row.
UPDATE stall
   SET centre_id = %s, cuisine_id = %s, unit_number = %s, name = %s, trade_type = %s,
       monthly_rental = %s, is_active = %s
 WHERE stall_id = %s;

-- name: stall_deactivate
-- Soft delete: the stall disappears from search, scores and centre pages (every view filters on
-- is_active) but its ratings, grades and pre-orders stay. Parameter: stall_id.
UPDATE stall SET is_active = 0 WHERE stall_id = %s;

-- name: dishes_all
-- The dish catalogue, for the admin dish list and the menu editor's dish picker.
SELECT dish_id, name, romanised_name, description FROM dish ORDER BY name;

-- name: dish
-- One dish, so a partial PATCH can be merged onto it. Parameter: dish_id (primary key).
SELECT dish_id, name, romanised_name, description FROM dish WHERE dish_id = %s;

-- name: dish_insert
-- Create a dish. Parameters: name, romanised_name (or NULL), description (or NULL).
-- uq_dish_name refuses a duplicate name (1062).
INSERT INTO dish (name, romanised_name, description) VALUES (%s, %s, %s);

-- name: dish_update
-- Edit a dish. Parameters: name, romanised_name, description, dish_id.
UPDATE dish SET name = %s, romanised_name = %s, description = %s WHERE dish_id = %s;

-- name: stall_dish_upsert
-- Put a dish on a stall's menu, or change its price / flags if it is already there, in one statement.
-- Parameters: stall_id, dish_id, price, is_signature, is_available. ck_stall_dish_price (0 < price
-- < 1000) and the foreign keys guard it.
INSERT INTO stall_dish (stall_id, dish_id, price, is_signature, is_available)
VALUES (%s, %s, %s, %s, %s)
ON DUPLICATE KEY UPDATE price = VALUES(price), is_signature = VALUES(is_signature),
                        is_available = VALUES(is_available);

-- name: stall_dish_delete
-- Take a dish off a stall's menu. Parameters: stall_id, dish_id. Refused (1451) while a pre-order
-- item still references it (fk_item_stall_dish ON DELETE RESTRICT): mark it unavailable instead.
DELETE FROM stall_dish WHERE stall_id = %s AND dish_id = %s;

-- name: stall_all_slots
-- Every collection slot of a stall, past and future, newest first (admin view). Parameter: stall_id.
SELECT slot_id, opens_at, closes_at, capacity, booked, seats_left, is_full, is_future
  FROM v_slot_availability
 WHERE stall_id = %s
 ORDER BY opens_at DESC
 LIMIT 50;

-- name: out_slot_id
-- OUT parameter of CALL sp_add_slot(stall, opens_at, closes_at, capacity, @slot_id).
SELECT @_sp_add_slot_4 AS slot_id;

-- name: out_closure_id
-- OUT parameter of CALL sp_add_closure(centre, starts_on, ends_on, reason, remarks, @closure_id).
SELECT @_sp_add_closure_5 AS closure_id;
