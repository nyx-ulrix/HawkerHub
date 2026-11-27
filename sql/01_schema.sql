-- HawkerHub relational schema (MariaDB 11.8, InnoDB).
-- No triggers or functions (the database user has no SUPER), so rules live in CHECKs, procedures and views.
-- Run: python etl/load.py --schema-only
--   or .localdb\mariadb\bin\mariadb -h127.0.0.1 -P3307 -uhawkerhub -phawkerhub hawkerhub < sql/01_schema.sql

SET NAMES utf8mb4;
SET time_zone = '+08:00';
SET SESSION sql_mode = 'STRICT_TRANS_TABLES,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO';

-- ============================================================================
-- 1. TEARDOWN: drop views, procedures, then tables (children first) so the file can be re-run
-- ============================================================================
DROP VIEW IF EXISTS v_hygiene_vs_sentiment;
DROP VIEW IF EXISTS v_stall_rank_in_centre;
DROP VIEW IF EXISTS v_slot_availability;
DROP VIEW IF EXISTS v_centre_status_today;
DROP VIEW IF EXISTS v_stall_directory;
DROP VIEW IF EXISTS v_stall_scores;
DROP VIEW IF EXISTS v_cuisine_tree;

DROP PROCEDURE IF EXISTS sp_book_preorder;
DROP PROCEDURE IF EXISTS sp_cancel_preorder;
DROP PROCEDURE IF EXISTS sp_recalc_preorder_total;
DROP PROCEDURE IF EXISTS sp_add_closure;
DROP PROCEDURE IF EXISTS sp_add_slot;
DROP PROCEDURE IF EXISTS sp_record_grade;
DROP PROCEDURE IF EXISTS sp_upsert_rating;
DROP PROCEDURE IF EXISTS sp_refresh_stall_scores;
DROP PROCEDURE IF EXISTS sp_cuisine_descendants;
DROP PROCEDURE IF EXISTS sp_stalls_near;

DROP TABLE IF EXISTS mv_stall_scores;
DROP TABLE IF EXISTS preorder_item;
DROP TABLE IF EXISTS preorder;
DROP TABLE IF EXISTS collection_slot;
DROP TABLE IF EXISTS favourite;
DROP TABLE IF EXISTS rating;
DROP TABLE IF EXISTS stall_tag;
DROP TABLE IF EXISTS app_user;
DROP TABLE IF EXISTS tag;
DROP TABLE IF EXISTS stall_dish;
DROP TABLE IF EXISTS dish;
DROP TABLE IF EXISTS stall_grade_history;
DROP TABLE IF EXISTS stall;
DROP TABLE IF EXISTS cuisine;
DROP TABLE IF EXISTS centre_closure;
DROP TABLE IF EXISTS hawker_centre;

-- ============================================================================
-- 2. TABLES, KEYS AND CONSTRAINTS (parents before children)
--    Money is DECIMAL, user ids are CHAR(36) UUIDs, times are Singapore time (+08:00).
--    Normal form: every table is in BCNF (each determinant is a key) except four deliberate,
--    controlled copies, kept for read speed and always written in the same transaction as their source:
--      stall.hygiene_grade / demerit_points / grade_awarded_on  newest row of stall_grade_history (sp_record_grade)
--      collection_slot.booked                                     count of live bookings (sp_book_preorder / sp_cancel_preorder)
--      preorder.total_amount                                      SUM of its items (sp_book_preorder / sp_recalc_preorder_total)
--      mv_stall_scores                                            snapshot of v_stall_scores (sp_refresh_stall_scores)
--    Integrity: 33 CHECK constraints in total, the 32 named ck_* below plus the json_valid CHECK that MariaDB
--    adds by itself to the JSON column mv_stall_scores.histogram. CHECKs only see one row, so rules that
--    compare rows (no overlapping windows, seats left) live in the procedures of section 3.
-- ============================================================================

-- 2.1 hawker_centre: one row per NEA hawker centre; geom is a POINT for distance search.
--     latitude/longitude are kept next to geom on purpose: they are what the API returns and what the
--     CHECKs can range-test, while geom is what the spatial functions need. The ETL writes both from the
--     same pair of numbers, so they cannot drift.
CREATE TABLE hawker_centre (
    centre_id            INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    nea_dataset_ref      VARCHAR(32)   NOT NULL,       -- serial_no in the NEA closure dataset
    name                 VARCHAR(150)  NOT NULL,
    address_myenv        VARCHAR(255),
    postal_code          CHAR(6),
    latitude             DECIMAL(9,6)  NOT NULL,
    longitude            DECIMAL(9,6)  NOT NULL,
    geom                 POINT         NOT NULL,      -- POINT(longitude, latitude); SPATIAL INDEX needs NOT NULL
    no_of_food_stalls    INT UNSIGNED  NOT NULL DEFAULT 0,
    no_of_market_stalls  INT UNSIGNED  NOT NULL DEFAULT 0,
    is_sheltered         TINYINT(1)    NOT NULL DEFAULT 1,
    description          TEXT,
    photo_url            VARCHAR(255),
    ingested_at          DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT uq_centre_dataset_ref  UNIQUE (nea_dataset_ref),
    CONSTRAINT ck_centre_name_present CHECK (CHAR_LENGTH(TRIM(name)) > 0),
    CONSTRAINT ck_centre_postal       CHECK (postal_code IS NULL OR postal_code REGEXP '^[0-9]{6}$'),
    CONSTRAINT ck_centre_lat_sg       CHECK (latitude  BETWEEN 1.15 AND 1.50),     -- inside Singapore: catches swapped lat/long
    CONSTRAINT ck_centre_lon_sg       CHECK (longitude BETWEEN 103.55 AND 104.10),
    SPATIAL INDEX ix_centre_geom (geom)
) ENGINE=InnoDB;

