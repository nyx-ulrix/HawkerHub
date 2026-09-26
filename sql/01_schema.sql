-- ============================================================================
--  HawkerHub — relational schema (MariaDB 11.8, InnoDB)
--  INF2003 Database Systems
--
--  Written for a restricted database user, as on managed MariaDB hosting and in
--  the local instance scripts/localdb.py sets up: GRANT ALL on this one database
--  but no SUPER, with the binary log on, so CREATE TRIGGER / CREATE FUNCTION are
--  refused (error 1419).
--  Every rule the original PostgreSQL design put in triggers, functions or
--  EXCLUDE constraints therefore lives in one of three places instead:
--    * CHECK / UNIQUE / composite FOREIGN KEY constraints (declarative, always on)
--    * stored PROCEDURES that own a transaction and take row locks
--      (overlap guards, booking, grade changes, denormalised totals)
--    * views (recursive CTE, window functions, Bayesian scoring)
--
--  Run against the target database (no CREATE DATABASE here; scripts/localdb.py
--  creates it):  python etl/load.py --schema-only
--           or   .localdb\mariadb\bin\mariadb -h127.0.0.1 -P3307 -uhawkerhub -phawkerhub hawkerhub < sql/01_schema.sql
--  Companion files: sql/02_verification.sql (checks and negative tests),
--  mongo/01_collections.js and mongo/02_pipelines.js (the document store).
--
--  Sections: 0 session · 1 teardown · 2 tables · 3 procedures · 4 views
-- ============================================================================

SET NAMES utf8mb4;
SET time_zone = '+08:00';
SET SESSION sql_mode = 'STRICT_TRANS_TABLES,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO';

