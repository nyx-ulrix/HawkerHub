"""Every SQL string the web app runs. All statements are parameterised with %s;
the only dynamic assembly is joining constant WHERE fragments in STALL_SEARCH_*."""

# ---- home / search --------------------------------------------------------
CENTRES_TODAY = "SELECT * FROM v_centre_status_today ORDER BY name"
CUISINE_TREE = "SELECT * FROM v_cuisine_tree ORDER BY root_id, breadcrumb"

STALL_SEARCH = "SELECT d.* FROM v_stall_directory d JOIN stall s ON s.stall_id = d.stall_id"
STALL_SEARCH_ACTIVE = "d.is_active = 1"
STALL_SEARCH_NAME = (
    "(MATCH(s.name) AGAINST (%s IN BOOLEAN MODE) OR d.stall_id IN ("
    "SELECT sd.stall_id FROM stall_dish sd JOIN dish di ON di.dish_id = sd.dish_id "
    "WHERE MATCH(di.name, di.romanised_name) AGAINST (%s IN BOOLEAN MODE)))"
)
STALL_SEARCH_NAME_FIRST = "(MATCH(s.name) AGAINST (%s IN BOOLEAN MODE) > 0) DESC"
STALL_SEARCH_GRADE = "d.hygiene_grade = %s"
STALL_SEARCH_OPEN = "d.centre_open_today = 1"
STALL_SEARCH_ORDER = " ORDER BY d.bayesian_score DESC, d.stall_name LIMIT 50"

FT_STALLS = (
    "SELECT stall_id, name, MATCH(name) AGAINST (%s IN BOOLEAN MODE) AS relevance "
    "FROM stall WHERE MATCH(name) AGAINST (%s IN BOOLEAN MODE) ORDER BY relevance DESC LIMIT 20"
)
FT_DISHES = (
    "SELECT d.dish_id, d.name, d.romanised_name, "
    "MATCH(d.name, d.romanised_name) AGAINST (%s IN BOOLEAN MODE) AS relevance, "
    "(SELECT COUNT(*) FROM stall_dish sd WHERE sd.dish_id = d.dish_id) AS stalls "
    "FROM dish d WHERE MATCH(d.name, d.romanised_name) AGAINST (%s IN BOOLEAN MODE) ORDER BY relevance DESC LIMIT 20"
)

# ---- centre ---------------------------------------------------------------
CENTRE = "SELECT * FROM hawker_centre WHERE centre_id = %s"
CENTRE_LOCATE = ("SELECT latitude, longitude FROM hawker_centre WHERE postal_code = %s OR name LIKE %s "
                 "ORDER BY no_of_food_stalls DESC LIMIT 1")
CENTRE_STATUS = "SELECT * FROM v_centre_status_today WHERE centre_id = %s"
CENTRE_CLOSURES = "SELECT * FROM centre_closure WHERE centre_id = %s ORDER BY starts_on"
CENTRE_RANKED = "SELECT * FROM v_stall_rank_in_centre WHERE centre_id = %s ORDER BY rank_in_centre, stall_name"

# ---- stall ----------------------------------------------------------------
STALL_NAMES_IN = "SELECT stall_id, name FROM stall WHERE stall_id IN ({})"
STALL_DIR = "SELECT * FROM v_stall_directory WHERE stall_id = %s"
STALL_MENU = (
    "SELECT d.dish_id, d.name, d.romanised_name, d.description, sd.price, sd.is_signature, sd.is_available "
    "FROM stall_dish sd JOIN dish d ON d.dish_id = sd.dish_id WHERE sd.stall_id = %s ORDER BY sd.is_signature DESC, d.name"
)
STALL_GRADES = "SELECT * FROM stall_grade_history WHERE stall_id = %s ORDER BY awarded_on DESC"
STALL_TAGS = "SELECT t.tag_id, t.label, t.category FROM stall_tag st JOIN tag t ON t.tag_id = st.tag_id WHERE st.stall_id = %s ORDER BY t.label"
ALL_TAGS = "SELECT tag_id, label, category FROM tag ORDER BY category, label"
IS_FAVOURITE = "SELECT 1 FROM favourite WHERE user_id = %s AND stall_id = %s"
FAVOURITE_ADD = "INSERT IGNORE INTO favourite (user_id, stall_id) VALUES (%s, %s)"
FAVOURITE_DEL = "DELETE FROM favourite WHERE user_id = %s AND stall_id = %s"
TAG_ADD = "INSERT INTO stall_tag (stall_id, tag_id, tagged_by) VALUES (%s, %s, %s)"
USER_NAMES = "SELECT user_id, display_name FROM app_user WHERE user_id IN ({})"  # placeholders filled per call
RATING_BY_DOC = "SELECT rating_id, user_id, stall_id, score FROM rating WHERE review_doc_id = %s"
RATING_DELETE_BY_DOC = "DELETE FROM rating WHERE review_doc_id = %s"