-- 2.2 centre_closure: cleaning or works closures, [starts_on, ends_on) half-open.
--     Half-open windows let two back-to-back closures share a boundary date without counting as an overlap.
--     ix_closure_centre (centre_id, starts_on, ends_on) serves both the overlap test in sp_add_closure and the
--     "closed today" lookups in the views. CASCADE: a closure means nothing without its centre.
--     Overlapping windows are refused by sp_add_closure (a CHECK cannot compare rows).
CREATE TABLE centre_closure (
    closure_id  INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    centre_id   INT UNSIGNED NOT NULL,
    starts_on   DATE         NOT NULL,
    ends_on     DATE         NOT NULL,
    reason      VARCHAR(20)  NOT NULL DEFAULT 'cleaning',
    remarks     VARCHAR(255),

    CONSTRAINT fk_closure_centre FOREIGN KEY (centre_id) REFERENCES hawker_centre (centre_id) ON DELETE CASCADE,
    CONSTRAINT ck_closure_bounded CHECK (ends_on > starts_on),
    CONSTRAINT ck_closure_reason  CHECK (reason IN ('cleaning','repairs','works','others')),
    INDEX ix_closure_centre (centre_id, starts_on, ends_on)
) ENGINE=InnoDB;

-- 2.3 cuisine: recursive hierarchy (Hainanese under Chinese) through parent_cuisine_id.
--     An adjacency list (one parent column) instead of a closure table: the tree is small and changes rarely,
--     and recursive CTEs (sp_cuisine_descendants, v_cuisine_tree) walk it on demand.
--     ON DELETE SET NULL: deleting a parent turns its children into top-level cuisines instead of deleting them.
CREATE TABLE cuisine (
    cuisine_id        INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    parent_cuisine_id INT UNSIGNED,
    name              VARCHAR(80) NOT NULL,
    region            VARCHAR(80),

    CONSTRAINT uq_cuisine_name UNIQUE (name),
    CONSTRAINT fk_cuisine_parent FOREIGN KEY (parent_cuisine_id) REFERENCES cuisine (cuisine_id) ON DELETE SET NULL,
    INDEX ix_cuisine_parent (parent_cuisine_id)
) ENGINE=InnoDB;

-- 2.4 stall: one food stall in a centre; opening hours and photos live in MongoDB stall_profiles.
--     fk_stall_centre is RESTRICT: a centre with stalls cannot vanish and take ratings and bookings with it.
--     fk_stall_cuisine is SET NULL: a stall survives losing its cuisine label.
--     The grade columns cache the newest stall_grade_history row (see the note in section 2); ck_stall_grade_date
--     and sp_record_grade keep the cache honest. uq_stall_licence still allows many NULL licences (NULLs never clash).
--     Indexes: (centre_id, is_active) for a centre's stall list, (cuisine_id, is_active) for the cuisine filter,
--     hygiene_grade for the grade filter, and FULLTEXT on name for the search box.
CREATE TABLE stall (
    stall_id          INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    centre_id         INT UNSIGNED NOT NULL,
    cuisine_id        INT UNSIGNED,
    unit_number       VARCHAR(20)  NOT NULL,
    name              VARCHAR(150) NOT NULL,
    licence_no        VARCHAR(40),
    hygiene_grade     CHAR(1),
    grade_awarded_on  DATE,
    demerit_points    SMALLINT UNSIGNED NOT NULL DEFAULT 0,
    suspension_start  DATE,
    suspension_end    DATE,
    trade_type        VARCHAR(20),
    monthly_rental    DECIMAL(10,2),
    tender_awarded_on DATE,
    is_active         TINYINT(1)   NOT NULL DEFAULT 1,

    CONSTRAINT fk_stall_centre  FOREIGN KEY (centre_id)  REFERENCES hawker_centre (centre_id) ON DELETE RESTRICT,
    CONSTRAINT fk_stall_cuisine FOREIGN KEY (cuisine_id) REFERENCES cuisine (cuisine_id)      ON DELETE SET NULL,
    CONSTRAINT uq_stall_unit_in_centre UNIQUE (centre_id, unit_number),
    CONSTRAINT uq_stall_licence        UNIQUE (licence_no),
    CONSTRAINT ck_stall_grade      CHECK (hygiene_grade IS NULL OR hygiene_grade IN ('A','B','C','D')),
    CONSTRAINT ck_stall_grade_date CHECK (grade_awarded_on IS NULL OR hygiene_grade IS NOT NULL),  -- no grade date without a grade
    CONSTRAINT ck_stall_demerits   CHECK (demerit_points BETWEEN 0 AND 24),
    CONSTRAINT ck_stall_rental     CHECK (monthly_rental IS NULL OR monthly_rental >= 0),
    CONSTRAINT ck_stall_suspension CHECK ((suspension_start IS NULL AND suspension_end IS NULL)
                                          OR (suspension_end > suspension_start)),
    CONSTRAINT ck_stall_trade_type CHECK (trade_type IS NULL OR trade_type IN ('cooked_food','market_produce','lock_up','other')),
    INDEX ix_stall_centre_active (centre_id, is_active),
    INDEX ix_stall_cuisine       (cuisine_id, is_active),
    INDEX ix_stall_grade         (hygiene_grade),
    FULLTEXT INDEX ix_stall_name_ft (name)
) ENGINE=InnoDB;

-- 2.5 stall_grade_history: append-only log of NEA grades, written by sp_record_grade.
--     uq_grade_hist_event allows one award per stall per day, so a repeated import of the same award fails
--     instead of silently doubling the history.
CREATE TABLE stall_grade_history (
    grade_event_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    stall_id       INT UNSIGNED      NOT NULL,
    hygiene_grade  CHAR(1)           NOT NULL,
    demerit_points SMALLINT UNSIGNED NOT NULL DEFAULT 0,
    awarded_on     DATE              NOT NULL,
    recorded_at    DATETIME          NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT fk_grade_hist_stall FOREIGN KEY (stall_id) REFERENCES stall (stall_id) ON DELETE CASCADE,
    CONSTRAINT uq_grade_hist_event UNIQUE (stall_id, awarded_on),
    CONSTRAINT ck_grade_hist_grade    CHECK (hygiene_grade IN ('A','B','C','D')),
    CONSTRAINT ck_grade_hist_demerits CHECK (demerit_points BETWEEN 0 AND 24)
    -- no separate index: uq_grade_hist_event (stall_id, awarded_on) serves the per-stall history lookups
) ENGINE=InnoDB;

