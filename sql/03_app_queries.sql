-- HawkerHub: every SQL statement the JSON API runs (MariaDB 11).
-- app/queries.py loads each `-- name: x` block as queries.x; comment lines are dropped.
-- %s is a bound parameter; {} becomes one %s per value for an IN list.
-- Values are always bound as parameters by the driver, never pasted into the text, so user input cannot
-- change a query's shape (no SQL injection). The few pieces that are spliced in (sort keys, WHERE
-- fragments, IN-list placeholders) all come from this file, never from the request.
-- Not a script: fill in the %s and paste into .localdb\mariadb\bin\mariadb -h127.0.0.1 -P3307 -uhawkerhub -phawkerhub hawkerhub


-- ============================================================================
-- 1. SESSION (login, register)
-- ============================================================================

-- name: user_exists
-- Is the account in the session cookie still there (it may be gone after a data reload)?
SELECT 1 FROM app_user WHERE user_id = %s;

-- name: user_by_email
-- Login lookup by email (case-insensitive column); the bcrypt check is done in Python.
SELECT user_id, email, password_hash, display_name, role
  FROM app_user
 WHERE email = %s;

-- name: user_insert
-- Register a user; the CHECKs refuse a bad email, postal code or plaintext password.
INSERT INTO app_user (email, password_hash, display_name, home_postal_code)
VALUES (%s, %s, %s, %s);

-- name: user_touch_login
-- Record the time of a successful login.
UPDATE app_user SET last_login_at = NOW() WHERE user_id = %s;

-- name: user_names_in
-- Display names of review authors; {} = one %s per user id.
SELECT user_id, display_name FROM app_user WHERE user_id IN ({});


-- ============================================================================
-- 2. DISCOVERY (filters, centre list, stall search, near me, keyword search)
-- ============================================================================

-- name: totals
-- Home page counts: active stalls and hawker centres.
SELECT (SELECT COUNT(*) FROM stall WHERE is_active = 1) AS stalls,
       (SELECT COUNT(*) FROM hawker_centre)             AS centres;

-- name: cuisine_tree
-- Cuisine filter with breadcrumbs, each root followed by its subtree.
SELECT cuisine_id, name, depth, breadcrumb
  FROM v_cuisine_tree
 ORDER BY root_id, breadcrumb;

-- name: all_tags
-- Every tag with its category.
SELECT tag_id, label, category FROM tag ORDER BY category, label;

-- name: centres_today
-- Every centre with today's open/closed status and the next closure.
SELECT centre_id, name, status, reason, starts_on, ends_on, active_stalls, next_closure_on
  FROM v_centre_status_today
 ORDER BY name;

-- name: stall_search
-- Base of the stall search. The app adds WHERE fragments joined with AND, ORDER BY
-- a sort_* block, then the limit. stall s is joined again so FULLTEXT can MATCH s.name.
SELECT d.* FROM v_stall_directory d JOIN stall s ON s.stall_id = d.stall_id

-- name: stall_search_active
-- Always applied: hide closed-down stalls.
d.is_active = 1

-- name: stall_search_name
-- Keyword filter: the stall name or one of its dishes matches. Parameters: the BOOLEAN MODE query twice.
-- Both sides use a FULLTEXT index (ix_stall_name_ft, ix_dish_name_ft) instead of LIKE '%word%', which
-- could not use an index and would scan every row.
(MATCH(s.name) AGAINST (%s IN BOOLEAN MODE)
 OR d.stall_id IN (SELECT sd.stall_id
                     FROM stall_dish sd JOIN dish di ON di.dish_id = sd.dish_id
                    WHERE MATCH(di.name, di.romanised_name) AGAINST (%s IN BOOLEAN MODE)))

-- name: stall_search_cuisine
-- Cuisine filter; {} = one %s per cuisine id (the cuisine plus its sub-cuisines).
d.cuisine_id IN ({})

-- name: stall_search_grade
-- Hygiene grade filter ('A'..'D').
d.hygiene_grade = %s

-- name: stall_search_open
-- "Open today" filter: no closure covers today.
d.centre_open_today = 1

-- name: stall_search_name_first
-- With a keyword, stalls whose name matches sort before stalls that only sell a matching dish.
(MATCH(s.name) AGAINST (%s IN BOOLEAN MODE) > 0) DESC