# ---- pre-orders -----------------------------------------------------------
STALL_SLOTS = "SELECT * FROM v_slot_availability WHERE stall_id = %s AND is_future = 1 ORDER BY opens_at"
SLOT = "SELECT * FROM v_slot_availability WHERE slot_id = %s"
STALL_MENU_AVAILABLE = (
    "SELECT d.dish_id, d.name, sd.price FROM stall_dish sd JOIN dish d ON d.dish_id = sd.dish_id "
    "WHERE sd.stall_id = %s AND sd.is_available = 1 ORDER BY d.name"
)
MY_PREORDERS = (
    "SELECT p.preorder_id, p.status, p.total_amount, p.placed_at, p.collected_at, "
    "s.stall_id, s.name AS stall_name, cs.opens_at, cs.closes_at "
    "FROM preorder p JOIN stall s ON s.stall_id = p.stall_id JOIN collection_slot cs ON cs.slot_id = p.slot_id "
    "WHERE p.user_id = %s ORDER BY p.placed_at DESC LIMIT 100"
)
MY_PREORDER_ITEMS = (
    "SELECT pi.preorder_id, d.name, pi.quantity, pi.unit_price FROM preorder_item pi "
    "JOIN preorder p ON p.preorder_id = pi.preorder_id JOIN dish d ON d.dish_id = pi.dish_id "
    "WHERE p.user_id = %s ORDER BY pi.preorder_id, d.name"
)

# ---- analytics ------------------------------------------------------------
HYGIENE_VS_SENTIMENT = "SELECT * FROM v_hygiene_vs_sentiment"
MV_TOP20 = "SELECT * FROM mv_stall_scores ORDER BY bayesian_score DESC LIMIT 20"
MV_REFRESHED = "SELECT MAX(refreshed_at) AS refreshed_at, COUNT(*) AS rows_ FROM mv_stall_scores"
WINDOW_LEADERBOARD = (
    "SELECT * FROM v_stall_rank_in_centre WHERE rank_in_centre = 1 AND review_count > 0 "
    "ORDER BY bayesian_score DESC, stall_name LIMIT 20"
)

# ---- auth -----------------------------------------------------------------
USER_BY_EMAIL = "SELECT user_id, email, password_hash, display_name, role FROM app_user WHERE email = %s"
USER_INSERT = "INSERT INTO app_user (email, password_hash, display_name, home_postal_code) VALUES (%s, %s, %s, %s)"
USER_TOUCH_LOGIN = "UPDATE app_user SET last_login_at = NOW() WHERE user_id = %s"

# ---- admin ----------------------------------------------------------------
ADMIN_STALLS = (
    "SELECT s.stall_id, s.name, s.unit_number, s.is_active, s.hygiene_grade, s.trade_type, s.monthly_rental, "
    "h.name AS centre_name FROM stall s JOIN hawker_centre h ON h.centre_id = s.centre_id "
    "WHERE s.name LIKE %s ORDER BY s.stall_id DESC LIMIT 100"
)
ADMIN_STALL = "SELECT * FROM stall WHERE stall_id = %s"
CENTRES_ALL = "SELECT centre_id, name FROM hawker_centre ORDER BY name"
STALL_INSERT = (
    "INSERT INTO stall (centre_id, cuisine_id, unit_number, name, trade_type, monthly_rental, is_active) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s)"
)
STALL_UPDATE = (
    "UPDATE stall SET centre_id = %s, cuisine_id = %s, unit_number = %s, name = %s, trade_type = %s, "
    "monthly_rental = %s, is_active = %s WHERE stall_id = %s"
)
STALL_DEACTIVATE = "UPDATE stall SET is_active = 0 WHERE stall_id = %s"
DISHES_ALL = "SELECT * FROM dish ORDER BY name"
DISH_INSERT = "INSERT INTO dish (name, romanised_name, description) VALUES (%s, %s, %s)"
DISH_UPDATE = "UPDATE dish SET name = %s, romanised_name = %s, description = %s WHERE dish_id = %s"
STALL_DISH_UPSERT = (
    "INSERT INTO stall_dish (stall_id, dish_id, price, is_signature, is_available) VALUES (%s, %s, %s, %s, %s) "
    "ON DUPLICATE KEY UPDATE price = VALUES(price), is_signature = VALUES(is_signature), is_available = VALUES(is_available)"
)
STALL_DISH_DELETE = "DELETE FROM stall_dish WHERE stall_id = %s AND dish_id = %s"
STALL_ALL_SLOTS = "SELECT * FROM v_slot_availability WHERE stall_id = %s ORDER BY opens_at DESC LIMIT 50"