-- 2.6 dish: catalogue of dishes, independent of any stall.
CREATE TABLE dish (
    dish_id        INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    name           VARCHAR(120) NOT NULL,
    romanised_name VARCHAR(120),
    description    VARCHAR(255),

    CONSTRAINT uq_dish_name UNIQUE (name),
    FULLTEXT INDEX ix_dish_name_ft (name, romanised_name)
) ENGINE=InnoDB;

-- 2.7 stall_dish: M:M stall <-> dish with this stall's price; target of preorder_item's composite FK.
--     price depends on the whole key (stall, dish), which is why it sits on the link table and not on dish.
--     fk_stall_dish_dish is RESTRICT: a dish still on any menu cannot be removed from the catalogue.
--     ix_stall_dish_dish answers "which stalls sell this dish" (the PK only helps when stall_id is known).
CREATE TABLE stall_dish (
    stall_id     INT UNSIGNED NOT NULL,
    dish_id      INT UNSIGNED NOT NULL,
    price        DECIMAL(6,2) NOT NULL,
    is_signature TINYINT(1)   NOT NULL DEFAULT 0,
    is_available TINYINT(1)   NOT NULL DEFAULT 1,

    PRIMARY KEY (stall_id, dish_id),
    CONSTRAINT fk_stall_dish_stall FOREIGN KEY (stall_id) REFERENCES stall (stall_id) ON DELETE CASCADE,
    CONSTRAINT fk_stall_dish_dish  FOREIGN KEY (dish_id)  REFERENCES dish (dish_id)   ON DELETE RESTRICT,
    CONSTRAINT ck_stall_dish_price CHECK (price > 0 AND price < 1000),
    INDEX ix_stall_dish_dish (dish_id),
    INDEX ix_stall_dish_signature (stall_id, is_signature)
) ENGINE=InnoDB;

-- 2.8 tag: community labels with a fixed category.
CREATE TABLE tag (
    tag_id   INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    label    VARCHAR(40) NOT NULL,
    category VARCHAR(20) NOT NULL DEFAULT 'general',

    CONSTRAINT uq_tag_label UNIQUE (label),
    CONSTRAINT ck_tag_category CHECK (category IN ('dietary','price','queue','seating','general'))
) ENGINE=InnoDB;

-- 2.9 app_user: accounts; user_id is a UUID made by the database.
--     A UUID key is not sequential, so ids in URLs and review documents do not reveal the user count and
--     cannot be guessed by counting. ck_user_hash_not_plain is a last line of defence: a bug that tried to
--     store a raw password would be refused by the database itself.
CREATE TABLE app_user (
    user_id          CHAR(36)     NOT NULL DEFAULT (UUID()) PRIMARY KEY,
    email            VARCHAR(255) COLLATE utf8mb4_general_ci NOT NULL,   -- case-insensitive, like citext
    password_hash    VARCHAR(255) NOT NULL,
    display_name     VARCHAR(60)  NOT NULL,
    home_postal_code CHAR(6),
    role             VARCHAR(20)  NOT NULL DEFAULT 'member',
    is_verified      TINYINT(1)   NOT NULL DEFAULT 0,
    created_at       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_login_at    DATETIME,

    CONSTRAINT uq_user_email        UNIQUE (email),
    CONSTRAINT uq_user_display_name UNIQUE (display_name),
    CONSTRAINT ck_user_email_shape  CHECK (email REGEXP '^[^@[:space:]]+@[^@[:space:]]+\\.[^@[:space:]]+$'),
    CONSTRAINT ck_user_postal       CHECK (home_postal_code IS NULL OR home_postal_code REGEXP '^[0-9]{6}$'),
    CONSTRAINT ck_user_role         CHECK (role IN ('member','stall_owner','moderator','admin')),
    CONSTRAINT ck_user_hash_not_plain CHECK (password_hash REGEXP '^\\$(2[aby]|argon2)')  -- bcrypt/argon2 only, never plaintext
) ENGINE=InnoDB;

-- 2.10 stall_tag: M:M stall <-> tag, recording who tagged it and when.
--      tagged_by is SET NULL on user delete: the community tag stays even when its author leaves.
CREATE TABLE stall_tag (
    stall_id  INT UNSIGNED NOT NULL,
    tag_id    INT UNSIGNED NOT NULL,
    tagged_by CHAR(36),
    tagged_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (stall_id, tag_id),
    CONSTRAINT fk_stall_tag_stall FOREIGN KEY (stall_id)  REFERENCES stall (stall_id)    ON DELETE CASCADE,
    CONSTRAINT fk_stall_tag_tag   FOREIGN KEY (tag_id)    REFERENCES tag (tag_id)        ON DELETE CASCADE,
    CONSTRAINT fk_stall_tag_user  FOREIGN KEY (tagged_by) REFERENCES app_user (user_id)  ON DELETE SET NULL,
    INDEX ix_stall_tag_tag (tag_id),
    INDEX ix_stall_tag_user (tagged_by)
) ENGINE=InnoDB;

-- 2.11 rating: one user's 1-5 score for one stall; the review text is in MongoDB (review_doc_id).
--      The score lives here because it needs keys, a UNIQUE vote rule and joins for ranking; the free text,
--      photos and reply threads are document-shaped, so they live in MongoDB. review_doc_id is the
--      cross-store link (a 24-hex ObjectId, shape checked by ck_rating_doc_id); MongoDB holds the reverse link
--      in rating_ref. No FK can span two databases, so hawkerhub/consistency.py checks the link instead.
--      ix_rating_stall (stall_id, score) covers the per-stall aggregates without touching the table rows.
CREATE TABLE rating (
    rating_id     BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    user_id       CHAR(36)         NOT NULL,
    stall_id      INT UNSIGNED     NOT NULL,
    score         TINYINT UNSIGNED NOT NULL,
    review_doc_id CHAR(24),
    created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,

    CONSTRAINT fk_rating_user  FOREIGN KEY (user_id)  REFERENCES app_user (user_id) ON DELETE CASCADE,
    CONSTRAINT fk_rating_stall FOREIGN KEY (stall_id) REFERENCES stall (stall_id)   ON DELETE CASCADE,
    CONSTRAINT uq_rating_user_stall UNIQUE (user_id, stall_id),                    -- one vote per user per stall
    CONSTRAINT ck_rating_score  CHECK (score BETWEEN 1 AND 5),
    CONSTRAINT ck_rating_doc_id CHECK (review_doc_id IS NULL OR review_doc_id REGEXP '^[0-9a-fA-F]{24}$'),
    INDEX ix_rating_stall (stall_id, score),
    INDEX ix_rating_user_recent (user_id, created_at DESC),
    INDEX ix_rating_doc (review_doc_id),                                            -- reconciliation sweeper
    INDEX ix_rating_created (created_at)
) ENGINE=InnoDB;

