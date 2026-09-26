"""Public + member JSON endpoints under /api (docs/api.md). Admin endpoints live in app/admin.py.

Where this file sits:
    browser -> React app -> Flask /api (this file) -> MariaDB (stalls, menus, ratings, pre-orders)
                                                   -> MongoDB (review text, stall profiles, photos, weather)

Each endpoint reads the request, runs named SQL from sql/03_app_queries.sql (`sql.<name>`) and/or a
MongoDB query, and returns a plain dict that Flask turns into JSON. Two ideas help when reading it:
  * MariaDB is the source of truth for facts (a stall, its grade, its menu, a user's score). MongoDB
    holds the flexible documents (review text with nested replies, denormalised stall profiles).
    Many pages therefore read both and merge the results by stall_id.
  * User input only ever reaches SQL as a bind parameter (%s). The few pieces of SQL that cannot be
    parameters (ORDER BY, the length of an IN list) are chosen from fixed text, never from input.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

import bcrypt
import pymysql
from bson import ObjectId
from flask import Blueprint, request, session

from app import SGT, ApiError, current_user, login_required, queries as sql, reviews, role_required
from hawkerhub import pipelines, profiles as profiles_mod
from hawkerhub.db import mongo_db, sql_conn

bp = Blueprint("api", __name__, url_prefix="/api")
PAGE_SIZE = 10                    # reviews per page on a stall page
RADII = (500, 1000, 2000, 5000)   # the only search radii (metres) the near-me search accepts
NEA_SOURCE = "https://data.gov.sg/datasets/d_bda4baa634dd1cc7a6c7cad5f19e2d68/view"
# The fields of a "stall card" (the small tile in every stall list); matches StallCard in docs/api.md.
CARD = ("stall_id", "stall_name", "unit_number", "centre_id", "centre_name", "cuisine_name", "hygiene_grade",
        "raw_mean", "review_count", "cheapest_dish", "centre_open_today")
FLAGS = {"is_full", "is_future", "centre_open_today", "is_suspended", "is_active", "is_signature",
         "is_available", "is_sheltered"}  # MariaDB returns 0/1; the API returns booleans

# user-facing sort keys -> ORDER BY fragment from sql/03_app_queries.sql (whitelist; never interpolate input)
# A bind parameter (%s) can only stand for a VALUE, not for a column name or a direction, so
# "ORDER BY %s" would sort by a constant string, i.e. not at all. The ORDER BY text therefore has to
# be pasted into the query. To keep that safe, the user's ?sort= value is only used as a dictionary
# key: it picks one of these six fixed fragments, and an unknown key falls back to "rank".
SORTS = {k: getattr(sql, f"sort_{k}") for k in ("rank", "rating", "reviews", "grade", "price", "name")}
RANK_SORTS = {  # the centre page's rows are sorted in Python (a centre has only ~70 stalls)
    "rank": lambda r: (r["rank_in_centre"], r["stall_name"]),
    "rating": lambda r: (-(r.get("raw_mean") or 0), -(r["review_count"] or 0), r["stall_name"]),
    "reviews": lambda r: (-(r["review_count"] or 0), r["stall_name"]),
    "grade": lambda r: (r["hygiene_grade"] is None, r["hygiene_grade"] or "", r["stall_name"]),
    "name": lambda r: r["stall_name"],
}


# ---- helpers ------------------------------------------------------------------------------
def _fix(row: dict) -> dict:
    """Turn MariaDB's 0/1 flag columns (those named in FLAGS) into True/False, in place."""
    for k in FLAGS & row.keys():
        if row[k] is not None:
            row[k] = bool(row[k])
    return row


def fetch_all(query: str, params=()) -> list[dict]:
    """Run one SELECT on a fresh connection; every row as a dict (column name -> value)."""
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(query, params)
        return [_fix(r) for r in cur.fetchall()]


def fetch_one(query: str, params=()) -> dict | None:
    """The first row of a SELECT, or None when it finds nothing."""
    rows = fetch_all(query, params)
    return rows[0] if rows else None


def execute(query: str, params=()) -> int:
    """One write in its own transaction; returns the new AUTO_INCREMENT id (0 if none)."""
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(query, params)
        conn.commit()
        return cur.lastrowid