-- name: sort_rank
-- Sort keys: a whitelist, so user input never reaches ORDER BY. Each ends with the name for a stable order.
-- rank: Bayesian score.
d.bayesian_score DESC, d.stall_name

-- name: sort_rating
-- rating: average score, more reviews first on a tie.
d.raw_mean DESC, d.review_count DESC, d.stall_name

-- name: sort_reviews
-- reviews: most reviewed first.
d.review_count DESC, d.stall_name

-- name: sort_grade
-- grade: A before D, ungraded stalls last.
d.hygiene_grade IS NULL, d.hygiene_grade, d.stall_name

-- name: sort_price
-- price: cheapest dish first, stalls without a menu last.
d.cheapest_dish IS NULL, d.cheapest_dish, d.stall_name

-- name: sort_name
-- Alphabetical by stall name.
d.stall_name

-- name: stall_search_limit
-- At most 50 cards per search.
LIMIT 50

-- name: stall_cards_in
-- Stall cards for a list of stall ids (near me, keyword search); {} = one %s per id.
SELECT d.* FROM v_stall_directory d WHERE d.stall_id IN ({});

-- name: centre_locate
-- Near-me fallback when OneMap fails: the largest centre matching a postal code or name.
SELECT latitude, longitude
  FROM hawker_centre
 WHERE postal_code = %s OR name LIKE %s
 ORDER BY no_of_food_stalls DESC
 LIMIT 1;

-- name: ft_stalls
-- Keyword search on stall names, most relevant first. Parameters: the BOOLEAN MODE query twice.
SELECT stall_id, name, MATCH(name) AGAINST (%s IN BOOLEAN MODE) AS relevance
  FROM stall
 WHERE MATCH(name) AGAINST (%s IN BOOLEAN MODE)
 ORDER BY relevance DESC
 LIMIT 20;

-- name: ft_dishes
-- Keyword search on dishes, with how many stalls sell each. Parameters: the BOOLEAN MODE query twice.
SELECT d.dish_id, d.name, d.romanised_name,
       MATCH(d.name, d.romanised_name) AGAINST (%s IN BOOLEAN MODE) AS relevance,
       (SELECT COUNT(*) FROM stall_dish sd WHERE sd.dish_id = d.dish_id) AS stalls
  FROM dish d
 WHERE MATCH(d.name, d.romanised_name) AGAINST (%s IN BOOLEAN MODE)
 ORDER BY relevance DESC
 LIMIT 20;

-- name: stall_names_in
-- Stall names for MongoDB review search hits; {} = one %s per stall id.
SELECT stall_id, name FROM stall WHERE stall_id IN ({});


-- ============================================================================
-- 3. CENTRE PAGE
-- ============================================================================

-- name: centre
-- One hawker centre's details (no coordinates).
SELECT centre_id, name, address_myenv, postal_code, description, is_sheltered,
       no_of_food_stalls, no_of_market_stalls, photo_url
  FROM hawker_centre
 WHERE centre_id = %s;

-- name: centre_status
-- Today's status for one centre.
SELECT status, reason, starts_on, ends_on, active_stalls, next_closure_on
  FROM v_centre_status_today
 WHERE centre_id = %s;

-- name: centre_closures
-- Every closure window of one centre, oldest first.
SELECT closure_id, starts_on, ends_on, reason, remarks
  FROM centre_closure
 WHERE centre_id = %s
 ORDER BY starts_on;

-- name: centre_ranked
-- One centre's stalls with their rank in the centre (filtered before the window, so it is fast).
-- The window runs over one centre's rows only, so RANK() here equals rank_in_centre in v_stall_rank_in_centre
-- without ranking every stall in Singapore first.
SELECT d.*, RANK() OVER (ORDER BY d.bayesian_score DESC) AS rank_in_centre
  FROM v_stall_directory d
 WHERE d.centre_id = %s AND d.is_active = 1
 ORDER BY rank_in_centre, d.stall_name;


-- ============================================================================
-- 4. STALL PAGE, REVIEWS, FAVOURITES, TAGS
-- ============================================================================

-- name: stall_dir
-- One stall's directory row; also the existence check before writes to a stall.
SELECT * FROM v_stall_directory WHERE stall_id = %s;

