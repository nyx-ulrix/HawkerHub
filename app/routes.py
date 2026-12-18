"""Public + member JSON endpoints under /api (docs/api.md); admin ones are in app/admin.py.

MariaDB holds the facts, MongoDB the flexible documents; many pages merge both by stall_id.

Conventions used by every view below:
- No ORM. Each SQL statement is a named query in sql/03_app_queries.sql (loaded by app/queries.py), and every
  user value is passed as a %s bind parameter, so user input is never spliced into SQL text.
- Each helper opens its own short connection and transaction. A write commits before the view returns; if
  anything raises first, closing the connection rolls the transaction back.
- Validation is split by who can check it best: the view checks the shape of the request (types, required
  fields, allowed choices), and the database checks the data rules (CHECK, UNIQUE, FOREIGN KEY, SIGNAL in
  procedures). Database refusals become friendly 400s in app/__init__.py.
- The stall id is the join key between the stores: a SQL stall row, its MongoDB profile (_id = stall_id) and
  its reviews (stall_id field). Pages read the facts from SQL and add photos, hours and reviews from MongoDB.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta

import bcrypt
import pymysql
import requests
from bson import ObjectId
from flask import Blueprint, request, session

from app import SGT, ApiError, current_user, login_required, queries as sql, reviews, role_required
from hawkerhub import pipelines, profiles as profiles_mod
from hawkerhub.db import mongo_db, sql_conn

bp = Blueprint("api", __name__, url_prefix="/api")
PAGE_SIZE = 10                    # reviews per page on a stall page
RADII = (500, 1000, 2000, 5000)   # the only radii (metres) near-me accepts
NEA_SOURCE = "https://data.gov.sg/datasets/d_bda4baa634dd1cc7a6c7cad5f19e2d68/view"
# fields of a StallCard (docs/api.md)
CARD = ("stall_id", "stall_name", "unit_number", "centre_id", "centre_name", "cuisine_name", "hygiene_grade",
        "raw_mean", "review_count", "cheapest_dish", "centre_open_today")
FLAGS = {"is_full", "is_future", "centre_open_today", "is_suspended", "is_active", "is_signature",
         "is_available", "is_sheltered"}  # MariaDB returns 0/1; the API returns booleans

# whitelist: user input only picks a fixed ORDER BY fragment (a %s cannot stand for a column)
SORTS = {k: getattr(sql, f"sort_{k}") for k in ("rank", "rating", "reviews", "grade", "price", "name")}
RANK_SORTS = {  # the centre page sorts in Python (~70 stalls per centre)
    "rank": lambda r: (r["rank_in_centre"], r["stall_name"]),
    "rating": lambda r: (-(r.get("raw_mean") or 0), -(r["review_count"] or 0), r["stall_name"]),
    "reviews": lambda r: (-(r["review_count"] or 0), r["stall_name"]),
    "grade": lambda r: (r["hygiene_grade"] is None, r["hygiene_grade"] or "", r["stall_name"]),
    "name": lambda r: r["stall_name"],
}


# ---- helpers ------------------------------------------------------------------------------
# Small wrappers so each view reads as "what" rather than "how": open a connection, run, convert, close.
def _fix(row: dict) -> dict:
    """FLAGS columns 0/1 -> False/True, in place."""
    for k in FLAGS & row.keys():
        if row[k] is not None:
            row[k] = bool(row[k])
    return row


def fetch_all(query: str, params=()) -> list[dict]:
    """Run a SELECT and return every row as a dict."""
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(query, params)
        return [_fix(r) for r in cur.fetchall()]


def fetch_one(query: str, params=()) -> dict | None:
    """Run a SELECT and return the first row, or None."""
    rows = fetch_all(query, params)
    return rows[0] if rows else None


def execute(query: str, params=()) -> int:
    """One write in its own transaction; returns the new AUTO_INCREMENT id (0 if none).

    Only for single-statement writes. Multi-step writes that must be atomic go through a stored procedure
    (sp_book_preorder, sp_record_grade, ...), which holds its own transaction and row locks.
    """
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(query, params)
        conn.commit()
        return cur.lastrowid


def call_rows(cur, proc: str, args: tuple) -> list:
    """CALL a procedure and drain the extra result sets, so the connection can run the next query.

    A CALL returns the procedure's SELECT result plus a final status result; until all are read, the
    connection cannot run its next statement ("commands out of sync").
    """
    cur.callproc(proc, args)
    rows = cur.fetchall()
    while cur.nextset():
        pass
    return rows


def marks(n: int) -> str:
    """n "%s" placeholders for an IN list; the ids stay bind parameters."""
    return ",".join(["%s"] * n)


def body() -> dict:
    """The request's JSON object, or {}."""
    b = request.get_json(silent=True)
    return b if isinstance(b, dict) else {}