-- 2.12 favourite: stalls a user has saved.
CREATE TABLE favourite (
    user_id  CHAR(36)     NOT NULL,
    stall_id INT UNSIGNED NOT NULL,
    saved_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (user_id, stall_id),
    CONSTRAINT fk_favourite_user  FOREIGN KEY (user_id)  REFERENCES app_user (user_id) ON DELETE CASCADE,
    CONSTRAINT fk_favourite_stall FOREIGN KEY (stall_id) REFERENCES stall (stall_id)   ON DELETE CASCADE,
    INDEX ix_favourite_stall (stall_id)
) ENGINE=InnoDB;

-- 2.13 collection_slot: pre-order pick-up window [opens_at, closes_at) with a capacity.
--      booked is a stored counter, not a COUNT over preorder, so the capacity test is one locked row read.
--      ck_slot_booked is the backstop if any code path forgot the lock: the database refuses an oversell.
--      Overlapping slots are refused by sp_add_slot.
CREATE TABLE collection_slot (
    slot_id   BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    stall_id  INT UNSIGNED NOT NULL,
    opens_at  DATETIME     NOT NULL,
    closes_at DATETIME     NOT NULL,
    capacity  INT UNSIGNED NOT NULL,
    booked    INT UNSIGNED NOT NULL DEFAULT 0,

    CONSTRAINT fk_slot_stall FOREIGN KEY (stall_id) REFERENCES stall (stall_id) ON DELETE CASCADE,
    CONSTRAINT uq_slot_stall UNIQUE (slot_id, stall_id),          -- target of the composite FK from preorder
    CONSTRAINT ck_slot_capacity CHECK (capacity > 0),
    CONSTRAINT ck_slot_booked   CHECK (booked BETWEEN 0 AND capacity),   -- oversell backstop
    CONSTRAINT ck_slot_bounded  CHECK (closes_at > opens_at),
    INDEX ix_slot_stall_window (stall_id, opens_at, closes_at),
    INDEX ix_slot_open (stall_id, booked, capacity)
) ENGINE=InnoDB;

-- 2.14 preorder: a booking; the composite FK stops it pointing at another stall's slot.
--      fk_preorder_user and fk_preorder_stall are RESTRICT: bookings are money records, so deleting a user or
--      stall with bookings fails rather than erasing them. uq_preorder_stall exists only as the parent key
--      for preorder_item's composite FK (preorder_id alone is already unique).
CREATE TABLE preorder (
    preorder_id  BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    user_id      CHAR(36)        NOT NULL,
    stall_id     INT UNSIGNED    NOT NULL,
    slot_id      BIGINT UNSIGNED NOT NULL,
    status       VARCHAR(20)     NOT NULL DEFAULT 'pending',
    total_amount DECIMAL(8,2)    NOT NULL DEFAULT 0,          -- kept in step by sp_book_preorder / sp_recalc_preorder_total
    placed_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    collected_at DATETIME,

    CONSTRAINT fk_preorder_user  FOREIGN KEY (user_id)  REFERENCES app_user (user_id) ON DELETE RESTRICT,
    CONSTRAINT fk_preorder_stall FOREIGN KEY (stall_id) REFERENCES stall (stall_id)   ON DELETE RESTRICT,
    CONSTRAINT fk_preorder_slot  FOREIGN KEY (slot_id, stall_id) REFERENCES collection_slot (slot_id, stall_id) ON DELETE RESTRICT,
    CONSTRAINT uq_preorder_stall UNIQUE (preorder_id, stall_id),
    CONSTRAINT ck_preorder_status CHECK (status IN ('pending','confirmed','ready','collected','cancelled','no_show')),
    CONSTRAINT ck_preorder_total  CHECK (total_amount >= 0),
    CONSTRAINT ck_preorder_collected CHECK ((status = 'collected' AND collected_at IS NOT NULL)
                                            OR (status <> 'collected' AND collected_at IS NULL)),
    CONSTRAINT ck_preorder_time_order CHECK (collected_at IS NULL OR collected_at >= placed_at),
    INDEX ix_preorder_slot (slot_id),
    INDEX ix_preorder_user_recent (user_id, placed_at DESC),
    INDEX ix_preorder_stall_open (stall_id, placed_at, status)
) ENGINE=InnoDB;

-- 2.15 preorder_item: one line of a preorder; the composite FK to stall_dish allows only
--      dishes the stall sells. unit_price is frozen at booking time.
--      Together the two composite FKs force item.stall_id = preorder.stall_id = stall_dish.stall_id, so an
--      order at one stall can never contain another stall's dish. unit_price is copied (not joined) so a later
--      menu price change does not rewrite past bills. uq_item_dish_per_order: one line per dish, use quantity.
CREATE TABLE preorder_item (
    preorder_item_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    preorder_id      BIGINT UNSIGNED NOT NULL,
    stall_id         INT UNSIGNED    NOT NULL,
    dish_id          INT UNSIGNED    NOT NULL,
    quantity         INT UNSIGNED    NOT NULL,
    unit_price       DECIMAL(6,2)    NOT NULL,

    CONSTRAINT fk_item_preorder   FOREIGN KEY (preorder_id, stall_id) REFERENCES preorder (preorder_id, stall_id) ON DELETE CASCADE,
    CONSTRAINT fk_item_stall_dish FOREIGN KEY (stall_id, dish_id)     REFERENCES stall_dish (stall_id, dish_id)   ON DELETE RESTRICT,
    CONSTRAINT uq_item_dish_per_order UNIQUE (preorder_id, dish_id),
    CONSTRAINT ck_item_quantity   CHECK (quantity BETWEEN 1 AND 20),
    CONSTRAINT ck_item_unit_price CHECK (unit_price >= 0),
    INDEX ix_item_dish (stall_id, dish_id)
) ENGINE=InnoDB;

