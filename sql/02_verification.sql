-- HawkerHub verification queries (MariaDB 11): read-only checks after a build or schema change.
-- The commented-out negative tests at the end must fail; uncomment one at a time to try it.
-- Run: .localdb\mariadb\bin\mariadb -h127.0.0.1 -P3307 -uhawkerhub -phawkerhub hawkerhub < sql/02_verification.sql

-- Row counts per table
SELECT table_name, table_rows FROM information_schema.tables WHERE table_schema = DATABASE() ORDER BY table_name;

-- Constraint inventory (PK, FK, UNIQUE, CHECK)
-- Expect 33 CHECK rows: the 32 named ck_* plus the json_valid CHECK MariaDB adds for mv_stall_scores.histogram.
SELECT table_name, constraint_name, constraint_type FROM information_schema.table_constraints WHERE table_schema = DATABASE() ORDER BY table_name, constraint_type;

-- Routines and views
SELECT routine_name, routine_type FROM information_schema.routines WHERE routine_schema = DATABASE();
SELECT table_name FROM information_schema.views WHERE table_schema = DATABASE();

-- Does hygiene track sentiment?
SELECT * FROM v_hygiene_vs_sentiment;

-- Window-function leaderboard
SELECT stall_name, centre_name, bayesian_score, rank_in_centre, rank_overall, percentile, vs_centre_mean FROM v_stall_rank_in_centre ORDER BY rank_overall LIMIT 20;

-- Recursive cuisine tree
SELECT breadcrumb, depth FROM v_cuisine_tree ORDER BY breadcrumb;

-- Centres open/closed today
SELECT name, status, reason, next_closure_on FROM v_centre_status_today ORDER BY status, name;

-- Materialised leaderboard vs live view
-- The two lists match right after sp_refresh_stall_scores; they drift apart as new ratings arrive until the next refresh.
SELECT * FROM mv_stall_scores ORDER BY bayesian_score DESC LIMIT 10;
SELECT * FROM v_stall_scores ORDER BY bayesian_score DESC LIMIT 10;

-- Spatial: stalls within 1500 m of a point in Chinatown (near Chinatown Complex and Maxwell)
CALL sp_stalls_near(1.28036, 103.84479, 1500, 20);

-- Recursive descendants of cuisine 1 (Chinese)
CALL sp_cuisine_descendants(1);

-- Full-text search on stall names
SELECT stall_id, name, MATCH(name) AGAINST('chicken rice' IN BOOLEAN MODE) AS relevance FROM stall WHERE MATCH(name) AGAINST('chicken rice' IN BOOLEAN MODE) ORDER BY relevance DESC LIMIT 20;

-- Guarded booking (needs a real slot id and user id; fails with 'Slot is full' when oversold)
-- CALL sp_book_preorder('11111111-1111-4111-8111-111111111111', 1, '[{"dish_id": 1, "quantity": 2}]', @preorder_id); SELECT @preorder_id;

-- Negative tests: each MUST fail
-- They prove the rule is enforced by the database itself, whatever client sends the statement.
-- INSERT INTO stall (centre_id, unit_number, name, hygiene_grade) VALUES (1, '99-99', 'Bad Grade', 'E');          -- ck_stall_grade
-- INSERT INTO hawker_centre (nea_dataset_ref, name, latitude, longitude, geom) VALUES ('X', 'Swapped', 103.8, 1.3, POINT(1.3, 103.8)); -- ck_centre_lat_sg
-- UPDATE collection_slot SET booked = capacity + 1 WHERE slot_id = 1;                                        -- ck_slot_booked
-- CALL sp_add_closure(1, '2026-12-07', '2026-12-09', 'cleaning', NULL, @id);                                   -- overlaps -> SIGNAL 45000