def text(b: dict, key: str) -> str:
    """b[key] as trimmed text, "" when missing."""
    return str(b.get(key) or "").strip()


def boolean_query(q: str) -> str:
    """"chicken rice!" -> "+chicken* +rice*"; word chars only, so no FULLTEXT operators get through.

    BOOLEAN MODE: + makes every word required (AND, not OR) and * matches by prefix, so "chick" finds
    "chicken". Keeping only word characters stops a user from slipping in -, ", ( or @ operators.
    The result is still passed as a bind parameter.
    """
    return " ".join(f"+{w}*" for w in re.findall(r"\w+", q))


def display_names(user_ids: set[str]) -> dict[str, str]:
    """user_id -> display_name from app_user, in one query."""
    if not user_ids:
        return {}
    ids = list(user_ids)
    return {r["user_id"]: r["display_name"] for r in fetch_all(sql.user_names_in.format(marks(len(ids))), ids)}


def oid_or_404(hex_id: str) -> ObjectId:
    """Parse a review id, or answer 404 if it isn't a valid ObjectId."""
    if not ObjectId.is_valid(hex_id):
        raise ApiError("Review not found.", 404)
    return ObjectId(hex_id)


def stall_or_404(stall_id: int) -> dict:
    """Load a stall from v_stall_directory, or answer 404."""
    row = fetch_one(sql.stall_dir, (stall_id,))
    if not row:
        raise ApiError("Stall not found.", 404)
    return row


def photo(p: dict | None) -> dict | None:
    """A stored photo reduced to the five API fields."""
    return {k: p.get(k) for k in ("url", "thumb", "caption", "source", "credit")} if p else None


def photos_for(rows) -> dict[int, dict]:
    """stall_id -> first profile photo, in one MongoDB query."""
    ids = [r["stall_id"] for r in rows]
    if not ids:
        return {}
    # "photos.0" exists = has a photo; $slice: 1 returns only the first
    docs = mongo_db()["stall_profiles"].find({"_id": {"$in": ids}, "photos.0": {"$exists": True}}, {"photos": {"$slice": 1}})
    return {d["_id"]: photo(d["photos"][0]) for d in docs}


def with_photos(rows) -> list[dict]:
    """The rows with a `photo` key added (the stall's first photo, or None)."""
    photos = photos_for(rows)
    return [{**r, "photo": photos.get(r["stall_id"])} for r in rows]


def cards(rows, *extra: str) -> list[dict]:
    """StallCard dicts (plus the extra columns) with their photo."""
    photos = photos_for(rows)
    return [{**{k: r.get(k) for k in CARD + extra}, "photo": photos.get(r["stall_id"])} for r in rows]


def rows_by_id(ids: list[int]) -> dict[int, dict]:
    """stall_id -> card row, so the caller can keep its own order."""
    return {r["stall_id"]: r for r in fetch_all(sql.stall_cards_in.format(marks(len(ids))), ids)} if ids else {}