-- 2.16 mv_stall_scores: stored copy of v_stall_scores (MariaDB has no materialised views),
--      rebuilt by sp_refresh_stall_scores.
--      The JSON column type makes MariaDB add its own json_valid CHECK as well as the named ck_mv_histogram.
--      ix_mv_bayesian (DESC) serves the leaderboard ORDER BY bayesian_score DESC LIMIT n straight from the index.
CREATE TABLE mv_stall_scores (
    stall_id       INT UNSIGNED PRIMARY KEY,
    stall_name     VARCHAR(150) NOT NULL,
    review_count   INT UNSIGNED NOT NULL,
    raw_mean       DECIMAL(4,2),
    bayesian_score DECIMAL(5,3),
    histogram      JSON,
    refreshed_at   DATETIME NOT NULL,
    CONSTRAINT ck_mv_histogram CHECK (JSON_VALID(histogram)),
    INDEX ix_mv_bayesian (bayesian_score DESC)
) ENGINE=InnoDB;

-- ============================================================================
-- 3. STORED PROCEDURES: each runs in its own transaction and rolls back on any error.
--    Rule violations raise SQLSTATE 45000 with a readable message.
--    Error handling: DECLARE EXIT HANDLER FOR SQLEXCEPTION ... ROLLBACK; RESIGNAL undoes every write of the
--    call and then re-raises the original error, so the caller sees the real message and no partial state.
--    Lock order: each procedure locks exactly one parent row first (centre, stall, slot or preorder) with
--    SELECT ... FOR UPDATE, then reads and writes its children. Callers of the same parent queue on that row,
--    and since no procedure holds two parent locks there is no lock cycle to deadlock on.
-- ============================================================================

-- 3.1 sp_add_closure: add a closure window for a centre, refusing overlaps.
--     Why lock the parent: under REPEATABLE READ the overlap COUNT is a plain snapshot read and would not block
--     a second session inserting the same window at the same moment. Locking the centre row first makes the
--     two sessions run one after the other, so the second one sees the first one's row and is refused.
--     Overlap test for half-open windows: existing.starts_on < new.ends_on AND existing.ends_on > new.starts_on.
CREATE PROCEDURE sp_add_closure(
    IN p_centre_id INT UNSIGNED, IN p_starts_on DATE, IN p_ends_on DATE,
    IN p_reason VARCHAR(20), IN p_remarks VARCHAR(255), OUT p_closure_id INT UNSIGNED)
BEGIN
    DECLARE v_exists INT;
    DECLARE v_clash  INT;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

    START TRANSACTION;
    SELECT COUNT(*) INTO v_exists FROM hawker_centre WHERE centre_id = p_centre_id FOR UPDATE;  -- lock the centre so concurrent inserts queue
    IF v_exists = 0 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Hawker centre does not exist';
    END IF;
    SELECT COUNT(*) INTO v_clash FROM centre_closure
     WHERE centre_id = p_centre_id AND starts_on < p_ends_on AND ends_on > p_starts_on;
    IF v_clash > 0 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Closure window overlaps an existing closure for this centre';
    END IF;
    INSERT INTO centre_closure (centre_id, starts_on, ends_on, reason, remarks)
    VALUES (p_centre_id, p_starts_on, p_ends_on, p_reason, p_remarks);
    SET p_closure_id = LAST_INSERT_ID();
    COMMIT;
END;

-- 3.2 sp_add_slot: add a collection slot for a stall, refusing overlaps (same pattern as 3.1).
CREATE PROCEDURE sp_add_slot(
    IN p_stall_id INT UNSIGNED, IN p_opens_at DATETIME, IN p_closes_at DATETIME,
    IN p_capacity INT UNSIGNED, OUT p_slot_id BIGINT UNSIGNED)
BEGIN
    DECLARE v_exists INT;
    DECLARE v_clash  INT;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

    START TRANSACTION;
    SELECT COUNT(*) INTO v_exists FROM stall WHERE stall_id = p_stall_id FOR UPDATE;  -- lock the stall so concurrent inserts queue
    IF v_exists = 0 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Stall does not exist';
    END IF;
    SELECT COUNT(*) INTO v_clash FROM collection_slot
     WHERE stall_id = p_stall_id AND opens_at < p_closes_at AND closes_at > p_opens_at;
    IF v_clash > 0 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Collection slot overlaps an existing slot for this stall';
    END IF;
    INSERT INTO collection_slot (stall_id, opens_at, closes_at, capacity)
    VALUES (p_stall_id, p_opens_at, p_closes_at, p_capacity);
    SET p_slot_id = LAST_INSERT_ID();
    COMMIT;
END;

-- 3.3 sp_book_preorder: book a slot and its items in one transaction.
--     p_items_json: [{"dish_id":7,"quantity":2}, ...]
--     Concurrency: the FOR UPDATE on the slot row is the queue. Two buyers of the last seat both reach step 1;
--     one waits until the other commits, then reads booked = capacity and gets 'Slot is full'.
--     Failure at any step (unknown slot, full slot, dish not sold or sold out, bad quantity CHECK) jumps to the
--     EXIT handler, which rolls back the header and any items already inserted: a booking is all or nothing.
--     The JSON shape check runs before START TRANSACTION because nothing has been written yet.
CREATE PROCEDURE sp_book_preorder(
    IN p_user_id CHAR(36), IN p_slot_id BIGINT UNSIGNED, IN p_items_json JSON,
    OUT p_preorder_id BIGINT UNSIGNED)