def call_rows(cur, proc: str, args: tuple) -> list:
    """CALL a result-set procedure and drain every result set so the cursor is reusable.

    A CALL returns the procedure's rows plus an extra, empty status result. Until that one is read,
    MariaDB refuses the next query on the same connection ("commands out of sync").
    """
    cur.callproc(proc, args)
    rows = cur.fetchall()
    while cur.nextset():
        pass
    return rows


def marks(n: int) -> str:
    """"%s,%s,..." for the {} of an IN-list query.

    `WHERE id IN (%s)` with one parameter would compare against a single value, so the query needs
    one placeholder per id. Only the NUMBER of placeholders comes from Python; the ids themselves
    are still passed as bind parameters.
    """
    return ",".join(["%s"] * n)


def body() -> dict:
    """The request's JSON object; {} if the body is missing, not JSON, or not an object."""
    b = request.get_json(silent=True)
    return b if isinstance(b, dict) else {}


def text(b: dict, key: str) -> str:
    """b[key] as trimmed text; "" when the key is missing or empty."""
    return str(b.get(key) or "").strip()


def boolean_query(q: str) -> str:
    """Turn free text into a safe FULLTEXT BOOLEAN MODE query: word chars only, prefix match.

    "chicken rice!" -> "+chicken* +rice*": `+` makes each word required, `*` also matches longer
    words ("chick" finds "chicken"). Dropping everything but letters and digits removes the
    operators (- " ( ) ~ < >) a user could type to change the meaning of the search.
    """
    return " ".join(f"+{w}*" for w in re.findall(r"\w+", q))


def display_names(user_ids: set[str]) -> dict[str, str]:
    """user_id -> display_name from app_user, in one query.

    MongoDB reviews store only the author's user_id; the name lives in MariaDB, so a renamed user
    shows the new name on every old review.
    """
    if not user_ids:
        return {}
    ids = list(user_ids)
    return {r["user_id"]: r["display_name"] for r in fetch_all(sql.user_names_in.format(marks(len(ids))), ids)}


def oid_or_404(hex_id: str) -> ObjectId:
    """The URL's review id as an ObjectId; 404 if it is not a valid 24-character hex id."""
    if not ObjectId.is_valid(hex_id):
        raise ApiError("Review not found.", 404)
    return ObjectId(hex_id)


def stall_or_404(stall_id: int) -> dict:
    """The stall's row from the v_stall_directory view, or a 404 error."""
    row = fetch_one(sql.stall_dir, (stall_id,))
    if not row:
        raise ApiError("Stall not found.", 404)
    return row


def photo(p: dict | None) -> dict | None:
    """A stored photo sub-document reduced to the five fields the API promises."""
    return {k: p.get(k) for k in ("url", "thumb", "caption", "source", "credit")} if p else None


def photos_for(rows) -> dict[int, dict]:
    """stall_id -> representative photo (stall_profiles.photos[0]) for a list of result rows."""
    ids = [r["stall_id"] for r in rows]
    if not ids:
        return {}
    # One MongoDB query for the whole list. "photos.0" exists = at least one photo;
    # $slice: 1 sends back only the first photo instead of the whole array.
    docs = mongo_db()["stall_profiles"].find({"_id": {"$in": ids}, "photos.0": {"$exists": True}}, {"photos": {"$slice": 1}})
    return {d["_id"]: photo(d["photos"][0]) for d in docs}


def cards(rows, *extra: str) -> list[dict]:
    """StallCard dicts (plus the named extra columns) with their photo; drops every other column."""
    photos = photos_for(rows)
    return [{**{k: r.get(k) for k in CARD + extra}, "photo": photos.get(r["stall_id"])} for r in rows]


def rows_by_id(ids: list[int]) -> dict[int, dict]:
    """stall_id -> card row from v_stall_directory, for a list of ids found by another search.

    Returned as a dict so the caller can put the rows back in its own order (distance, relevance).
    """
    return {r["stall_id"]: r for r in fetch_all(sql.stall_cards_in.format(marks(len(ids))), ids)} if ids else {}


