"""Public + member routes. Admin CRUD lives in app/admin.py."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone

import bcrypt
import pymysql
from bson import ObjectId
from bson.errors import InvalidId
from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from app import flash_db_error, login_required, queries, reviews
from hawkerhub import pipelines, profiles as profiles_mod
from hawkerhub.db import mongo_db, sql_conn

bp = Blueprint("main", __name__)
PAGE_SIZE = 10
SGT = timezone(timedelta(hours=8))


# ---- helpers ------------------------------------------------------------------------------
def fetch_all(sql: str, params=()):
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def fetch_one(sql: str, params=()):
    rows = fetch_all(sql, params)
    return rows[0] if rows else None


def call_rows(cur, proc: str, args: tuple) -> list:
    """CALL a result-set procedure and drain every result set so the cursor is reusable."""
    cur.callproc(proc, args)
    rows = cur.fetchall()
    while cur.nextset():
        pass
    return rows


def boolean_query(q: str) -> str:
    """Turn free text into a safe FULLTEXT BOOLEAN MODE query: word chars only, prefix match."""
    words = re.findall(r"\w+", q)
    return " ".join(f"+{w}*" for w in words)


def display_names(user_ids: set[str]) -> dict[str, str]:
    if not user_ids:
        return {}
    ids = list(user_ids)
    rows = fetch_all(queries.USER_NAMES.format(",".join(["%s"] * len(ids))), ids)
    return {r["user_id"]: r["display_name"] for r in rows}


def oid_or_404(hex_id: str) -> ObjectId:
    try:
        return ObjectId(hex_id)
    except InvalidId:
        abort(404)


SORTS = {  # user-facing sort keys -> ORDER BY (whitelist; never interpolate user input)
    "rank": "d.bayesian_score DESC, d.stall_name",
    "rating": "d.raw_mean DESC, d.review_count DESC, d.stall_name",
    "reviews": "d.review_count DESC, d.stall_name",
    "grade": "d.hygiene_grade IS NULL, d.hygiene_grade, d.stall_name",
    "price": "d.cheapest_dish IS NULL, d.cheapest_dish, d.stall_name",
    "name": "d.stall_name",
}
RANK_SORTS = {  # for rows from v_stall_rank_in_centre (sorted in Python)
    "rank": lambda r: (r["rank_in_centre"], r["stall_name"]),
    "rating": lambda r: (-(r.get("raw_mean") or 0), -(r["review_count"] or 0), r["stall_name"]),
    "reviews": lambda r: (-(r["review_count"] or 0), r["stall_name"]),
    "grade": lambda r: (r["hygiene_grade"] is None, r["hygiene_grade"] or "", r["stall_name"]),
    "name": lambda r: r["stall_name"],
}


def sort_key() -> str:
    key = request.args.get("sort", "rank")
    return key if key in SORTS else "rank"


def photos_for(rows, key="stall_id") -> dict[int, dict]:
    """stall_id -> representative photo (stall_profiles.photos[0]) for a list of result rows."""
    ids = [r[key] for r in rows]
    if not ids:
        return {}
    docs = mongo_db()["stall_profiles"].find({"_id": {"$in": ids}, "photos.0": {"$exists": True}}, {"photos": {"$slice": 1}})
    return {d["_id"]: d["photos"][0] for d in docs}


def geocode(address: str) -> tuple[float, float] | None:
    """Singapore address / building / postal code -> (lat, lon).

    OneMap (free, no key) first; if it is unreachable or finds nothing, fall back to our own
    hawker_centre table (postal code or a word of the centre name), so "Maxwell" or "069184"
    always resolves even offline.
    """
    import requests

    try:
        r = requests.get("https://www.onemap.gov.sg/api/common/elastic/search",
                         params={"searchVal": address, "returnGeom": "Y", "getAddrDetails": "N", "pageNum": 1}, timeout=8)
        hit = (r.json().get("results") or [None])[0]
        if hit:
            return float(hit["LATITUDE"]), float(hit["LONGITUDE"])
    except (requests.RequestException, ValueError, KeyError):
        pass
    row = fetch_one(queries.CENTRE_LOCATE, (address, f"%{address}%"))
    return (float(row["latitude"]), float(row["longitude"])) if row else None


def me() -> dict:
    return session["user"]


# ---- home / search ------------------------------------------------------------------------
@bp.get("/")
def home():
    q = request.args.get("q", "").strip()
    cuisine = request.args.get("cuisine", type=int)
    grade = request.args.get("grade", "").strip().upper()
    open_today = request.args.get("open") == "1"
    lat, lon = request.args.get("lat", type=float), request.args.get("lon", type=float)
    radius = request.args.get("radius", 1000, type=int)
    address = request.args.get("address", "").strip()
    sort = sort_key()
    if address and lat is None:
        located = geocode(address)
        if located:
            lat, lon = located
        else:
            flash(f"Could not find '{address}'. Try a postal code, MRT station or building name.", "error")
    searched = "q" in request.args or any([cuisine, grade, open_today])   # the find form was submitted

    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(queries.CENTRES_TODAY)
        centres = cur.fetchall()
        cur.execute(queries.CUISINE_TREE)
        cuisines = cur.fetchall()

        results, near = [], []
        if searched:
            where, params = [queries.STALL_SEARCH_ACTIVE], []
            if q:
                bq = boolean_query(q)
                where.append(queries.STALL_SEARCH_NAME)
                params += [bq, bq]
            if cuisine:
                ids = [r["cuisine_id"] for r in call_rows(cur, "sp_cuisine_descendants", (cuisine,))] or [cuisine]
                where.append("d.cuisine_id IN (" + ",".join(["%s"] * len(ids)) + ")")
                params += ids
            if grade in ("A", "B", "C", "D"):
                where.append(queries.STALL_SEARCH_GRADE)
                params.append(grade)
            if open_today:
                where.append(queries.STALL_SEARCH_OPEN)
            order = SORTS[sort]
            if q:                                   # stalls whose NAME matches come before stalls that merely sell the dish
                order = queries.STALL_SEARCH_NAME_FIRST + ", " + order
                params.append(bq)
            cur.execute(queries.STALL_SEARCH + " WHERE " + " AND ".join(where) + " ORDER BY " + order + " LIMIT 50", params)
            results = cur.fetchall()
        if lat is not None and lon is not None:
            near = call_rows(cur, "sp_stalls_near", (lat, lon, radius, 20))

    return render_template("index.html", centres=centres, cuisines=cuisines, results=results, near=near,
                           searched=searched, q=q, cuisine=cuisine, grade=grade, open_today=open_today,
                           lat=lat, lon=lon, radius=radius, address=address, sort=sort, photos=photos_for(results + near))


@bp.get("/search")
def search():
    q = request.args.get("q", "").strip()
    mongo_hits, sql_stalls, sql_dishes = [], [], []
    t_mongo = t_sql = 0.0
    if q:
        t0 = time.perf_counter()
        mongo_hits = list(mongo_db()["reviews"].aggregate(pipelines.text_search(q, 20)))
        t_mongo = (time.perf_counter() - t0) * 1000

        bq = boolean_query(q)
        t0 = time.perf_counter()
        with sql_conn() as conn, conn.cursor() as cur:
            cur.execute(queries.FT_STALLS, (bq, bq))
            sql_stalls = cur.fetchall()
            cur.execute(queries.FT_DISHES, (bq, bq))
            sql_dishes = cur.fetchall()
        t_sql = (time.perf_counter() - t0) * 1000
    names = display_names({h["user_id"] for h in mongo_hits if h.get("user_id")})
    stall_names = {r["stall_id"]: r["name"] for r in fetch_all(queries.STALL_NAMES_IN.format(",".join(["%s"] * len(mongo_hits))),
                                                              tuple(h["stall_id"] for h in mongo_hits))} if mongo_hits else {}
    return render_template("search.html", q=q, mongo_hits=mongo_hits, sql_stalls=sql_stalls, sql_dishes=sql_dishes,
                           photos=photos_for(sql_stalls), names=names, stall_names=stall_names)


# ---- centre ---------------------------------------------------------------------------------
@bp.get("/centres/<int:centre_id>")
def centre(centre_id: int):
    row = fetch_one(queries.CENTRE, (centre_id,))
    if not row:
        abort(404)
    status = fetch_one(queries.CENTRE_STATUS, (centre_id,))
    closures = fetch_all(queries.CENTRE_CLOSURES, (centre_id,))
    ranked = fetch_all(queries.CENTRE_RANKED, (centre_id,))
    sort = request.args.get("sort", "rank")
    sort = sort if sort in RANK_SORTS else "rank"
    ranked.sort(key=RANK_SORTS[sort])
    geo = mongo_db()["centre_geo"].find_one({"centre_id": centre_id})
    return render_template("centre.html", centre=row, status=status, closures=closures, ranked=ranked, geo=geo,
                           sort=sort, photos=photos_for(ranked))


# ---- stall ----------------------------------------------------------------------------------
@bp.get("/stalls/<int:stall_id>")
def stall(stall_id: int):
    row = fetch_one(queries.STALL_DIR, (stall_id,))
    if not row:
        abort(404)
    menu = fetch_all(queries.STALL_MENU, (stall_id,))
    grades = fetch_all(queries.STALL_GRADES, (stall_id,))
    tags = fetch_all(queries.STALL_TAGS, (stall_id,))
    all_tags = fetch_all(queries.ALL_TAGS)

    db = mongo_db()
    profile = db["stall_profiles"].find_one({"_id": stall_id})
    page = max(request.args.get("page", 1, type=int), 1)
    total = db["reviews"].count_documents({"stall_id": stall_id})
    docs = list(db["reviews"].find({"stall_id": stall_id}).sort("created_at", -1)
                .skip((page - 1) * PAGE_SIZE).limit(PAGE_SIZE))
    names = display_names(reviews.user_ids_in(docs))

    user = session.get("user")
    is_fav, mine = False, None
    if user:
        is_fav = fetch_one(queries.IS_FAVOURITE, (user["user_id"], stall_id)) is not None
        mine = db["reviews"].find_one({"user_id": user["user_id"], "stall_id": stall_id, "source": "user"})
    now_sgt = datetime.now(SGT)
    open_now = profiles_mod.is_open_now(profile.get("opening_hours") if profile else None, now_sgt)
    return render_template("stall.html", s=row, menu=menu, grades=grades, tags=tags, all_tags=all_tags,
                           profile=profile, docs=docs, names=names, page=page, pages=max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1),
                           total=total, is_fav=is_fav, mine=mine, open_now=open_now, today=profiles_mod.DAYS[now_sgt.weekday()],
                           days=profiles_mod.DAYS)


@bp.post("/stalls/<int:stall_id>/review")
@login_required
def review_post(stall_id: int):
    row = fetch_one(queries.STALL_DIR, (stall_id,))
    if not row:
        abort(404)
    body = request.form.get("body", "").strip()
    title = request.form.get("title", "").strip() or None
    score = request.form.get("score", type=int)
    dish_tags = request.form.getlist("dish_tags")
    if not body or score is None:
        flash("A score and a review body are required.", "error")
        return redirect(url_for("main.stall", stall_id=stall_id))
    try:
        oid, rating_id = reviews.upsert_review(me()["user_id"], row, score, title, body, dish_tags)
        flash(f"Review saved (rating #{rating_id}, document {oid}).", "ok")
    except pymysql.MySQLError as exc:
        flash_db_error(exc)
    except Exception as exc:  # Mongo step failed after the SQL commit: predicate (a) will find the row
        flash(f"Rating stored but the review document failed: {exc}", "error")
    return redirect(url_for("main.stall", stall_id=stall_id))


@bp.post("/reviews/<hex_id>/reply")
@login_required
def reply_post(hex_id: str):
    oid = oid_or_404(hex_id)
    body = request.form.get("body", "").strip()
    stall_id = request.form.get("stall_id", type=int)
    if body and reviews.add_reply(oid, request.form.get("parent") or None, me()["user_id"], body):
        flash("Reply posted.", "ok")
    else:
        flash("Could not post the reply.", "error")
    return redirect(url_for("main.stall", stall_id=stall_id) if stall_id else url_for("main.home"))


@bp.post("/reviews/<hex_id>/delete")
@login_required
def review_delete(hex_id: str):
    oid = oid_or_404(hex_id)
    doc = mongo_db()["reviews"].find_one({"_id": oid}, {"user_id": 1, "stall_id": 1})
    if not doc:
        abort(404)
    user = me()
    if doc["user_id"] != user["user_id"] and user["role"] not in ("moderator", "admin"):
        abort(403)
    try:
        reviews.delete_review(oid)
        flash("Review deleted.", "ok")
    except pymysql.MySQLError as exc:
        flash_db_error(exc)
    return redirect(url_for("main.stall", stall_id=doc["stall_id"]))


@bp.post("/stalls/<int:stall_id>/favourite")
@login_required
def favourite(stall_id: int):
    with sql_conn() as conn, conn.cursor() as cur:
        try:
            if request.form.get("action") == "remove":
                cur.execute(queries.FAVOURITE_DEL, (me()["user_id"], stall_id))
            else:
                cur.execute(queries.FAVOURITE_ADD, (me()["user_id"], stall_id))
            conn.commit()
        except pymysql.MySQLError as exc:
            flash_db_error(exc)
    return redirect(url_for("main.stall", stall_id=stall_id))


@bp.post("/stalls/<int:stall_id>/tag")
@login_required
def tag(stall_id: int):
    with sql_conn() as conn, conn.cursor() as cur:
        try:
            cur.execute(queries.TAG_ADD, (stall_id, request.form.get("tag_id", type=int), me()["user_id"]))
            conn.commit()
            flash("Tag added.", "ok")
        except pymysql.MySQLError as exc:
            flash_db_error(exc)
    return redirect(url_for("main.stall", stall_id=stall_id))


# ---- pre-orders -----------------------------------------------------------------------------
@bp.get("/stalls/<int:stall_id>/slots")
def slots(stall_id: int):
    row = fetch_one(queries.STALL_DIR, (stall_id,))
    if not row:
        abort(404)
    return render_template("slots.html", s=row, slots=fetch_all(queries.STALL_SLOTS, (stall_id,)))


@bp.route("/preorder/<int:slot_id>", methods=["GET", "POST"])
@login_required
def preorder(slot_id: int):
    slot = fetch_one(queries.SLOT, (slot_id,))
    if not slot:
        abort(404)
    menu = fetch_all(queries.STALL_MENU_AVAILABLE, (slot["stall_id"],))
    if request.method == "POST":
        items = [{"dish_id": d["dish_id"], "quantity": qty}
                 for d in menu if (qty := request.form.get(f"qty_{d['dish_id']}", 0, type=int)) > 0]
        with sql_conn() as conn, conn.cursor() as cur:
            try:
                cur.callproc("sp_book_preorder", (me()["user_id"], slot_id, json.dumps(items), 0))
                cur.execute("SELECT @_sp_book_preorder_3 AS preorder_id")
                pid = cur.fetchone()["preorder_id"]
                conn.commit()
                flash(f"Pre-order #{pid} booked.", "ok")
                return redirect(url_for("main.my_preorders"))
            except pymysql.MySQLError as exc:
                flash_db_error(exc)
    return render_template("preorder.html", slot=slot, menu=menu)


@bp.get("/me/preorders")
@login_required
def my_preorders():
    orders = fetch_all(queries.MY_PREORDERS, (me()["user_id"],))
    items: dict[int, list] = {}
    for it in fetch_all(queries.MY_PREORDER_ITEMS, (me()["user_id"],)):
        items.setdefault(it["preorder_id"], []).append(it)
    return render_template("my_preorders.html", orders=orders, items=items)


@bp.post("/me/preorders/<int:preorder_id>/cancel")
@login_required
def cancel_preorder(preorder_id: int):
    with sql_conn() as conn, conn.cursor() as cur:
        try:
            cur.callproc("sp_cancel_preorder", (preorder_id, me()["user_id"]))
            conn.commit()
            flash(f"Pre-order #{preorder_id} cancelled.", "ok")
        except pymysql.MySQLError as exc:
            flash_db_error(exc)
    return redirect(url_for("main.my_preorders"))


# ---- analytics ------------------------------------------------------------------------------
@bp.get("/analytics")
@bp.get("/analytics/<section>")
def analytics(section: str | None = None):
    if section not in (None, "hygiene", "top", "centres", "weather"):
        abort(404)
    sql_hvs = fetch_all(queries.HYGIENE_VS_SENTIMENT)
    db = mongo_db()
    mongo_hvs = list(db["stall_profiles"].aggregate(pipelines.hygiene_vs_sentiment()))
    top20 = fetch_all(queries.MV_TOP20)
    mv = fetch_one(queries.MV_REFRESHED)
    window = fetch_all(queries.WINDOW_LEADERBOARD)
    day = datetime(2026, 9, 21, tzinfo=SGT)
    rain = list(db["weather_readings"].aggregate(pipelines.rainfall_by_hour(day, day + timedelta(days=1))))
    for r in rain:  # pymongo returns naive UTC; show Singapore time
        r["hour_sgt"] = r["hour"] + timedelta(hours=8)
    return render_template("analytics.html", section=section, sql_hvs=sql_hvs, mongo_hvs=mongo_hvs, top20=top20, mv=mv,
                           window=window, rain=rain, rain_day=day.date(), photos=photos_for(top20) if section == "top" else {})


@bp.post("/analytics/refresh")
@login_required
def analytics_refresh():
    if me()["role"] != "admin":
        abort(403)
    with sql_conn() as conn, conn.cursor() as cur:
        try:
            cur.callproc("sp_refresh_stall_scores")
            conn.commit()
            flash("mv_stall_scores refreshed.", "ok")
        except pymysql.MySQLError as exc:
            flash_db_error(exc)
    return redirect(url_for("main.analytics"))


# ---- auth -----------------------------------------------------------------------------------
@bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        name = request.form.get("display_name", "").strip()
        pw = request.form.get("password", "")
        postal = request.form.get("home_postal_code", "").strip() or None
        if not (email and name and len(pw) >= 6):
            flash("Email, display name and a password of 6+ characters are required.", "error")
        else:
            pw_hash = bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()  # "$2b$..." satisfies ck_user_hash_not_plain
            with sql_conn() as conn, conn.cursor() as cur:
                try:
                    cur.execute(queries.USER_INSERT, (email, pw_hash, name, postal))
                    conn.commit()
                    flash("Account created, please log in.", "ok")
                    return redirect(url_for("main.login"))
                except pymysql.MySQLError as exc:
                    flash_db_error(exc)
    return render_template("register.html")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = fetch_one(queries.USER_BY_EMAIL, (request.form.get("email", "").strip(),))
        pw = request.form.get("password", "").encode()
        if user and bcrypt.checkpw(pw, user["password_hash"].encode()):
            session["user"] = {"user_id": user["user_id"], "display_name": user["display_name"], "role": user["role"]}
            with sql_conn() as conn, conn.cursor() as cur:
                cur.execute(queries.USER_TOUCH_LOGIN, (user["user_id"],))
                conn.commit()
            flash(f"Welcome back, {user['display_name']}.", "ok")
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") else url_for("main.home"))
        flash("Invalid email or password.", "error")
    return render_template("login.html")


@bp.get("/logout")
def logout():
    session.pop("user", None)
    flash("Logged out.", "ok")
    return redirect(url_for("main.home"))