BEGIN
    DECLARE v_stall_id INT UNSIGNED;
    DECLARE v_capacity INT UNSIGNED;
    DECLARE v_booked   INT UNSIGNED;
    DECLARE v_len      INT;
    DECLARE v_i        INT DEFAULT 0;
    DECLARE v_dish_id  INT UNSIGNED;
    DECLARE v_qty      INT UNSIGNED;
    DECLARE v_price    DECIMAL(6,2);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

    IF JSON_VALID(p_items_json) = 0 OR JSON_TYPE(p_items_json) <> 'ARRAY' OR JSON_LENGTH(p_items_json) = 0 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'A pre-order must contain at least one item';
    END IF;

    START TRANSACTION;

    SELECT stall_id, capacity, booked INTO v_stall_id, v_capacity, v_booked
      FROM collection_slot WHERE slot_id = p_slot_id FOR UPDATE;          -- 1. lock the slot: concurrent bookings queue here
    IF v_stall_id IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Collection slot does not exist';
    END IF;
    IF v_booked >= v_capacity THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Slot is full';
    END IF;

    INSERT INTO preorder (user_id, stall_id, slot_id, status)                -- 2. header first (composite FK parent)
    VALUES (p_user_id, v_stall_id, p_slot_id, 'confirmed');
    SET p_preorder_id = LAST_INSERT_ID();

    SET v_len = JSON_LENGTH(p_items_json);                                   -- 3. items priced from the live menu, then frozen
    WHILE v_i < v_len DO
        SET v_dish_id = JSON_VALUE(p_items_json, CONCAT('$[', v_i, '].dish_id'));
        SET v_qty     = JSON_VALUE(p_items_json, CONCAT('$[', v_i, '].quantity'));
        SET v_price   = NULL;
        SELECT price INTO v_price FROM stall_dish
         WHERE stall_id = v_stall_id AND dish_id = v_dish_id AND is_available = 1;
        IF v_price IS NULL THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Dish is not on the menu at this stall';
        END IF;
        INSERT INTO preorder_item (preorder_id, stall_id, dish_id, quantity, unit_price)
        VALUES (p_preorder_id, v_stall_id, v_dish_id, v_qty, v_price);
        SET v_i = v_i + 1;
    END WHILE;

    UPDATE preorder SET total_amount =                                       -- 4. controlled denormalisation
        (SELECT SUM(quantity * unit_price) FROM preorder_item WHERE preorder_id = p_preorder_id)
     WHERE preorder_id = p_preorder_id;

    UPDATE collection_slot SET booked = booked + 1 WHERE slot_id = p_slot_id;  -- 5. consume the seat
    COMMIT;
END;

-- 3.4 sp_cancel_preorder: cancel the user's own booking and free its seat.
--     user_id is part of the WHERE, so a user can only cancel their own booking (a wrong user looks like
--     'not found' and learns nothing). The status is updated and the seat returned in one transaction;
--     'booked > 0' keeps the counter from going below zero even if data was edited by hand.
CREATE PROCEDURE sp_cancel_preorder(IN p_preorder_id BIGINT UNSIGNED, IN p_user_id CHAR(36))
BEGIN
    DECLARE v_slot_id BIGINT UNSIGNED;
    DECLARE v_status  VARCHAR(20);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

    START TRANSACTION;
    SELECT slot_id, status INTO v_slot_id, v_status
      FROM preorder WHERE preorder_id = p_preorder_id AND user_id = p_user_id FOR UPDATE;  -- lock the booking
    IF v_slot_id IS NULL THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Pre-order not found for this user';
    END IF;
    IF v_status NOT IN ('pending','confirmed') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Only pending or confirmed pre-orders can be cancelled';
    END IF;
    UPDATE preorder SET status = 'cancelled' WHERE preorder_id = p_preorder_id;
    UPDATE collection_slot SET booked = booked - 1 WHERE slot_id = v_slot_id AND booked > 0;
    COMMIT;
END;

-- 3.5 sp_recalc_preorder_total: recompute total_amount from the items.
--     A single UPDATE is atomic on its own, so this one has no transaction of its own and joins the caller's.
--     COALESCE(..., 0) covers an order whose items were all removed.
CREATE PROCEDURE sp_recalc_preorder_total(IN p_preorder_id BIGINT UNSIGNED)
BEGIN
    UPDATE preorder SET total_amount = COALESCE(
        (SELECT SUM(quantity * unit_price) FROM preorder_item WHERE preorder_id = p_preorder_id), 0)
     WHERE preorder_id = p_preorder_id;
END;

-- 3.6 sp_record_grade: update the stall's grade and add a history row together.
--     The FOR UPDATE inside EXISTS locks the stall row before the date test, so two imports for one stall
--     cannot interleave. ROW_COUNT() is 0 both for a missing stall and for an identical re-send of the same
--     grade, hence the combined message; either way nothing is written.
CREATE PROCEDURE sp_record_grade(
    IN p_stall_id INT UNSIGNED, IN p_grade CHAR(1), IN p_demerits SMALLINT UNSIGNED, IN p_awarded_on DATE)
BEGIN
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    START TRANSACTION;
    -- the stall row caches the NEWEST grade, so an older one would make it disagree with the history
    IF EXISTS (SELECT 1 FROM stall WHERE stall_id = p_stall_id AND grade_awarded_on > p_awarded_on FOR UPDATE) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'A newer hygiene grade is already recorded for this stall';
    END IF;
    UPDATE stall SET hygiene_grade = p_grade, demerit_points = p_demerits, grade_awarded_on = p_awarded_on
     WHERE stall_id = p_stall_id;
    IF ROW_COUNT() = 0 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Stall does not exist or grade unchanged';
    END IF;
    INSERT INTO stall_grade_history (stall_id, hygiene_grade, demerit_points, awarded_on)
    VALUES (p_stall_id, p_grade, p_demerits, p_awarded_on);
    COMMIT;
END;

-- 3.7 sp_upsert_rating: insert or update a user's vote for a stall and return the rating id.
--     One statement, so it is atomic without a transaction of its own; the API commits it before the MongoDB
--     write (see app/reviews.py). ON DUPLICATE KEY fires on uq_rating_user_stall. LAST_INSERT_ID(rating_id) is
--     the MariaDB idiom that makes LAST_INSERT_ID() return the existing row's id on the update path too.
--     COALESCE keeps the current review_doc_id when the caller passes NULL (a score-only vote).
CREATE PROCEDURE sp_upsert_rating(
    IN p_user_id CHAR(36), IN p_stall_id INT UNSIGNED, IN p_score TINYINT UNSIGNED,
    IN p_review_doc_id CHAR(24), OUT p_rating_id BIGINT UNSIGNED)