def geocode(address: str) -> tuple[float, float] | None:
    """Singapore address / building / postal code -> (lat, lon).

    OneMap (free, no key) first; if it is unreachable or finds nothing, fall back to our own
    hawker_centre table (postal code or a word of the centre name), so "Maxwell" or "069184"
    always resolves even offline.
    """
    import requests

    # 1. OneMap, Singapore's official map service. Any network error, bad JSON or unexpected shape
    #    is treated the same as "not found", so the search never fails just because OneMap is down.
    try:
        r = requests.get("https://www.onemap.gov.sg/api/common/elastic/search",
                         params={"searchVal": address, "returnGeom": "Y", "getAddrDetails": "N", "pageNum": 1}, timeout=8)
        hit = (r.json().get("results") or [None])[0]
        if hit:
            return float(hit["LATITUDE"]), float(hit["LONGITUDE"])
    except (requests.RequestException, ValueError, KeyError):
        pass
    # 2. Fallback: our own hawker_centre table (exact postal code, or part of a centre name).
    row = fetch_one(sql.centre_locate, (address, f"%{address}%"))
    return (float(row["latitude"]), float(row["longitude"])) if row else None


def uid() -> str:
    """The logged-in user's id (a UUID string). Only call it behind @login_required."""
    return current_user()["user_id"]


# ---- session --------------------------------------------------------------------------------
def _session_user(u: dict) -> dict:
    """Log `u` in: store the public fields (never the password hash) in the session cookie."""
    session["user"] = {k: u[k] for k in ("user_id", "email", "display_name", "role")}
    return {"user": session["user"]}


@bp.get("/me")
def me():
    """Who is logged in: {"user": {...}} or {"user": null}. The React app calls this on load."""
    return {"user": current_user()}


@bp.post("/auth/login")
def login():
    """Check email + password against app_user and start a session.

    bcrypt.checkpw re-hashes the typed password with the salt stored inside the hash and compares.
    The same message is used for "no such email" and "wrong password", so the answer does not
    reveal which emails are registered. last_login_at is updated on success.
    """
    b = body()
    user = fetch_one(sql.user_by_email, (text(b, "email"),))
    if not user or not bcrypt.checkpw(str(b.get("password") or "").encode(), user["password_hash"].encode()):
        raise ApiError("Wrong email or password.")
    execute(sql.user_touch_login, (user["user_id"],))
    return _session_user(user)


@bp.post("/auth/register")
def register():
    """Create an app_user row (role 'member') and log the new user in.

    The table's constraints do most of the checking (email shape, postal code, unique email and
    display name). A duplicate (error 1062) is turned into a message naming the field that clashed.
    """
    b = body()
    email, name, pw = text(b, "email"), text(b, "display_name"), str(b.get("password") or "")
    if not (email and name and len(pw) >= 6):
        raise ApiError("Email, display name and a password of 6+ characters are required.")
    pw_hash = bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()  # "$2b$..." satisfies ck_user_hash_not_plain
    try:
        execute(sql.user_insert, (email, pw_hash, name, text(b, "home_postal_code") or None))
    except pymysql.IntegrityError as exc:
        if exc.args[0] == 1062:
            raise ApiError("That email is already registered." if "uq_user_email" in str(exc.args[1])
                           else "That display name is taken.") from None
        raise
    return _session_user(fetch_one(sql.user_by_email, (email,)))


@bp.post("/auth/logout")
def logout():
    """Forget the logged-in user (the session cookie no longer names anyone)."""
    session.pop("user", None)
    return {"ok": True}


# ---- discovery ------------------------------------------------------------------------------
@bp.get("/meta")
def meta():
    """Lookup data for the filters: the cuisine tree (v_cuisine_tree), all tags, site totals."""
    return {"cuisines": fetch_all(sql.cuisine_tree), "tags": fetch_all(sql.all_tags), "totals": fetch_one(sql.totals)}


@bp.get("/centres")
def centres():
    """Every hawker centre with today's open/closed status (v_centre_status_today)."""
    return {"centres": fetch_all(sql.centres_today)}