-- ============================================================================
-- 1. TEARDOWN (idempotent re-run)
-- ============================================================================
-- Run this first when rebuilding from scratch. It drops every view, procedure and table in
-- dependency order (views before tables, child tables before parents) so the build script can be
-- re-run at any time. Nothing here is needed for a fresh, empty database — every statement uses
-- IF EXISTS. The full build in the right order is: 1 Teardown -> 2 Tables -> 3 Procedures -> 4 Views,
-- then `python etl/load.py` to load the NEA data and the generated community data.
--
-- Why views and procedures are dropped first: MariaDB lets you drop a table that a view depends
-- on, leaving a broken view behind; dropping in reverse dependency order keeps the database clean.
-- ----------------------------------------------------------------------------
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
-- 2. TABLES, KEYS AND CONSTRAINTS
-- ============================================================================
-- 16 tables, in parent-before-child order (foreign keys need their target to exist).
--
-- Relationship types demonstrated:
--   1:M   hawker_centre -> stall, hawker_centre -> centre_closure, stall -> stall_grade_history
--   M:1   stall -> cuisine (nullable)
--   recursive 1:M   cuisine -> cuisine (Hainanese under Chinese)
--   M:M   stall <-> dish via stall_dish (carries price / is_signature),
--         stall <-> tag via stall_tag (carries who tagged it and when),
--         app_user <-> stall via rating and favourite
--   identifying 1:M   preorder -> preorder_item (ON DELETE CASCADE)
--   composite FKs     preorder_item(stall_id, dish_id) -> stall_dish  (you cannot order a dish the stall doesn't sell)
--                     preorder(slot_id, stall_id) -> collection_slot  (a booking cannot point at another stall's slot)
--
-- Integrity rules live in three places:
--   * CHECK / UNIQUE / FOREIGN KEY constraints in this part (always on, enforced by InnoDB)
--   * stored procedures in part 3 (rules that need a transaction or a row lock, e.g. no overlapping windows)
--   * views in part 4 (derived data such as the Bayesian score)
--
-- Why there are no triggers or functions: the managed database user has no SUPER privilege and the
-- server runs with binary logging on, so CREATE TRIGGER / CREATE FUNCTION are refused (error 1419).
-- Everything the original PostgreSQL design did with triggers is done in procedures instead.
--
-- Column type notes: money is DECIMAL (never FLOAT), user ids are CHAR(36) UUIDs, dates are DATE and
-- timestamps DATETIME in Singapore time (+08:00, set per session), geography is a native POINT with a
-- SPATIAL INDEX, JSON columns are validated with CHECK (JSON_VALID(...)).
-- ----------------------------------------------------------------------------

-- 2.1 hawker_centre — NEA "Dates of Hawker Centres Closure" + "Hawker Centres (GEOJSON)"
--
--   hawker_centre — one row per NEA hawker centre (real data: "Dates of Hawker Centres Closure").
--   nea_dataset_ref is the NEA serial number (UNIQUE) so re-imports update instead of duplicating.
--   geom is a native POINT(longitude, latitude) with a SPATIAL INDEX; sp_stalls_near uses
--   ST_Distance_Sphere on it. The two bounding-box CHECKs catch a swapped lat/long on import
--   (Singapore lies within 1.15..1.50 N, 103.55..104.10 E).
CREATE TABLE hawker_centre (
    centre_id            INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    nea_dataset_ref      VARCHAR(32)   NOT NULL,       -- serial_no in the NEA closure dataset
    name                 VARCHAR(150)  NOT NULL,
    address_myenv        VARCHAR(255),
    postal_code          CHAR(6),
    latitude             DECIMAL(9,6)  NOT NULL,
    longitude            DECIMAL(9,6)  NOT NULL,
    geom                 POINT         NOT NULL,      -- native spatial type, POINT(longitude, latitude) WGS-84; SPATIAL INDEX needs NOT NULL
    no_of_food_stalls    INT UNSIGNED  NOT NULL DEFAULT 0,
    no_of_market_stalls  INT UNSIGNED  NOT NULL DEFAULT 0,
    is_sheltered         TINYINT(1)    NOT NULL DEFAULT 1,
    description          TEXT,
    photo_url            VARCHAR(255),
    ingested_at          DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT uq_centre_dataset_ref  UNIQUE (nea_dataset_ref),
    CONSTRAINT ck_centre_name_present CHECK (CHAR_LENGTH(TRIM(name)) > 0),
    CONSTRAINT ck_centre_postal       CHECK (postal_code IS NULL OR postal_code REGEXP '^[0-9]{6}$'),
    CONSTRAINT ck_centre_lat_sg       CHECK (latitude  BETWEEN 1.15 AND 1.50),     -- swapped lat/long on import
    CONSTRAINT ck_centre_lon_sg       CHECK (longitude BETWEEN 103.55 AND 104.10),
    SPATIAL INDEX ix_centre_geom (geom)
) ENGINE=InnoDB;

-- 2.2 centre_closure — [starts_on, ends_on) half-open, like the original daterange.
--     "No overlapping windows per centre" is enforced by sp_add_closure (row lock on the centre).
--
--   centre_closure — cleaning / works closures, [starts_on, ends_on) half-open like a date range.
--   "A centre cannot have two overlapping closure windows" cannot be a CHECK (it spans rows), so it is
--   enforced by sp_add_closure, which locks the centre row and checks for overlap before inserting.
--   ck_closure_bounded guarantees the window is non-empty; ck_closure_reason is a constrained enum.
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

-- 2.3 cuisine — recursive 1:M (Hainanese under Chinese). MariaDB forbids AUTO_INCREMENT columns in CHECK,
--     so "not its own parent" is guarded in the application layer.
--
--   cuisine — recursive hierarchy via parent_cuisine_id -> cuisine_id (self-referencing FK, ON DELETE SET NULL).
--   v_cuisine_tree walks it with WITH RECURSIVE; sp_cuisine_descendants(root) lists a subtree so a search
--   for "Chinese" also matches Hainanese, Teochew, ... MariaDB forbids AUTO_INCREMENT columns inside a
--   CHECK, so "not its own parent" is guarded in the application.
CREATE TABLE cuisine (
    cuisine_id        INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    parent_cuisine_id INT UNSIGNED,
    name              VARCHAR(80) NOT NULL,
    region            VARCHAR(80),

    CONSTRAINT uq_cuisine_name UNIQUE (name),
    CONSTRAINT fk_cuisine_parent FOREIGN KEY (parent_cuisine_id) REFERENCES cuisine (cuisine_id) ON DELETE SET NULL,
    INDEX ix_cuisine_parent (parent_cuisine_id)
) ENGINE=InnoDB;

-- 2.4 stall — opening hours and marketing profile live in MongoDB stall_profiles (_id = stall_id)
--
--   stall — the core entity: one food stall in a centre (generated; NEA does not publish stall lists).
--   UNIQUE (centre_id, unit_number) means one stall per unit; licence_no is UNIQUE.
--   Hygiene fields mirror NEA's grading: hygiene_grade A-D (CHECK), demerit_points 0-24 (CHECK),
--   suspension window as two dates with a CHECK that the end is after the start.
--   ck_stall_grade_date: a grade date without a grade is meaningless, so it is refused.
--   Opening hours, photos and marketing text live in the MongoDB stall_profiles document.
--   FULLTEXT INDEX on name powers the keyword search (MATCH ... AGAINST ... IN BOOLEAN MODE).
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
    CONSTRAINT ck_stall_grade_date CHECK (grade_awarded_on IS NULL OR hygiene_grade IS NOT NULL),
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

-- 2.5 stall_grade_history — append-only; written by sp_record_grade together with the stall row
--
--   stall_grade_history — append-only log of NEA grades per stall.
--   UNIQUE (stall_id, awarded_on) means one award per day; sp_record_grade writes this row and updates
--   the stall row in ONE transaction, so the current grade and the history never disagree.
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
    CONSTRAINT ck_grade_hist_demerits CHECK (demerit_points BETWEEN 0 AND 24),
    INDEX ix_grade_hist_stall (stall_id, awarded_on DESC)
) ENGINE=InnoDB;

-- 2.6 dish
--
--   dish — catalogue of dishes (Hainanese Chicken Rice, Laksa, ...), independent of any stall.
--   romanised_name lets the FULLTEXT index match dialect spellings ("hai nan ji fan").
CREATE TABLE dish (
    dish_id        INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    name           VARCHAR(120) NOT NULL,
    romanised_name VARCHAR(120),
    description    VARCHAR(255),

    CONSTRAINT uq_dish_name UNIQUE (name),
    FULLTEXT INDEX ix_dish_name_ft (name, romanised_name)
) ENGINE=InnoDB;

-- 2.7 stall_dish — M:M with relationship attributes
--
--   stall_dish — the M:M between stall and dish with relationship attributes:
--   price (what THIS stall charges), is_signature, is_available. Composite primary key (stall_id, dish_id).
--   It is also the target of the composite FK from preorder_item, which is how the database itself
--   refuses an order for a dish the stall does not sell.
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

-- 2.8 tag
--
--   tag — community labels with a constrained category (dietary / price / queue / seating / general).
CREATE TABLE tag (
    tag_id   INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    label    VARCHAR(40) NOT NULL,
    category VARCHAR(20) NOT NULL DEFAULT 'general',

    CONSTRAINT uq_tag_label UNIQUE (label),
    CONSTRAINT ck_tag_category CHECK (category IN ('dietary','price','queue','seating','general'))
) ENGINE=InnoDB;

-- 2.9 app_user — password_hash must be bcrypt/argon2: the CHECK makes a plaintext password unstorable
--
--   app_user — accounts. user_id is a CHAR(36) UUID generated by the database (DEFAULT (UUID())).
--   email uses a case-insensitive collation (the MariaDB equivalent of PostgreSQL citext) and a shape CHECK.
--   ck_user_hash_not_plain is the security constraint: password_hash must start with a bcrypt ($2a/$2b/$2y)
--   or argon2 prefix, so a plaintext password can never be stored, whatever the application does.
--   role is a constrained enum: member / stall_owner / moderator / admin.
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
    CONSTRAINT ck_user_hash_not_plain CHECK (password_hash REGEXP '^\\$(2[aby]|argon2)')
) ENGINE=InnoDB;