BEGIN
    INSERT INTO rating (user_id, stall_id, score, review_doc_id)
    VALUES (p_user_id, p_stall_id, p_score, p_review_doc_id)
    ON DUPLICATE KEY UPDATE score = VALUES(score),
                            review_doc_id = COALESCE(VALUES(review_doc_id), review_doc_id),
                            rating_id = LAST_INSERT_ID(rating_id);
    SET p_rating_id = LAST_INSERT_ID();
END;

-- 3.8 sp_refresh_stall_scores: rebuild mv_stall_scores in one transaction.
--     DELETE + INSERT inside one transaction: other sessions keep reading the old snapshot (InnoDB MVCC) until
--     COMMIT, so a reader never sees an empty or half-filled table. A failure rolls back to the old snapshot.
CREATE PROCEDURE sp_refresh_stall_scores()
BEGIN
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    START TRANSACTION;
    DELETE FROM mv_stall_scores;
    INSERT INTO mv_stall_scores (stall_id, stall_name, review_count, raw_mean, bayesian_score, histogram, refreshed_at)
    SELECT stall_id, stall_name, review_count, raw_mean, bayesian_score, histogram, NOW() FROM v_stall_scores;
    COMMIT;
END;

-- 3.9 sp_cuisine_descendants: a cuisine and all its sub-cuisines (recursive CTE).
CREATE PROCEDURE sp_cuisine_descendants(IN p_root INT UNSIGNED)
READS SQL DATA
BEGIN
    WITH RECURSIVE tree AS (
        SELECT c.cuisine_id, c.parent_cuisine_id, c.name, 0 AS depth
          FROM cuisine c WHERE c.cuisine_id = p_root
        UNION ALL
        SELECT c.cuisine_id, c.parent_cuisine_id, c.name, t.depth + 1
          FROM cuisine c JOIN tree t ON c.parent_cuisine_id = t.cuisine_id
    )
    SELECT cuisine_id, parent_cuisine_id, name, depth FROM tree ORDER BY depth, name;
END;

-- 3.10 sp_stalls_near: active stalls within a radius in metres, nearest first.
--      This is what the live "near me" endpoint calls. ST_Distance_Sphere gives great-circle metres on lat/long.
--      A distance predicate cannot use the SPATIAL index, so the distance is worked out for every active stall's
--      centre; that is cheap at this data size (a few thousand stalls). MongoDB's $geoNear version of this
--      query exists only for the benchmark (bench/bench.py).
CREATE PROCEDURE sp_stalls_near(IN p_lat DECIMAL(9,6), IN p_lon DECIMAL(9,6), IN p_radius_m INT, IN p_limit INT)
READS SQL DATA
BEGIN
    SELECT s.stall_id, s.name AS stall_name, h.centre_id, h.name AS centre_name, s.hygiene_grade,
           ROUND(ST_Distance_Sphere(h.geom, POINT(p_lon, p_lat))) AS metres
      FROM stall s
      JOIN hawker_centre h ON h.centre_id = s.centre_id
     WHERE s.is_active = 1
       AND ST_Distance_Sphere(h.geom, POINT(p_lon, p_lat)) <= p_radius_m
     ORDER BY metres, s.name
     LIMIT p_limit;
END;

-- ============================================================================
-- 4. VIEWS (in dependency order): the read models the web app queries
-- ============================================================================

-- 4.1 v_cuisine_tree: every cuisine with its depth and a breadcrumb ("Chinese > Hainanese").
CREATE VIEW v_cuisine_tree AS
WITH RECURSIVE tree AS (
    SELECT c.cuisine_id, c.parent_cuisine_id, c.name, c.region, 0 AS depth,
           CAST(c.name AS CHAR(500)) AS breadcrumb, c.cuisine_id AS root_id
      FROM cuisine c WHERE c.parent_cuisine_id IS NULL
    UNION ALL
    SELECT c.cuisine_id, c.parent_cuisine_id, c.name, c.region, t.depth + 1,
           CONCAT(t.breadcrumb, ' > ', c.name), t.root_id
      FROM cuisine c JOIN tree t ON c.parent_cuisine_id = t.cuisine_id
)
SELECT cuisine_id, parent_cuisine_id, name, region, depth, breadcrumb, root_id FROM tree;

-- 4.2 v_stall_scores: Bayesian score (n*mean + m*C) / (n + m), C = global mean, m = 5.
--     Same formula as the MongoDB pipeline.
--     Why Bayesian: a stall with one 5-star vote should not outrank one with 200 votes averaging 4.6. Each stall
--     is pulled towards the global mean C as if it had m = 5 extra average votes; the pull fades as n grows.
--     Stalls with no ratings get exactly C. The LEFT JOIN keeps them, and the histogram is a JSON object of counts.
CREATE VIEW v_stall_scores AS
WITH prior AS (
    SELECT AVG(score) AS global_mean, 5.0 AS m FROM rating
),
agg AS (
    SELECT r.stall_id,
           COUNT(*)         AS review_count,
           AVG(r.score)     AS raw_mean,
           SUM(r.score = 5) AS n5, SUM(r.score = 4) AS n4, SUM(r.score = 3) AS n3,
           SUM(r.score = 2) AS n2, SUM(r.score = 1) AS n1
      FROM rating r
     GROUP BY r.stall_id
)
SELECT s.stall_id,
       s.name AS stall_name,
       COALESCE(a.review_count, 0) AS review_count,
       ROUND(a.raw_mean, 2)        AS raw_mean,
       ROUND((COALESCE(a.review_count, 0) * COALESCE(a.raw_mean, p.global_mean) + p.m * p.global_mean)
             / NULLIF(COALESCE(a.review_count, 0) + p.m, 0), 3) AS bayesian_score,
       JSON_OBJECT('5', COALESCE(a.n5,0), '4', COALESCE(a.n4,0), '3', COALESCE(a.n3,0),
                   '2', COALESCE(a.n2,0), '1', COALESCE(a.n1,0)) AS histogram
  FROM stall s
  CROSS JOIN prior p
  LEFT JOIN agg a ON a.stall_id = s.stall_id
 WHERE s.is_active = 1;