def geocode(address: str) -> tuple[float, float] | None:
    """Address / postal code -> (lat, lon): OneMap first, then our hawker_centre table.

    OneMap is Singapore's public geocoder. It is an outside service, so a short timeout keeps a slow reply
    from hanging the request, and any failure falls back to matching a centre's postal code or name locally.
    """
    try:
        r = requests.get("https://www.onemap.gov.sg/api/common/elastic/search",
                         params={"searchVal": address, "returnGeom": "Y", "getAddrDetails": "N", "pageNum": 1}, timeout=8)
        hit = (r.json().get("results") or [None])[0]
        if hit:
            return float(hit["LATITUDE"]), float(hit["LONGITUDE"])
    except (requests.RequestException, ValueError, KeyError):
        pass  # OneMap down or odd reply counts as not found
    row = fetch_one(sql.centre_locate, (address, f"%{address}%"))  # postal code or part of a centre name
    return (float(row["latitude"]), float(row["longitude"])) if row else None


def uid() -> str:
    """The logged-in user's id; only behind @login_required."""
    return current_user()["user_id"]


# ---- session --------------------------------------------------------------------------------
# Log in, register, log out, who am I. Passwords are bcrypt hashes (salted, deliberately slow); the plain
# password is never stored, and ck_user_hash_not_plain in the schema refuses a value that is not a hash.
def _session_user(u: dict) -> dict:
    """Log `u` in, storing only public fields (never the hash)."""
    from app import DEMO_ACCOUNTS
    session["user"] = {k: u[k] for k in ("user_id", "email", "display_name", "role")}
    session["user"]["demo"] = u["email"] in DEMO_ACCOUNTS.values()  # read-only (see demo_read_only)
    return {"user": session["user"]}


@bp.get("/me")
def me():
    """The logged-in user, or null."""
    return {"user": current_user()}


@bp.post("/auth/login")
def login():
    """Check the email and bcrypt password, then store the user in the session."""
    b = body()
    pw = str(b.get("password") or "").encode()
    if len(pw) > 72:  # bcrypt reads at most 72 bytes; longer input is refused, not crashed on
        raise ApiError("Wrong email or password.")
    user = fetch_one(sql.user_by_email, (text(b, "email"),))
    # same message for unknown email and wrong password, so the form doesn't reveal which emails exist
    if not user or not bcrypt.checkpw(pw, user["password_hash"].encode()):
        raise ApiError("Wrong email or password.")
    # Record the login time (last_login_at), then put the user in the signed session cookie.
    execute(sql.user_touch_login, (user["user_id"],))
    return _session_user(user)


@bp.post("/auth/demo")
def demo_login():
    """"Try the demo": sign in as the read-only demo account for `role` (member, moderator or admin)."""
    from app import DEMO_ACCOUNTS
    email = DEMO_ACCOUNTS.get(text(body(), "role") or "member")
    user = fetch_one(sql.user_by_email, (email,)) if email else None
    if not user:
        raise ApiError("The demo accounts aren't loaded. Run `python run.py load`.", 404)
    return _session_user(user)  # no last-login write: the demo data stays untouched


@bp.post("/auth/register")
def register():
    """Create an account (bcrypt-hashed password) and log it in."""
    b = body()
    email, name, pw = text(b, "email"), text(b, "display_name"), str(b.get("password") or "")
    if not (email and name and len(pw) >= 6):
        raise ApiError("Email, display name and a password of 6+ characters are required.")
    if len(pw.encode()) > 72:  # bcrypt's limit
        raise ApiError("The password is too long (at most 72 characters).")
    pw_hash = bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()  # "$2b$..." satisfies ck_user_hash_not_plain
    # No "does this email exist?" SELECT first: that would race with a concurrent sign-up. The UNIQUE
    # constraints decide atomically, and the 1062 duplicate error is turned into the right sentence.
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
    """Forget the user in the session."""
    session.pop("user", None)
    return {"ok": True}


# ---- discovery ------------------------------------------------------------------------------
# Home page, filters, near me and keyword search. All public (no login needed).
@bp.get("/meta")
def meta():
    """Cuisine tree, tags and site totals for the filters and the home page."""
    return {"cuisines": fetch_all(sql.cuisine_tree), "tags": fetch_all(sql.all_tags), "totals": fetch_one(sql.totals)}