-- 2.10 stall_tag — M:M carrying provenance
--
--   stall_tag — M:M between stall and tag that records provenance: who tagged it (tagged_by, FK to app_user,
--   SET NULL if the user is deleted) and when. The composite primary key prevents duplicate tags.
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

-- 2.11 rating — relational fact row; the review body lives in MongoDB reviews (review_doc_id = ObjectId hex)
--
--   rating — the relational fact row for one user's score of one stall (1-5, CHECK).
--   UNIQUE (user_id, stall_id) = one vote per user per stall (stops ballot stuffing skewing the average).
--   review_doc_id holds the MongoDB ObjectId (24 hex chars, CHECK) of the review text; the document holds
--   rating_id back (two-way link). ix_rating_doc supports the reconciliation sweeper that looks for
--   ratings whose document is missing.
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

-- 2.12 favourite
--
--   favourite — M:M between app_user and stall with saved_at; composite PK, cascades on either side.
CREATE TABLE favourite (
    user_id  CHAR(36)     NOT NULL,
    stall_id INT UNSIGNED NOT NULL,
    saved_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,

    PRIMARY KEY (user_id, stall_id),
    CONSTRAINT fk_favourite_user  FOREIGN KEY (user_id)  REFERENCES app_user (user_id) ON DELETE CASCADE,
    CONSTRAINT fk_favourite_stall FOREIGN KEY (stall_id) REFERENCES stall (stall_id)   ON DELETE CASCADE,
    INDEX ix_favourite_stall (stall_id)
) ENGINE=InnoDB;