@bp.get("/stalls")
def stalls():
    """The home page's stall search: keyword, cuisine, grade and "open today" filters, plus a sort.

    The query is assembled from fixed fragments of sql/03_app_queries.sql:
        stall_search  WHERE <fragments joined with AND>  ORDER BY <sort>  LIMIT 50
    Only the choice of fragments depends on the request; every user value is a %s parameter.
    Returns {"results": [StallCard...], "sort": <the sort actually used>}.
    """
    a = request.args
    bq = boolean_query(a.get("q", ""))
    cuisine = a.get("cuisine", type=int)
    grade = a.get("grade", "").strip().upper()
    sort = a.get("sort", "rank")
    sort = sort if sort in SORTS else "rank"  # whitelist check: see SORTS at the top of the file
    # `where` and `params` grow together, so each %s in a fragment lines up with its value.
    where, params = [sql.stall_search_active], []
    with sql_conn() as conn, conn.cursor() as cur:
        if bq:
            where.append(sql.stall_search_name)
            params += [bq, bq]
        if cuisine:
            # The chosen cuisine and all its sub-cuisines (recursive CTE), so "Chinese" includes "Hainanese".
            ids = [r["cuisine_id"] for r in call_rows(cur, "sp_cuisine_descendants", (cuisine,))] or [cuisine]
            where.append(sql.stall_search_cuisine.format(marks(len(ids))))
            params += ids
        if grade in ("A", "B", "C", "D"):
            where.append(sql.stall_search_grade)
            params.append(grade)
        if a.get("open") == "1":
            where.append(sql.stall_search_open)
        order = SORTS[sort]
        if bq:  # stalls whose NAME matches come before stalls that merely sell the dish
            # Name-first ranking: the keyword filter matches a stall by its name OR by a dish it
            # sells. Searching "laksa" should list a stall called "... Laksa" before a noodle stall that
            # happens to have laksa on its menu, so a leading ORDER BY term (name matches: 1, others: 0,
            # descending) is placed in front of the chosen sort. Its %s comes after the WHERE
            # parameters because ORDER BY comes after WHERE in the SQL text.
            order = sql.stall_search_name_first + ", " + order
            params.append(bq)
        cur.execute(f"{sql.stall_search}\nWHERE {' AND '.join(where)}\nORDER BY {order}\n{sql.stall_search_limit}", params)
        rows = [_fix(r) for r in cur.fetchall()]
    return {"results": cards(rows), "sort": sort}


@bp.get("/nearby")
def nearby():
    """Stalls within `radius` metres of the browser's position or of a typed address.

    The origin is either lat/lon from the browser's geolocation, or an address geocoded by
    geocode(). CALL sp_stalls_near finds the stalls (ST_Distance_Sphere on hawker_centre.geom);
    their cards are then fetched from v_stall_directory and kept in distance order.
    The coordinates are never sent back: the response only labels the origin.
    """
    a = request.args
    radius = a.get("radius", 1000, type=int)
    if radius not in RADII:
        raise ApiError("radius must be 500, 1000, 2000 or 5000 metres.")
    lat, lon = a.get("lat", type=float), a.get("lon", type=float)
    address = a.get("address", "").strip()
    if lat is not None and lon is not None:
        label = "your location"
    elif address:
        located = geocode(address)
        if not located:
            raise ApiError(f"Could not find '{address}'. Try a postal code, MRT station or building name.")
        (lat, lon), label = located, address
    else:
        raise ApiError("Give an address, or lat and lon.")
    with sql_conn() as conn, conn.cursor() as cur:
        near = call_rows(cur, "sp_stalls_near", (lat, lon, radius, 50))
    by_id = rows_by_id([r["stall_id"] for r in near])
    # Walk `near` (already sorted by distance) and attach each stall's card row plus its distance.
    rows = [{**by_id[r["stall_id"]], "metres": r["metres"]} for r in near if r["stall_id"] in by_id]
    return {"origin": {"label": label}, "radius": radius, "results": cards([_fix(r) for r in rows], "metres")}