@bp.get("/centres")
def centres():
    """Every centre with today's status and its first photo (MongoDB centre_geo)."""
    rows = fetch_all(sql.centres_today)
    photos = {d["centre_id"]: photo(d["photos"][0]) for d in mongo_db()["centre_geo"].find(
        {"photos.0": {"$exists": True}}, {"centre_id": 1, "photos": {"$slice": 1}})}
    return {"centres": [{**r, "photo": photos.get(r["centre_id"])} for r in rows]}


@bp.get("/stalls")
def stalls():
    """Home page search: fixed WHERE fragments chosen by the request; every user value is a %s."""
    a = request.args
    bq = boolean_query(a.get("q", ""))
    cuisine = a.get("cuisine", type=int)
    grade = a.get("grade", "").strip().upper()
    sort = a.get("sort", "rank")
    # An unknown sort quietly falls back to rank rather than failing; it only changes the order.
    sort = sort if sort in SORTS else "rank"
    # The SQL is assembled only from fixed fragments in 03_app_queries.sql; the request decides which
    # fragments are used, never their text. Values go in `params` in the same order as their %s.
    where, params = [sql.stall_search_active], []  # grow together so each %s lines up with its value
    with sql_conn() as conn, conn.cursor() as cur:
        if bq:
            where.append(sql.stall_search_name)
            params += [bq, bq]
        if cuisine:
            # the cuisine and all its sub-cuisines
            ids = [r["cuisine_id"] for r in call_rows(cur, "sp_cuisine_descendants", (cuisine,))] or [cuisine]
            where.append(sql.stall_search_cuisine.format(marks(len(ids))))
            params += ids
        if grade in ("A", "B", "C", "D"):
            where.append(sql.stall_search_grade)
            params.append(grade)
        if a.get("open") == "1":
            where.append(sql.stall_search_open)
        order = SORTS[sort]
        if bq:  # name matches first; its %s goes last because ORDER BY follows WHERE
            order = sql.stall_search_name_first + ", " + order
            params.append(bq)
        cur.execute(f"{sql.stall_search}\nWHERE {' AND '.join(where)}\nORDER BY {order}\n{sql.stall_search_limit}", params)
        rows = [_fix(r) for r in cur.fetchall()]
    return {"results": cards(rows), "sort": sort}


@bp.get("/nearby")
def nearby():
    """Stalls within `radius` of lat/lon or a geocoded address, nearest first."""
    a = request.args
    radius = a.get("radius", 1000, type=int)
    # A fixed set of radii keeps the search bounded and matches the choices offered in the UI.
    if radius not in RADII:
        raise ApiError("radius must be 500, 1000, 2000 or 5000 metres.")
    lat, lon = a.get("lat", type=float), a.get("lon", type=float)
    address = a.get("address", "").strip()
    if lat is not None and lon is not None:
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ApiError("lat must be between -90 and 90, and lon between -180 and 180.")
        label = "your location"
    elif address:
        located = geocode(address)
        if not located:
            raise ApiError(f"Could not find '{address}'. Try a postal code, MRT station or building name.")
        (lat, lon), label = located, address
    else:
        raise ApiError("Give an address, or lat and lon.")
    # Distance search runs in MariaDB (ST_Distance_Sphere on hawker_centre.geom). The MongoDB $geoNear
    # twin in hawkerhub/pipelines.py is only used by the benchmark. Then the full card rows are fetched in
    # one IN query and put back in the procedure's nearest-first order.
    with sql_conn() as conn, conn.cursor() as cur:
        near = call_rows(cur, "sp_stalls_near", (lat, lon, radius, 50))
    by_id = rows_by_id([r["stall_id"] for r in near])
    rows = [{**by_id[r["stall_id"]], "metres": r["metres"]} for r in near if r["stall_id"] in by_id]  # keeps distance order
    return {"origin": {"label": label}, "radius": radius, "results": cards(rows, "metres")}