-- 4.3 v_stall_directory: the main read model (stall, centre, cuisine, scores, tags, open today).
--     A plain (not materialised) view, so it is always current. is_suspended and centre_open_today are worked
--     out from CURDATE() with the same half-open test as the closure table. The scalar subqueries (favourites,
--     tags, cheapest dish) are each served by an index on stall_id, so they stay cheap per row.
CREATE VIEW v_stall_directory AS
SELECT s.stall_id,
       s.name              AS stall_name,
       s.unit_number,
       h.centre_id,
       h.name              AS centre_name,
       h.address_myenv,
       h.postal_code,
       h.latitude,
       h.longitude,
       h.is_sheltered,
       c.cuisine_id,
       c.name              AS cuisine_name,
       s.hygiene_grade,
       s.demerit_points,
       s.grade_awarded_on,
       s.is_active,
       (s.suspension_start IS NOT NULL AND CURDATE() >= s.suspension_start AND CURDATE() < s.suspension_end) AS is_suspended,
       NOT EXISTS (SELECT 1 FROM centre_closure cc
                    WHERE cc.centre_id = h.centre_id AND CURDATE() >= cc.starts_on AND CURDATE() < cc.ends_on) AS centre_open_today,
       sc.review_count,
       sc.raw_mean,
       sc.bayesian_score,
       (SELECT COUNT(*) FROM favourite f WHERE f.stall_id = s.stall_id) AS favourite_count,
       (SELECT GROUP_CONCAT(t.label ORDER BY t.label SEPARATOR ', ')
          FROM stall_tag st JOIN tag t ON t.tag_id = st.tag_id WHERE st.stall_id = s.stall_id) AS tags,
       (SELECT MIN(sd.price) FROM stall_dish sd WHERE sd.stall_id = s.stall_id AND sd.is_available = 1) AS cheapest_dish
  FROM stall s
  JOIN hawker_centre h ON h.centre_id = s.centre_id
  LEFT JOIN cuisine  c ON c.cuisine_id = s.cuisine_id
  LEFT JOIN v_stall_scores sc ON sc.stall_id = s.stall_id;

-- 4.4 v_stall_rank_in_centre: window functions for rank in centre, overall rank and percentile.
--     RANK leaves gaps after ties (1,1,3) inside a centre; DENSE_RANK does not (1,1,2) for the overall rank.
--     vs_centre_mean is how far a stall sits above or below its own centre's average.
CREATE VIEW v_stall_rank_in_centre AS
SELECT d.centre_id, d.centre_name, d.stall_id, d.stall_name, d.cuisine_name, d.hygiene_grade,
       d.raw_mean, d.bayesian_score, d.review_count,
       RANK()       OVER (PARTITION BY d.centre_id ORDER BY d.bayesian_score DESC) AS rank_in_centre,
       DENSE_RANK() OVER (ORDER BY d.bayesian_score DESC)                          AS rank_overall,
       ROUND(PERCENT_RANK() OVER (ORDER BY d.bayesian_score), 3)                   AS percentile,
       ROUND(AVG(d.bayesian_score) OVER (PARTITION BY d.centre_id), 3)             AS centre_mean,
       ROUND(d.bayesian_score - AVG(d.bayesian_score) OVER (PARTITION BY d.centre_id), 3) AS vs_centre_mean
  FROM v_stall_directory d
 WHERE d.is_active = 1;

-- 4.5 v_centre_status_today: open or closed today per centre, with the next closure.
CREATE VIEW v_centre_status_today AS
SELECT h.centre_id, h.name, h.is_sheltered, h.latitude, h.longitude, h.no_of_food_stalls,
       cc.starts_on, cc.ends_on, cc.reason,
       CASE WHEN cc.closure_id IS NULL THEN 'open' ELSE 'closed' END AS status,
       (SELECT COUNT(*) FROM stall s WHERE s.centre_id = h.centre_id AND s.is_active = 1) AS active_stalls,
       (SELECT MIN(c2.starts_on) FROM centre_closure c2 WHERE c2.centre_id = h.centre_id AND c2.starts_on > CURDATE()) AS next_closure_on
  FROM hawker_centre h
  LEFT JOIN centre_closure cc ON cc.centre_id = h.centre_id AND CURDATE() >= cc.starts_on AND CURDATE() < cc.ends_on;

-- 4.6 v_slot_availability: collection slots with seats left.
CREATE VIEW v_slot_availability AS
SELECT cs.slot_id, cs.stall_id, s.name AS stall_name, cs.opens_at, cs.closes_at, cs.capacity, cs.booked,
       (cs.capacity - cs.booked) AS seats_left,
       (cs.booked >= cs.capacity) AS is_full,
       (cs.opens_at > NOW())     AS is_future
  FROM collection_slot cs
  JOIN stall s ON s.stall_id = cs.stall_id;

-- 4.7 v_hygiene_vs_sentiment: rating stats per hygiene grade (does sentiment track hygiene?).
--     MEDIAN is only a window function in MariaDB, so it is computed per grade in the inner query and then
--     picked with MAX in the GROUP BY (every row of a grade carries the same median). The LEFT JOIN keeps graded
--     stalls with no ratings in the stall count.
CREATE VIEW v_hygiene_vs_sentiment AS
SELECT g.hygiene_grade,
       COUNT(DISTINCT g.stall_id)      AS stalls,
       COUNT(g.rating_id)              AS ratings,
       ROUND(AVG(g.score), 3)          AS mean_score,
       ROUND(STDDEV_SAMP(g.score), 3)  AS sd_score,
       MAX(g.median_score)             AS median_score,
       ROUND(AVG(g.demerit_points), 2) AS mean_demerits
  FROM (
        SELECT s.hygiene_grade, s.stall_id, s.demerit_points, r.rating_id, r.score,
               MEDIAN(r.score) OVER (PARTITION BY s.hygiene_grade) AS median_score
          FROM stall s
          LEFT JOIN rating r ON r.stall_id = s.stall_id
         WHERE s.hygiene_grade IS NOT NULL
       ) g
 GROUP BY g.hygiene_grade
 ORDER BY g.hygiene_grade;