@bp.get("/search")
def search():
    """One search box, three kinds of result: stalls, dishes and reviews.

    Stalls and dishes use MariaDB FULLTEXT indexes (MATCH ... AGAINST in BOOLEAN MODE); reviews use
    the MongoDB $text index on review title, body and dish tags. The review hits carry only a
    stall_id, so the stall names are looked up in MariaDB afterwards.
    """
    q = request.args.get("q", "").strip()
    bq = boolean_query(q)
    stalls_, dishes, hits = [], [], []
    if bq:
        with sql_conn() as conn, conn.cursor() as cur:
            cur.execute(sql.ft_stalls, (bq, bq))
            ft = cur.fetchall()
            cur.execute(sql.ft_dishes, (bq, bq))
            dishes = [{k: d[k] for k in ("dish_id", "name", "romanised_name", "stalls")} for d in cur.fetchall()]
        by_id = rows_by_id([r["stall_id"] for r in ft])
        stalls_ = cards([by_id[r["stall_id"]] for r in ft if r["stall_id"] in by_id])
    if q:
        hits = list(mongo_db()["reviews"].aggregate(pipelines.text_search(q, 20)))
    ids = list({h["stall_id"] for h in hits})
    names = {r["stall_id"]: r["name"] for r in fetch_all(sql.stall_names_in.format(marks(len(ids))), ids)} if ids else {}
    found = [{"review_id": h["_id"], "stall_id": h["stall_id"], "stall_name": names.get(h["stall_id"]),
              "score": h["score"], "title": h.get("title"), "body": h["body"], "created_at": reviews.utc(h.get("created_at"))}
             for h in hits]
    return {"stalls": stalls_, "dishes": dishes, "reviews": found}


# ---- centre ---------------------------------------------------------------------------------
@bp.get("/centres/<int:centre_id>")
def centre(centre_id: int):
    """One hawker centre: its details, today's status, photos, closures and ranked stalls.

    Facts come from MariaDB (hawker_centre, v_centre_status_today, centre_closure, and the stalls
    ranked with RANK() by Bayesian score). The Google Maps photos, map link and year built come
    from the MongoDB centre_geo document; the NEA photo is the fallback when there are no photos.
    """
    row = fetch_one(sql.centre, (centre_id,))
    if not row:
        raise ApiError("Hawker centre not found.", 404)
    ranked = fetch_all(sql.centre_ranked, (centre_id,))
    sort = request.args.get("sort", "rank")
    sort = sort if sort in RANK_SORTS else "rank"
    ranked.sort(key=RANK_SORTS[sort])
    geo = mongo_db()["centre_geo"].find_one(
        {"centre_id": centre_id}, {"photos": 1, "maps_url": 1, "properties.EST_ORIGINAL_COMPLETION_DATE": 1}) or {}
    if geo.get("photos"):
        photos = [photo(p) for p in geo["photos"]]
    elif row["photo_url"]:
        photos = [{"url": row["photo_url"], "thumb": row["photo_url"], "caption": row["name"],
                   "source": NEA_SOURCE, "credit": "NEA, data.gov.sg"}]
    else:
        photos = []
    built = re.search(r"\d{4}", str((geo.get("properties") or {}).get("EST_ORIGINAL_COMPLETION_DATE") or ""))  # "1974" or "1978-09-15"
    info = {k: row[k] for k in ("centre_id", "name", "address_myenv", "postal_code", "description", "is_sheltered",
                                "no_of_food_stalls", "no_of_market_stalls")}
    return {"centre": {**info, "built": built.group(0) if built else None, "maps_url": geo.get("maps_url")},
            "status": fetch_one(sql.centre_status, (centre_id,)),
            "photos": photos,
            "closures": fetch_all(sql.centre_closures, (centre_id,)),
            "stalls": cards(ranked, "rank_in_centre"), "sort": sort}