@bp.get("/search")
def search():
    """Stalls and dishes via MariaDB FULLTEXT, reviews via MongoDB $text.

    Each store searches what it holds: names and dishes are SQL columns with FULLTEXT indexes, review text
    is in MongoDB with the weighted ix_text index. The review hits then get their stall names from SQL in
    one IN query, and a photo from the MongoDB profiles.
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
    return {"stalls": stalls_, "dishes": dishes, "reviews": with_photos(found)}


# ---- centre ---------------------------------------------------------------------------------
# One hawker centre page: SQL facts (details, today's status, closures, ranked stalls) plus MongoDB
# centre_geo (photos, map link, the original GeoJSON properties such as the completion date).
@bp.get("/centres/<int:centre_id>")
def centre(centre_id: int):
    """One centre: details, status, photos, closures and ranked stalls."""
    row = fetch_one(sql.centre, (centre_id,))
    if not row:
        raise ApiError("Hawker centre not found.", 404)
    # RANK() is computed in SQL over this centre's stalls; the chosen display sort is then applied in Python.
    ranked = fetch_all(sql.centre_ranked, (centre_id,))
    sort = request.args.get("sort", "rank")
    sort = sort if sort in RANK_SORTS else "rank"
    ranked.sort(key=RANK_SORTS[sort])
    geo = mongo_db()["centre_geo"].find_one(
        {"centre_id": centre_id}, {"photos": 1, "maps_url": 1, "properties.EST_ORIGINAL_COMPLETION_DATE": 1}) or {}
    if geo.get("photos"):
        photos = [photo(p) for p in geo["photos"]]
    elif row["photo_url"]:  # fall back to the NEA photo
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
# The stall page and everything a member can do on it: review, reply, delete, save, tag.
@bp.get("/stalls/<int:stall_id>")
def stall(stall_id: int):
    """Everything on a stall page except the reviews list (see stall_reviews)."""
    row = stall_or_404(stall_id)
    # One primary-key lookup on the read model, projected to the three fields this page takes from it.
    # `or {}` covers a stall whose profile has not been built yet: the page still works, without extras.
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
    # closed if the centre is closed today, whatever the stall's hours say
    open_now = profiles_mod.is_open_now(hours, now) and bool(row["centre_open_today"])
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
    """One page of reviews, newest first."""
    stall_or_404(stall_id)
    # skip/limit paging over ix_stall_recent (stall_id, created_at desc): the index gives the order, so no
    # in-memory sort. Fine for the number of pages a stall has; a very deep page would want range paging.
    page = max(request.args.get("page", 1, type=int), 1)
    col = mongo_db()["reviews"]
    total = col.count_documents({"stall_id": stall_id})
    docs = list(col.find({"stall_id": stall_id}).sort("created_at", -1).skip((page - 1) * PAGE_SIZE).limit(PAGE_SIZE))
    names, user = display_names(reviews.user_ids_in(docs)), current_user()
    return {"reviews": [reviews.to_json(d, names, user) for d in docs], "page": page,
            "pages": max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1), "total": total}  # round up, at least 1


@bp.post("/stalls/<int:stall_id>/review")
@login_required
def review_post(stall_id: int):
    """Create or edit the user's review; the 1..5 range is checked by ck_rating_score."""
    row = stall_or_404(stall_id)
    b = body()
    score, dish_tags = b.get("score"), b.get("dish_tags") or []
    # bool is a subclass of int, so `true` is refused explicitly
    if not text(b, "body") or not isinstance(score, int) or isinstance(score, bool):
        raise ApiError("A score and a review body are required.")
    if not isinstance(dish_tags, list) or not all(isinstance(t, str) for t in dish_tags):
        raise ApiError("dish_tags must be a list of dish names.")
    # The range check (1..5) is left to MariaDB's ck_rating_score so the rule lives in one place; it runs in
    # step 2 of the write protocol, before anything is written to MongoDB (see app/reviews.py).
    oid, _ = reviews.upsert_review(uid(), row, score, text(b, "title") or None, text(b, "body"), dish_tags)
    doc = mongo_db()["reviews"].find_one({"_id": oid})
    return {"review": reviews.to_json(doc, display_names(reviews.user_ids_in([doc])), current_user())}