-- name: stall_menu
-- A stall's menu, signature dishes first.
SELECT d.dish_id, d.name, d.romanised_name, d.description, sd.price, sd.is_signature, sd.is_available
  FROM stall_dish sd JOIN dish d ON d.dish_id = sd.dish_id
 WHERE sd.stall_id = %s
 ORDER BY sd.is_signature DESC, d.name;

-- name: stall_grades
-- A stall's NEA grade history, newest first.
SELECT awarded_on, hygiene_grade, demerit_points
  FROM stall_grade_history
 WHERE stall_id = %s
 ORDER BY awarded_on DESC;

-- name: stall_tags
-- The tags on one stall.
SELECT t.tag_id, t.label, t.category
  FROM stall_tag st JOIN tag t ON t.tag_id = st.tag_id
 WHERE st.stall_id = %s
 ORDER BY t.label;

-- name: tag_add
-- Tag a stall (stall_id, tag_id, user id); the primary key refuses a duplicate.
INSERT INTO stall_tag (stall_id, tag_id, tagged_by) VALUES (%s, %s, %s);

-- name: is_favourite
-- Has this user saved this stall?
SELECT 1 FROM favourite WHERE user_id = %s AND stall_id = %s;

-- name: favourite_add
-- Save a stall; INSERT IGNORE makes saving twice harmless.
INSERT IGNORE INTO favourite (user_id, stall_id) VALUES (%s, %s);

-- name: favourite_del
-- Unsave a stall.
DELETE FROM favourite WHERE user_id = %s AND stall_id = %s;

-- name: out_rating_id
-- OUT parameter of sp_upsert_rating (PyMySQL names it @_<procedure>_<position>).
-- Read on the same connection straight after the CALL: session variables are per connection.
SELECT @_sp_upsert_rating_4 AS rating_id;

-- name: rating_delete_by_doc
-- Delete the rating row of a deleted MongoDB review (by ObjectId hex).
-- Step 2 of the delete protocol (MongoDB document first, then this row); ix_rating_doc makes it an index lookup.
-- If this step never runs, the row is left pointing at a missing document, which hawkerhub/consistency.py
-- finds and repairs by clearing review_doc_id.
DELETE FROM rating WHERE review_doc_id = %s;


-- ============================================================================
-- 5. PRE-ORDERS
-- ============================================================================

-- name: stall_slots
-- A stall's future collection slots with seats left.
SELECT slot_id, opens_at, closes_at, capacity, booked, seats_left, is_full
  FROM v_slot_availability
 WHERE stall_id = %s AND is_future = 1
 ORDER BY opens_at;

-- name: slot
-- One collection slot with its stall and centre (pre-order page header).
SELECT v.slot_id, v.stall_id, v.stall_name, h.name AS centre_name, v.opens_at, v.closes_at,
       v.capacity, v.booked, v.seats_left, v.is_full, v.is_future
  FROM v_slot_availability v
  JOIN stall s         ON s.stall_id = v.stall_id
  JOIN hawker_centre h ON h.centre_id = s.centre_id
 WHERE v.slot_id = %s;

-- name: stall_menu_available
-- Dishes that can be pre-ordered, with prices.
SELECT d.dish_id, d.name, sd.price
  FROM stall_dish sd JOIN dish d ON d.dish_id = sd.dish_id
 WHERE sd.stall_id = %s AND sd.is_available = 1
 ORDER BY d.name;

-- name: out_preorder_id
-- OUT parameter of sp_book_preorder.
SELECT @_sp_book_preorder_3 AS preorder_id;

-- name: my_preorders
-- The member's pre-orders, newest first (at most 100).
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
-- Line items of the member's pre-orders; unit_price is the price at booking time.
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
-- Rating stats per NEA hygiene grade (the analysis question).
SELECT hygiene_grade, stalls, ratings, mean_score, sd_score, median_score, mean_demerits
  FROM v_hygiene_vs_sentiment;

-- name: mv_top20
-- Leaderboard: top 20 stalls by Bayesian score from the stored snapshot mv_stall_scores.
-- Reads the snapshot so the sort runs over stored scores instead of recomputing every stall's aggregate;
-- the join to the live view only adds the display columns.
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
-- Best reviewed stall per centre (rank_in_centre = 1), top 20.
SELECT stall_id, stall_name, centre_id, centre_name, hygiene_grade, raw_mean, review_count
  FROM v_stall_rank_in_centre
 WHERE rank_in_centre = 1 AND review_count > 0
 ORDER BY bayesian_score DESC, stall_name
 LIMIT 20;