# ---- stall ----------------------------------------------------------------------------------
@bp.get("/stalls/<int:stall_id>")
def stall(stall_id: int):
    """Everything on a stall page, merged from both databases.

    MariaDB: the directory row, tags, menu, hygiene grade history, and whether the user has
    favourited it. MongoDB: photos, most-mentioned dishes and opening hours from stall_profiles,
    and the user's own review from reviews. The reviews list itself is paged by stall_reviews().
    """
    row = stall_or_404(stall_id)
    profile = mongo_db()["stall_profiles"].find_one({"_id": stall_id}, {"photos": 1, "top_dishes": 1, "opening_hours": 1}) or {}
    photos = [photo(p) for p in profile.get("photos") or []]
    user = current_user()
    is_fav, mine = False, None
    if user:
        is_fav = fetch_one(sql.is_favourite, (user["user_id"], stall_id)) is not None
        doc = mongo_db()["reviews"].find_one({"user_id": user["user_id"], "stall_id": stall_id, "source": "user"})
        mine = reviews.to_json(doc, display_names(reviews.user_ids_in([doc])), user) if doc else None
    now = datetime.now(SGT)
    hours = profile.get("opening_hours")
    open_now = profiles_mod.is_open_now(hours, now)
    if open_now and not row["centre_open_today"]:  # the stall keeps hours, but its centre is closed today
        open_now = False
    tags = [t["label"] for t in fetch_all(sql.stall_tags, (stall_id,))]
    extra = {k: row[k] for k in ("grade_awarded_on", "demerit_points", "is_suspended", "is_active", "favourite_count")}
    return {
        "stall": {**{k: row[k] for k in CARD}, "photo": photos[0] if photos else None, **extra, "tags": tags},
        "photos": photos,
        "menu": [{k: d[k] for k in ("dish_id", "name", "romanised_name", "price", "is_signature", "is_available")}
                 for d in fetch_all(sql.stall_menu, (stall_id,))],
        "top_dishes": [{"name": d["name"], "mentions": d["mentions"]} for d in profile.get("top_dishes") or [] if d.get("mentions")],
        "hours": hours or None, "today": profiles_mod.DAYS[now.weekday()], "open_now": open_now,
        "grades": fetch_all(sql.stall_grades, (stall_id,)),
        "is_favourite": is_fav, "my_review": mine,
    }


@bp.get("/stalls/<int:stall_id>/reviews")
def stall_reviews(stall_id: int):
    """One page of a stall's reviews from MongoDB, newest first (index ix_stall_recent)."""
    stall_or_404(stall_id)
    page = max(request.args.get("page", 1, type=int), 1)
    col = mongo_db()["reviews"]
    total = col.count_documents({"stall_id": stall_id})
    docs = list(col.find({"stall_id": stall_id}).sort("created_at", -1).skip((page - 1) * PAGE_SIZE).limit(PAGE_SIZE))
    names, user = display_names(reviews.user_ids_in(docs)), current_user()
    return {"reviews": [reviews.to_json(d, names, user) for d in docs], "page": page,
            # (total + PAGE_SIZE - 1) // PAGE_SIZE rounds up: 11 reviews make 2 pages; never fewer than 1.
            "pages": max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1), "total": total}


@bp.post("/stalls/<int:stall_id>/review")
@login_required
def review_post(stall_id: int):
    """Create or edit the user's review of a stall (one per user per stall).

    The write touches both stores in a fixed order (SQL rating row first, then the MongoDB
    document); see reviews.upsert_review. The 1..5 range is not checked here: the rating table's
    CHECK constraint (ck_rating_score) rejects a bad score before anything reaches MongoDB.
    """
    row = stall_or_404(stall_id)
    b = body()
    score, dish_tags = b.get("score"), b.get("dish_tags") or []
    # bool is a subclass of int in Python (True == 1), so a score of `true` is refused explicitly.
    if not text(b, "body") or not isinstance(score, int) or isinstance(score, bool):
        raise ApiError("A score and a review body are required.")
    if not isinstance(dish_tags, list) or not all(isinstance(t, str) for t in dish_tags):
        raise ApiError("dish_tags must be a list of dish names.")
    oid, _ = reviews.upsert_review(uid(), row, score, text(b, "title") or None, text(b, "body"), dish_tags)
    doc = mongo_db()["reviews"].find_one({"_id": oid})
    return {"review": reviews.to_json(doc, display_names(reviews.user_ids_in([doc])), current_user())}