@bp.post("/reviews/<hex_id>/replies")
@login_required
def reply_post(hex_id: str):
    """Reply to a review, or to a reply (parent_reply_id)."""
    oid = oid_or_404(hex_id)
    b = body()
    parent = b.get("parent_reply_id") or None
    if not text(b, "body"):
        raise ApiError("A reply needs some text.")
    # A malformed parent id can't name any reply, so it is a 404, not a crash in ObjectId().
    if parent is not None and not ObjectId.is_valid(str(parent)):
        raise ApiError("Reply not found.", 404)
    if not reviews.add_reply(oid, str(parent) if parent else None, uid(), text(b, "body")):
        raise ApiError("Review or reply not found.", 404)
    return {"ok": True}


@bp.delete("/reviews/<hex_id>")
@login_required
def review_delete(hex_id: str):
    """The author, a moderator or an admin may delete a review."""
    oid = oid_or_404(hex_id)
    doc = mongo_db()["reviews"].find_one({"_id": oid}, {"user_id": 1})
    if not doc:
        raise ApiError("Review not found.", 404)
    user = current_user()
    # Authorisation is checked on the server from the stored author, never from the client's can_delete flag.
    if doc["user_id"] != user["user_id"] and user["role"] not in ("moderator", "admin"):
        raise ApiError("You can only delete your own reviews.", 403)
    reviews.delete_review(oid)
    return {"ok": True}


@bp.route("/stalls/<int:stall_id>/favourite", methods=["PUT", "DELETE"])
@login_required
def favourite(stall_id: int):
    """PUT adds, DELETE removes; both safe to repeat."""
    stall_or_404(stall_id)
    # Idempotent by design: INSERT IGNORE on the (user_id, stall_id) primary key and a plain DELETE, so a
    # double click or a retried request leaves the same state.
    add = request.method == "PUT"
    execute(sql.favourite_add if add else sql.favourite_del, (uid(), stall_id))
    return {"is_favourite": add}


@bp.post("/stalls/<int:stall_id>/tags")
@login_required
def tag(stall_id: int):
    """Attach a tag; an unknown tag_id (1452) is handled app-wide."""
    stall_or_404(stall_id)
    try:
        execute(sql.tag_add, (stall_id, body().get("tag_id"), uid()))
    except pymysql.IntegrityError as exc:
        if exc.args[0] == 1062:
            raise ApiError("This stall is already tagged with that.") from None
        raise
    return {"tags": [t["label"] for t in fetch_all(sql.stall_tags, (stall_id,))]}


# ---- pre-orders -----------------------------------------------------------------------------
# Book a collection slot with dishes, list and cancel bookings. The seat count is the contended resource,
# so booking and cancelling run inside stored procedures that lock the row first (SELECT ... FOR UPDATE).
@bp.get("/stalls/<int:stall_id>/slots")
def slots(stall_id: int):
    """A stall's upcoming collection slots with seats left."""
    row = stall_or_404(stall_id)
    return {"stall": {**{k: row[k] for k in ("stall_id", "stall_name", "centre_name")},
                      "photo": photos_for([row]).get(stall_id)},
            "slots": fetch_all(sql.stall_slots, (stall_id,))}


def slot_or_404(slot_id: int) -> dict:
    """Load a collection slot, or answer 404."""
    s = fetch_one(sql.slot, (slot_id,))
    if not s:
        raise ApiError("Collection slot not found.", 404)
    return s


@bp.get("/slots/<int:slot_id>")
def slot(slot_id: int):
    """One collection slot with the stall's available dishes."""
    s = slot_or_404(slot_id)
    return {"slot": s, "menu": fetch_all(sql.stall_menu_available, (s["stall_id"],))}