-- 2.13 collection_slot — [opens_at, closes_at); overlap per stall guarded by sp_add_slot
--
--   collection_slot — a pre-order pick-up window [opens_at, closes_at) with capacity and booked count.
--   ck_slot_booked (booked BETWEEN 0 AND capacity) is the oversell backstop; sp_book_preorder is the
--   guarded path that normally prevents it. Overlapping windows per stall are refused by sp_add_slot.
--   UNIQUE (slot_id, stall_id) exists only so preorder can hold a composite FK to it.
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

-- 2.14 preorder — composite FK (slot_id, stall_id): a booking cannot point at another stall's slot
--
--   preorder — a booking. Composite FK (slot_id, stall_id) -> collection_slot ties the booking to a slot OF
--   THE SAME STALL. status is a constrained enum; ck_preorder_collected ties collected_at to the
--   'collected' status; total_amount is denormalised and maintained by sp_book_preorder /
--   sp_recalc_preorder_total (controlled denormalisation, since triggers are unavailable).
CREATE TABLE preorder (
    preorder_id  BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    user_id      CHAR(36)        NOT NULL,
    stall_id     INT UNSIGNED    NOT NULL,
    slot_id      BIGINT UNSIGNED NOT NULL,
    status       VARCHAR(20)     NOT NULL DEFAULT 'pending',
    total_amount DECIMAL(8,2)    NOT NULL DEFAULT 0,          -- denormalised; maintained by sp_book_preorder / sp_recalc_preorder_total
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

-- 2.15 preorder_item — identifying 1:M; composite FK (stall_id, dish_id) -> stall_dish:
--      you cannot order a dish from a stall that does not sell it.
--
--   preorder_item — identifying 1:M under preorder (ON DELETE CASCADE) and the composite FK
--   (stall_id, dish_id) -> stall_dish that encodes the business rule "only dishes this stall sells".
--   unit_price is frozen at booking time so later menu changes do not rewrite old orders.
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

-- 2.16 mv_stall_scores — materialised copy of v_stall_scores (MariaDB has no MATERIALIZED VIEW);
--      refreshed atomically by sp_refresh_stall_scores. Benchmarked against Mongo stall_profiles.
--
--   mv_stall_scores — MariaDB has no MATERIALIZED VIEW, so this table is the materialised copy of the
--   v_stall_scores view, refreshed atomically by sp_refresh_stall_scores (DELETE + INSERT in one
--   transaction). histogram is a JSON column validated with CHECK (JSON_VALID()). Benchmarked against
--   the MongoDB stall_profiles document (both answer "top 20 stalls" in under a millisecond).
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
-- 3. STORED PROCEDURES  (each owns its transaction; SIGNAL 45000 = business-rule violation)
-- ============================================================================
-- 10 procedures. Each one owns its own transaction (START TRANSACTION ... COMMIT) and has an EXIT
-- HANDLER that rolls back and re-raises on any error, so a caller never sees a half-applied change.
-- Business-rule violations are raised with SIGNAL SQLSTATE '45000' and a readable MESSAGE_TEXT;
-- the application shows that text to the user (PyMySQL errno 1644).
--
-- Call pattern from the console:
--   CALL sp_add_closure(1, '2026-12-07', '2026-12-09', 'cleaning', NULL, @id);  SELECT @id;
--   CALL sp_book_preorder('<user uuid>', <slot id>, '[{"dish_id": 1, "quantity": 2}]', @preorder);  SELECT @preorder;
--
-- Concurrency: sp_book_preorder takes SELECT ... FOR UPDATE on the slot row, so concurrent bookings
-- queue behind one another and only one wins the last seat; ck_slot_booked is the backstop if anything
-- slips past. tests/test_concurrency.py races 8 clients on a 1-seat slot to prove it.
-- ----------------------------------------------------------------------------

-- 3.1 Closure windows may not overlap for a centre (replaces EXCLUDE USING gist).
--     Locks the centre row so two concurrent inserts serialise on it.
--
--   sp_add_closure — insert a closure window for a centre, refusing overlaps.
--   Locks the centre row (SELECT ... FOR UPDATE) so two concurrent inserts for the same centre serialise,
--   then checks starts_on < existing.ends_on AND ends_on > existing.starts_on (the half-open overlap test).
--   This replaces PostgreSQL's EXCLUDE USING gist constraint, which MariaDB lacks.
CREATE PROCEDURE sp_add_closure(
    IN p_centre_id INT UNSIGNED, IN p_starts_on DATE, IN p_ends_on DATE,
    IN p_reason VARCHAR(20), IN p_remarks VARCHAR(255), OUT p_closure_id INT UNSIGNED)
BEGIN
    DECLARE v_exists INT;
    DECLARE v_clash  INT;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

    START TRANSACTION;
    SELECT COUNT(*) INTO v_exists FROM hawker_centre WHERE centre_id = p_centre_id FOR UPDATE;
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

-- 3.2 Collection slots may not overlap for a stall (replaces the second EXCLUDE constraint).
--
--   sp_add_slot — same pattern as sp_add_closure for collection slots of a stall: row lock, overlap
--   check, insert, OUT parameter with the new slot id.
CREATE PROCEDURE sp_add_slot(
    IN p_stall_id INT UNSIGNED, IN p_opens_at DATETIME, IN p_closes_at DATETIME,
    IN p_capacity INT UNSIGNED, OUT p_slot_id BIGINT UNSIGNED)
BEGIN
    DECLARE v_exists INT;
    DECLARE v_clash  INT;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

    START TRANSACTION;
    SELECT COUNT(*) INTO v_exists FROM stall WHERE stall_id = p_stall_id FOR UPDATE;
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

-- 3.3 Guarded booking: SELECT ... FOR UPDATE on the slot serialises concurrent callers;
--     ck_slot_booked is the backstop. p_items_json: [{"dish_id":7,"quantity":2}, ...]
--
--   sp_book_preorder — THE concurrency-control demo.
--   1. SELECT ... FOR UPDATE on the slot: concurrent callers queue here.
--   2. Refuse if booked >= capacity ('Slot is full').
--   3. Insert the preorder header, then one preorder_item per element of the JSON array, pricing each
--      from stall_dish (refuses dishes not on the menu or unavailable).
--   4. Set the denormalised total, increment booked, COMMIT. Any error -> ROLLBACK + RESIGNAL.
--   The JSON parameter is validated with JSON_VALID / JSON_TYPE and read with JSON_VALUE.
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
      FROM collection_slot WHERE slot_id = p_slot_id FOR UPDATE;          -- 1. lock the slot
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

-- 3.4 Cancel a booking and release its seat, atomically.
--
--   sp_cancel_preorder — cancel a pending/confirmed booking and release its seat in one transaction.
--   Only the owning user can cancel (user_id is checked); booked never goes below zero.
CREATE PROCEDURE sp_cancel_preorder(IN p_preorder_id BIGINT UNSIGNED, IN p_user_id CHAR(36))
BEGIN
    DECLARE v_slot_id BIGINT UNSIGNED;
    DECLARE v_status  VARCHAR(20);
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

    START TRANSACTION;
    SELECT slot_id, status INTO v_slot_id, v_status
      FROM preorder WHERE preorder_id = p_preorder_id AND user_id = p_user_id FOR UPDATE;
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

-- 3.5 Recompute the denormalised total after ad-hoc item edits.
--
--   sp_recalc_preorder_total — recompute total_amount from the items after an ad-hoc edit
--   (the job a trigger would normally do).
CREATE PROCEDURE sp_recalc_preorder_total(IN p_preorder_id BIGINT UNSIGNED)
BEGIN
    UPDATE preorder SET total_amount = COALESCE(
        (SELECT SUM(quantity * unit_price) FROM preorder_item WHERE preorder_id = p_preorder_id), 0)
     WHERE preorder_id = p_preorder_id;
END;

-- 3.6 Record a new NEA grade: stall row and history row change together or not at all.
--
--   sp_record_grade — record a new NEA grade: updates the stall AND appends to stall_grade_history in
--   one transaction. If the history UNIQUE (stall_id, awarded_on) fires, both changes roll back.
CREATE PROCEDURE sp_record_grade(
    IN p_stall_id INT UNSIGNED, IN p_grade CHAR(1), IN p_demerits SMALLINT UNSIGNED, IN p_awarded_on DATE)
BEGIN
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    START TRANSACTION;
    UPDATE stall SET hygiene_grade = p_grade, demerit_points = p_demerits, grade_awarded_on = p_awarded_on
     WHERE stall_id = p_stall_id;
    IF ROW_COUNT() = 0 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Stall does not exist or grade unchanged';
    END IF;
    INSERT INTO stall_grade_history (stall_id, hygiene_grade, demerit_points, awarded_on)
    VALUES (p_stall_id, p_grade, p_demerits, p_awarded_on);
    COMMIT;
END;

-- 3.7 One vote per (user, stall): insert or update in a single statement, return the rating id.
--
--   sp_upsert_rating — one vote per user per stall, as a single INSERT ... ON DUPLICATE KEY UPDATE.
--   Returns the rating id (new or existing) through the OUT parameter; the app stores it in the MongoDB
--   review document as rating_ref. The first database write of the cross-store protocol (the SQL row is written before the MongoDB document).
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

-- 3.8 Materialised-view refresh (atomic swap inside one transaction).
--
--   sp_refresh_stall_scores — rebuild mv_stall_scores from v_stall_scores atomically.
--   Readers never see an empty table because DELETE and INSERT are in the same transaction.
CREATE PROCEDURE sp_refresh_stall_scores()
BEGIN
    DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;
    START TRANSACTION;
    DELETE FROM mv_stall_scores;
    INSERT INTO mv_stall_scores (stall_id, stall_name, review_count, raw_mean, bayesian_score, histogram, refreshed_at)
    SELECT stall_id, stall_name, review_count, raw_mean, bayesian_score, histogram, NOW() FROM v_stall_scores;
    COMMIT;
END;

-- 3.9 Recursive CTE: every descendant cuisine of a root (Chinese -> Hainanese -> Chicken Rice ...)
--
--   sp_cuisine_descendants(root) — recursive CTE returning the root cuisine and every descendant with
--   its depth. Used by the search page so filtering by "Chinese" includes all Chinese sub-cuisines.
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

-- 3.10 Proximity search on the spatial column (great-circle metres).
--      Compared in the report against MongoDB $geoNear on stall_profiles.location.
--
--   sp_stalls_near(lat, lon, radius_m, limit) — proximity search with ST_Distance_Sphere on the
--   centre's POINT (great-circle metres). Compared in the report with MongoDB $geoNear on
--   stall_profiles.location (2dsphere).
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
-- 4. VIEWS
-- ============================================================================
-- 7 views, created in dependency order (v_stall_scores before v_stall_directory before
-- v_stall_rank_in_centre). They are the read models the web app queries; the app never joins the raw
-- tables for a page that a view already answers.
--
-- Highlights:
--   v_cuisine_tree          WITH RECURSIVE common table expression inside a view
--   v_stall_scores          Bayesian average: (n*mean + m*C) / (n + m), the same formula as the MongoDB pipeline
--   v_stall_rank_in_centre  window functions RANK(), DENSE_RANK(), PERCENT_RANK(), AVG() OVER (PARTITION BY ...)
--   v_hygiene_vs_sentiment  the project's analysis question, with MEDIAN() OVER as the percentile function
--
-- mv_stall_scores (a table in part 2) is the materialised copy of v_stall_scores; refresh it with
-- CALL sp_refresh_stall_scores(). The benchmark compares the live view, the materialised table, the
-- live MongoDB aggregation and the pre-aggregated stall_profiles document.
-- ----------------------------------------------------------------------------

-- 4.1 Recursive cuisine tree with breadcrumb path
--
--   v_cuisine_tree — WITH RECURSIVE inside a view: every cuisine with depth, root and a breadcrumb such as
--   "Chinese > Hainanese > Hainanese Chicken Rice". The search page's cuisine dropdown reads it.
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

-- 4.2 Bayesian-adjusted stall scores: (n*mean + m*C) / (n + m), prior weight m = 5 votes at the global mean.
--     Twin of the MongoDB aggregation pipeline in mongo/pipelines.js.
--
--   v_stall_scores — Bayesian-adjusted rating per stall:
--     bayesian = (n * mean + m * C) / (n + m), C = global mean score, m = 5 prior votes.
--   A stall with one 5-star review scores ~4.0, a stall with 100 reviews averaging 4.5 scores ~4.45.
--   Also returns the 1..5 histogram as JSON_OBJECT. Same formula as pipelines.bayesian_scores() in MongoDB.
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

-- 4.3 Stall directory — the main read model (fn_is_centre_open inlined as NOT EXISTS)
--
--   v_stall_directory — the main read model: stall + centre + cuisine + hygiene + scores + favourites +
--   tags + cheapest dish, plus two derived flags: is_suspended (today inside the suspension window) and
--   centre_open_today (NOT EXISTS a closure covering today, the inlined form of the old fn_is_centre_open).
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

-- 4.4 Window functions: rank within centre, overall dense rank, percentile, centred mean
--
--   v_stall_rank_in_centre — window functions over v_stall_directory:
--     RANK() OVER (PARTITION BY centre_id ORDER BY bayesian_score DESC)  rank within the centre
--     DENSE_RANK() OVER (ORDER BY bayesian_score DESC)                  overall rank
--     PERCENT_RANK() OVER (...)                                          percentile
--     AVG(bayesian_score) OVER (PARTITION BY centre_id)                  centre mean, and each stall's distance from it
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

-- 4.5 Today's open/closed status per centre
--
--   v_centre_status_today — open/closed per centre for today, with the reason and the next scheduled
--   closure (correlated subquery), plus the active stall count.
CREATE VIEW v_centre_status_today AS
SELECT h.centre_id, h.name, h.is_sheltered, h.latitude, h.longitude, h.no_of_food_stalls,
       cc.starts_on, cc.ends_on, cc.reason,
       CASE WHEN cc.closure_id IS NULL THEN 'open' ELSE 'closed' END AS status,
       (SELECT COUNT(*) FROM stall s WHERE s.centre_id = h.centre_id AND s.is_active = 1) AS active_stalls,
       (SELECT MIN(c2.starts_on) FROM centre_closure c2 WHERE c2.centre_id = h.centre_id AND c2.starts_on > CURDATE()) AS next_closure_on
  FROM hawker_centre h
  LEFT JOIN centre_closure cc ON cc.centre_id = h.centre_id AND CURDATE() >= cc.starts_on AND CURDATE() < cc.ends_on;

-- 4.6 Collection slot availability
--
--   v_slot_availability — pre-order slots with seats_left, is_full and is_future derived columns.
CREATE VIEW v_slot_availability AS
SELECT cs.slot_id, cs.stall_id, s.name AS stall_name, cs.opens_at, cs.closes_at, cs.capacity, cs.booked,
       (cs.capacity - cs.booked) AS seats_left,
       (cs.booked >= cs.capacity) AS is_full,
       (cs.opens_at > NOW())     AS is_future
  FROM collection_slot cs
  JOIN stall s ON s.stall_id = cs.stall_id;

-- 4.7 The analysis question: does community sentiment track hygiene performance?
--     Median via the MEDIAN() window function (MariaDB has no percentile aggregate).
--
--   v_hygiene_vs_sentiment — the analysis question: does community sentiment track hygiene grade?
--   Per grade: stalls, ratings, mean, standard deviation, MEDIAN() OVER (PARTITION BY grade) as the
--   percentile function MariaDB offers, and mean demerit points. Expected result: A > B > C >= D.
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