@bp.post("/reviews/<hex_id>/replies")
@login_required
def reply_post(hex_id: str):
    """Reply to a review, or to another reply (parent_reply_id), stored nested in the MongoDB review."""
    oid = oid_or_404(hex_id)
    b = body()
    parent = b.get("parent_reply_id") or None
    if not text(b, "body"):
        raise ApiError("A reply needs some text.")
    if parent is not None and not ObjectId.is_valid(str(parent)):
        raise ApiError("Reply not found.", 404)
    if not reviews.add_reply(oid, str(parent) if parent else None, uid(), text(b, "body")):
        raise ApiError("Review or reply not found.", 404)
    return {"ok": True}


@bp.delete("/reviews/<hex_id>")
@login_required
def review_delete(hex_id: str):
    """Delete a review: its author, a moderator or an admin may. Removes the MongoDB document first,
    then the SQL rating row (see reviews.delete_review)."""
    oid = oid_or_404(hex_id)
    doc = mongo_db()["reviews"].find_one({"_id": oid}, {"user_id": 1})
    if not doc:
        raise ApiError("Review not found.", 404)
    user = current_user()
    if doc["user_id"] != user["user_id"] and user["role"] not in ("moderator", "admin"):
        raise ApiError("You can only delete your own reviews.", 403)
    reviews.delete_review(oid)
    return {"ok": True}


@bp.route("/stalls/<int:stall_id>/favourite", methods=["PUT", "DELETE"])
@login_required
def favourite(stall_id: int):
    """PUT adds the stall to the user's favourites, DELETE removes it (favourite table).

    Both are safe to repeat: adding twice or removing a missing favourite changes nothing.
    """
    stall_or_404(stall_id)
    add = request.method == "PUT"
    execute(sql.favourite_add if add else sql.favourite_del, (uid(), stall_id))
    return {"is_favourite": add}


@bp.post("/stalls/<int:stall_id>/tags")
@login_required
def tag(stall_id: int):
    """Attach one of the fixed tags (tag table) to a stall; returns the stall's tag labels.

    stall_tag's key makes a repeat a duplicate (1062); an unknown tag_id fails the foreign key
    (1452) and is reported by the app-wide handler in app/__init__.py.
    """
    stall_or_404(stall_id)
    try:
        execute(sql.tag_add, (stall_id, body().get("tag_id"), uid()))
    except pymysql.IntegrityError as exc:
        if exc.args[0] == 1062:
            raise ApiError("This stall is already tagged with that.") from None
        raise
    return {"tags": [t["label"] for t in fetch_all(sql.stall_tags, (stall_id,))]}


# ---- pre-orders -----------------------------------------------------------------------------
@bp.get("/stalls/<int:stall_id>/slots")
def slots(stall_id: int):
    """A stall's upcoming collection slots with seats left (v_slot_availability)."""
    row = stall_or_404(stall_id)
    return {"stall": {k: row[k] for k in ("stall_id", "stall_name", "centre_name")},
            "slots": fetch_all(sql.stall_slots, (stall_id,))}


def slot_or_404(slot_id: int) -> dict:
    """The slot's row from v_slot_availability (with its stall and centre), or a 404 error."""
    s = fetch_one(sql.slot, (slot_id,))
    if not s:
        raise ApiError("Collection slot not found.", 404)
    return s


@bp.get("/slots/<int:slot_id>")
def slot(slot_id: int):
    """One slot plus the dishes that can be ordered for it (available items on the stall's menu)."""
    s = slot_or_404(slot_id)
    return {"slot": s, "menu": fetch_all(sql.stall_menu_available, (s["stall_id"],))}