@bp.post("/slots/<int:slot_id>/preorders")
@login_required
def book(slot_id: int):
    """Book a pre-order; sp_book_preorder does the work in one transaction."""
    # A quick, friendly refusal for a slot that already started. It is a read without a lock, so it is
    # only a courtesy; the seat limit itself is enforced under the row lock inside sp_book_preorder.
    if not slot_or_404(slot_id)["is_future"]:
        raise ApiError("This collection slot has already started, so it can't be booked.")
    items = body().get("items")
    # The items go to the procedure as one JSON array (it walks them with JSON_LENGTH and JSON_VALUE), so
    # the shape is checked here and rebuilt with only the two keys, which keeps unexpected keys out.
    # Prices are not taken from the client: the procedure reads them from stall_dish under the lock.
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ApiError("items must be a list of {dish_id, quantity}.")
    items = [{"dish_id": i.get("dish_id"), "quantity": i.get("quantity")} for i in items]  # only the two expected keys
    with sql_conn() as conn, conn.cursor() as cur:
        # lock happens inside the procedure (SELECT ... FOR UPDATE on the slot); 0 = OUT param placeholder
        cur.callproc("sp_book_preorder", (uid(), slot_id, json.dumps(items), 0))
        cur.execute(sql.out_preorder_id)
        pid = cur.fetchone()["preorder_id"]
        conn.commit()
    return {"preorder_id": pid}


@bp.get("/me/preorders")
@login_required
def my_preorders():
    """The user's pre-orders with items: two queries, grouped in Python."""
    items: dict[int, list] = {}
    for it in fetch_all(sql.my_preorder_items, (uid(),)):
        items.setdefault(it.pop("preorder_id"), []).append(it)
    return {"preorders": [{**o, "items": items.get(o["preorder_id"], [])} for o in fetch_all(sql.my_preorders, (uid(),))]}


@bp.post("/me/preorders/<int:preorder_id>/cancel")
@login_required
def cancel_preorder(preorder_id: int):
    """Cancel the user's own pre-order through sp_cancel_preorder."""
    with sql_conn() as conn, conn.cursor() as cur:  # lock and ownership check happen inside the procedure
        cur.callproc("sp_cancel_preorder", (preorder_id, uid()))
        conn.commit()
    return {"ok": True}


# ---- insights -------------------------------------------------------------------------------
# Read-only analytics: SQL views (hygiene vs sentiment, window-function leaderboard), the stored snapshot
# mv_stall_scores (top 20), and a MongoDB time-series aggregation (rainfall by hour).
# Grades and ratings are generated data with a built-in grade effect, so these charts demonstrate the queries.
@bp.get("/insights/hygiene")
def insights_hygiene():
    """Rating stats per NEA hygiene grade (v_hygiene_vs_sentiment)."""
    return {"rows": fetch_all(sql.hygiene_vs_sentiment)}


@bp.get("/insights/top")
def insights_top():
    """Top 20 from the materialised table, with when it was last refreshed.

    The snapshot is only as new as its last refresh (POST /insights/refresh), so refreshed_at is returned
    for the page to show; this is the usual trade of freshness for a cheap read.
    """
    rows = cards(fetch_all(sql.mv_top20))
    return {"refreshed_at": fetch_one(sql.mv_refreshed)["refreshed_at"],
            "rows": [{**r, "rank": i} for i, r in enumerate(rows, 1)]}


@bp.get("/insights/centres")
def insights_centres():
    """Centre leaderboard from the window-function view, with photos."""
    return {"rows": with_photos(fetch_all(sql.window_leaderboard))}


@bp.get("/insights/weather")
def insights_weather():
    """Hourly rainfall for the one day of loaded weather data."""
    day = datetime(2026, 9, 21, tzinfo=SGT)
    rain = mongo_db()["weather_readings"].aggregate(pipelines.rainfall_by_hour(day, day + timedelta(days=1)))
    return {"day": day.date(),  # pymongo returns naive UTC; hours are shown in Singapore time
            "rows": [{"hour": (r["hour"] + timedelta(hours=8)).strftime("%H:%M"), "rain_mm": r["rain_mm"],
                      "stations": r["stations"]} for r in rain]}


@bp.post("/insights/refresh")
@role_required("admin")
def insights_refresh():
    """Rebuild mv_stall_scores in one transaction."""
    with sql_conn() as conn, conn.cursor() as cur:
        cur.callproc("sp_refresh_stall_scores")
        conn.commit()
    return {"refreshed_at": fetch_one(sql.mv_refreshed)["refreshed_at"]}