-- ============================================================================
-- 7. ADMIN
-- ============================================================================

-- name: admin_stalls
-- Admin stall list filtered by name ('%text%'), newest first, inactive stalls included.
SELECT s.stall_id, s.name, s.unit_number, h.name AS centre_name, c.name AS cuisine_name,
       s.hygiene_grade, s.is_active
  FROM stall s
  JOIN hawker_centre h ON h.centre_id = s.centre_id
  LEFT JOIN cuisine c  ON c.cuisine_id = s.cuisine_id
 WHERE s.name LIKE %s
 ORDER BY s.stall_id DESC
 LIMIT 100;

-- name: admin_stall
-- One stall row for the edit form.
SELECT stall_id, centre_id, cuisine_id, unit_number, name, licence_no, hygiene_grade, grade_awarded_on,
       demerit_points, suspension_start, suspension_end, trade_type, monthly_rental, tender_awarded_on, is_active
  FROM stall
 WHERE stall_id = %s;

-- name: centres_all
-- Centre picker for the stall form.
SELECT centre_id, name FROM hawker_centre ORDER BY name;

-- name: stall_insert
-- Create a stall; the FKs, UNIQUE and CHECKs validate it.
INSERT INTO stall (centre_id, cuisine_id, unit_number, name, trade_type, monthly_rental, is_active)
VALUES (%s, %s, %s, %s, %s, %s, %s);

-- name: stall_update
-- Edit a stall (the seven stall_insert values, then stall_id); grades change only via sp_record_grade.
UPDATE stall
   SET centre_id = %s, cuisine_id = %s, unit_number = %s, name = %s, trade_type = %s,
       monthly_rental = %s, is_active = %s
 WHERE stall_id = %s;

-- name: stall_deactivate
-- Soft delete: hide the stall but keep its ratings, grades and pre-orders.
-- A hard DELETE would be refused anyway while pre-orders exist (fk_preorder_stall is RESTRICT).
UPDATE stall SET is_active = 0 WHERE stall_id = %s;

-- name: dishes_all
-- The dish catalogue.
SELECT dish_id, name, romanised_name, description FROM dish ORDER BY name;

-- name: dish
-- One dish, for merging a partial PATCH.
SELECT dish_id, name, romanised_name, description FROM dish WHERE dish_id = %s;

-- name: dish_insert
-- Create a dish; uq_dish_name refuses a duplicate name.
INSERT INTO dish (name, romanised_name, description) VALUES (%s, %s, %s);

-- name: dish_update
-- Edit a dish.
UPDATE dish SET name = %s, romanised_name = %s, description = %s WHERE dish_id = %s;

-- name: stall_dish_upsert
-- Add a dish to a stall's menu, or update its price and flags if it is already there.
INSERT INTO stall_dish (stall_id, dish_id, price, is_signature, is_available)
VALUES (%s, %s, %s, %s, %s)
ON DUPLICATE KEY UPDATE price = VALUES(price), is_signature = VALUES(is_signature),
                        is_available = VALUES(is_available);

-- name: stall_dish_delete
-- Remove a dish from a menu; refused while a pre-order item uses it.
DELETE FROM stall_dish WHERE stall_id = %s AND dish_id = %s;

-- name: stalls_selling_dish
-- Stalls whose MongoDB profile must be rebuilt after a dish is renamed.
SELECT stall_id FROM stall_dish WHERE dish_id = %s;

-- name: stall_all_slots
-- Every slot of a stall, newest first (admin).
SELECT slot_id, opens_at, closes_at, capacity, booked, seats_left, is_full, is_future
  FROM v_slot_availability
 WHERE stall_id = %s
 ORDER BY opens_at DESC
 LIMIT 50;

-- name: out_slot_id
-- OUT parameter of sp_add_slot.
SELECT @_sp_add_slot_4 AS slot_id;

-- name: out_closure_id
-- OUT parameter of sp_add_closure.
SELECT @_sp_add_closure_5 AS closure_id;