@bp.post("/slots/<int:slot_id>/preorders")
@login_required
def book(slot_id: int):
    """Book a pre-order in a collection slot. Returns {"preorder_id": ...}.

    All the real work is one stored procedure, sp_book_preorder, so it runs as one transaction:
      1. SELECT ... FOR UPDATE locks the slot row. If two people book the last seat at the same
         moment, the second waits here until the first commits, then sees the slot is full.
      2. It refuses a full slot or a dish that is not on the menu (SIGNAL -> 400 with that text).
      3. It inserts the preorder and its items, priced from stall_dish, and adds 1 to `booked`.
    Python only checks the JSON shape and passes the items to the procedure as one JSON string.
    """
    slot_or_404(slot_id)
    items = body().get("items")
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ApiError("items must be a list of {dish_id, quantity}.")
    # Keep only the two expected keys, so nothing else from the request reaches the database.
    items = [{"dish_id": i.get("dish_id"), "quantity": i.get("quantity")} for i in items]
    with sql_conn() as conn, conn.cursor() as cur:  # sp_book_preorder locks the slot row, validates, books
        # The trailing 0 is a placeholder for the OUT parameter (the new preorder_id);
        # PyMySQL stores it in a session variable, which out_preorder_id then SELECTs.
        cur.callproc("sp_book_preorder", (uid(), slot_id, json.dumps(items), 0))
        cur.execute(sql.out_preorder_id)
        pid = cur.fetchone()["preorder_id"]
        conn.commit()
    return {"preorder_id": pid}


@bp.get("/me/preorders")
@login_required
def my_preorders():
    """The user's pre-orders, newest first, each with its items.

    Two queries instead of one per order: all orders (preorder), then all their items
    (preorder_item), grouped by preorder_id in Python.
    """
    items: dict[int, list] = {}
    for it in fetch_all(sql.my_preorder_items, (uid(),)):
        items.setdefault(it.pop("preorder_id"), []).append(it)
    return {"preorders": [{**o, "items": items.get(o["preorder_id"], [])} for o in fetch_all(sql.my_preorders, (uid(),))]}


@bp.post("/me/preorders/<int:preorder_id>/cancel")
@login_required
def cancel_preorder(preorder_id: int):
    """Cancel one of the user's pre-orders and give its seat back to the slot.

    sp_cancel_preorder locks the preorder row, checks it belongs to this user and is still
    pending/confirmed, then updates preorder and collection_slot in one transaction.
    """
    with sql_conn() as conn, conn.cursor() as cur:
        cur.callproc("sp_cancel_preorder", (preorder_id, uid()))
        conn.commit()
    return {"ok": True}


# ---- insights -------------------------------------------------------------------------------
@bp.get("/insights/hygiene")
def insights_hygiene():
    """Average review score per NEA hygiene grade (v_hygiene_vs_sentiment)."""
    return {"rows": fetch_all(sql.hygiene_vs_sentiment)}


@bp.get("/insights/top")
def insights_top():
    """Top 20 stalls by Bayesian score, read from the materialised table mv_stall_scores.

    A materialised table is a stored copy of a view's result: fast to read, but only as fresh as
    its last refresh, so the response says when that was (refreshed_at).
    """
    rows = cards(fetch_all(sql.mv_top20))
    return {"refreshed_at": fetch_one(sql.mv_refreshed)["refreshed_at"],
            "rows": [{**r, "rank": i} for i, r in enumerate(rows, 1)]}


@bp.get("/insights/centres")
def insights_centres():
    """The best stall of each centre (RANK() window function in v_stall_rank_in_centre)."""
    return {"rows": fetch_all(sql.window_leaderboard)}


@bp.get("/insights/weather")
def insights_weather():
    """Hourly rainfall across Singapore for one sample day (MongoDB time-series weather_readings)."""
    day = datetime(2026, 9, 21, tzinfo=SGT)  # the day covered by the loaded weather data
    rain = mongo_db()["weather_readings"].aggregate(pipelines.rainfall_by_hour(day, day + timedelta(days=1)))
    return {"day": day.date(),  # pymongo returns naive UTC; hours are shown in Singapore time
            "rows": [{"hour": (r["hour"] + timedelta(hours=8)).strftime("%H:%M"), "rain_mm": r["rain_mm"],
                      "stations": r["stations"]} for r in rain]}


@bp.post("/insights/refresh")
@role_required("admin")
def insights_refresh():
    """Admin only: rebuild mv_stall_scores from v_stall_scores (sp_refresh_stall_scores).

    The procedure deletes and re-inserts inside one transaction, so readers never see it empty.
    """
    with sql_conn() as conn, conn.cursor() as cur:
        cur.callproc("sp_refresh_stall_scores")
        conn.commit()
    return {"refreshed_at": fetch_one(sql.mv_refreshed)["refreshed_at"]}
