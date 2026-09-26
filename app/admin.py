"""Admin JSON endpoints under /api/admin: stalls, grades, menus, slots, dishes, closures, consistency.

Where this file sits:
    browser (admin pages of the React app) -> Flask /api/admin (this file) -> MariaDB, MongoDB

Every endpoint needs the 'admin' role, except collection slots, which stall owners may also add.
The endpoints are thin: validation lives mostly in the database. Stored procedures SIGNAL when a
business rule is broken (an overlapping slot or closure, a grade that did not change) and
constraints reject bad values. app/__init__.py turns those database errors into readable 400s,
so this file rarely needs its own checks.
"""

from __future__ import annotations

from datetime import datetime

from flask import Blueprint, request

from app import SGT, ApiError, queries as sql, role_required
from app.routes import body, execute, fetch_all, fetch_one, text
from hawkerhub import consistency
from hawkerhub.db import sql_conn

bp = Blueprint("admin", __name__, url_prefix="/api/admin")
# Column order of the INSERT/UPDATE statements in sql/03_app_queries.sql; merged() follows it.
STALL_FIELDS = ("centre_id", "cuisine_id", "unit_number", "name", "trade_type", "monthly_rental", "is_active")
DISH_FIELDS = ("name", "romanised_name", "description")
admin_only = role_required("admin")


def merged(fields: tuple, b: dict, base: dict) -> tuple:
    """Values for every column: the request body's fields over `base`; "" counts as NULL.

    This makes PATCH partial: a field the request leaves out keeps its current value from `base`
    (the existing row), so the UPDATE can always set every column. Booleans become 1/0 for MariaDB.
    """
    out = []
    for k in fields:
        v = b[k] if k in b else base.get(k)
        v = v.strip() if isinstance(v, str) else v
        out.append(int(v) if isinstance(v, bool) else (None if v == "" else v))
    return tuple(out)


def stall_or_404(stall_id: int) -> dict:
    """The stall's raw row from the stall table (inactive stalls included), or a 404 error."""
    row = fetch_one(sql.admin_stall, (stall_id,))
    if not row:
        raise ApiError("Stall not found.", 404)
    return row


def sgt_naive(value) -> datetime:
    """ISO datetime from the request -> naive Singapore time (the database session's zone).

    The browser may send "2026-09-21T11:00:00Z" (UTC). DATETIME columns store no time zone, and
    our sessions run in +08:00, so the value is converted to Singapore time and the zone dropped.
    Text with no zone is taken as Singapore time already. Bad text raises ValueError.
    """
    dt = datetime.fromisoformat(str(value or ""))
    return dt.astimezone(SGT).replace(tzinfo=None) if dt.tzinfo else dt


# ---- stalls ---------------------------------------------------------------------------------
@bp.get("/stalls")
@admin_only
def stalls():
    """Up to 100 stalls (inactive ones too) whose name contains ?q=, newest first."""
    return {"stalls": fetch_all(sql.admin_stalls, (f"%{request.args.get('q', '').strip()}%",))}


@bp.post("/stalls")
@admin_only
def stall_create():
    """Insert a stall (active by default). Returns the new stall_id (AUTO_INCREMENT)."""
    b = body()
    if not (b.get("centre_id") and text(b, "unit_number") and text(b, "name")):
        raise ApiError("Centre, unit number and name are required.")
    return {"stall_id": execute(sql.stall_insert, merged(STALL_FIELDS, b, {"is_active": 1}))}


@bp.get("/stalls/<int:stall_id>")
@admin_only
def stall_get(stall_id: int):
    """One stall for the edit form: its row, grade history, and the centre and cuisine choices."""
    return {"stall": {**stall_or_404(stall_id), "grades": fetch_all(sql.stall_grades, (stall_id,))},
            "centres": fetch_all(sql.centres_all), "cuisines": fetch_all(sql.cuisine_tree)}


@bp.patch("/stalls/<int:stall_id>")
@admin_only
def stall_edit(stall_id: int):
    """Partial update of a stall: fields not in the body keep their current values (see merged)."""
    execute(sql.stall_update, (*merged(STALL_FIELDS, body(), stall_or_404(stall_id)), stall_id))
    return {"ok": True}


@bp.post("/stalls/<int:stall_id>/deactivate")
@admin_only
def stall_deactivate(stall_id: int):
    """Soft delete: set is_active = 0. The stall leaves every list, but its history is kept."""
    stall_or_404(stall_id)
    execute(sql.stall_deactivate, (stall_id,))
    return {"ok": True}


@bp.post("/stalls/<int:stall_id>/grade")
@admin_only
def stall_grade(stall_id: int):
    """Record a new NEA hygiene grade.

    sp_record_grade updates the stall row AND appends to stall_grade_history in one transaction:
    if either fails (e.g. a second grade on the same date breaks the history's UNIQUE key), both
    are rolled back, so the current grade and the history never disagree.
    """
    stall_or_404(stall_id)
    b = body()
    grade = text(b, "hygiene_grade").upper()
    if grade not in ("A", "B", "C", "D"):
        raise ApiError("Grade must be A, B, C or D.")
    with sql_conn() as conn, conn.cursor() as cur:  # stall row + history row in one transaction
        cur.callproc("sp_record_grade", (stall_id, grade, b.get("demerit_points") or 0, b.get("awarded_on") or None))
        conn.commit()
    return {"ok": True}


@bp.get("/stalls/<int:stall_id>/menu")
@admin_only
def stall_menu(stall_id: int):
    """The stall, its menu (stall_dish), and the whole dish catalogue to pick new items from."""
    return {"stall": stall_or_404(stall_id), "menu": fetch_all(sql.stall_menu, (stall_id,)),
            "dishes": fetch_all(sql.dishes_all)}


@bp.put("/stalls/<int:stall_id>/menu/<int:dish_id>")
@admin_only
def menu_put(stall_id: int, dish_id: int):
    """Add a dish to the stall's menu, or change its price/flags if it is already there (upsert).

    The price is checked by a CHECK constraint on stall_dish; an unknown dish_id fails the
    foreign key. Both come back as readable 400 errors.
    """
    stall_or_404(stall_id)
    b = body()
    execute(sql.stall_dish_upsert, (stall_id, dish_id, b.get("price"), 1 if b.get("is_signature") else 0,
                                    1 if b.get("is_available", True) else 0))
    return {"ok": True}


@bp.delete("/stalls/<int:stall_id>/menu/<int:dish_id>")
@admin_only
def menu_delete(stall_id: int, dish_id: int):
    """Take a dish off the stall's menu (deletes the stall_dish row).

    The foreign key from preorder_item refuses this (error 1451) while a pre-order still contains
    the dish; mark it unavailable with menu_put instead.
    """
    execute(sql.stall_dish_delete, (stall_id, dish_id))
    return {"ok": True}


@bp.route("/stalls/<int:stall_id>/slots", methods=["GET", "POST"])
@role_required("admin", "stall_owner")
def stall_slots(stall_id: int):
    """GET: every collection slot of the stall, past and future. POST: add a slot.

    sp_add_slot locks the stall row (SELECT ... FOR UPDATE) so two admins adding slots at once
    are handled one after the other, then refuses a window that overlaps an existing slot.
    """
    stall_or_404(stall_id)
    if request.method == "GET":
        return {"slots": fetch_all(sql.stall_all_slots, (stall_id,))}
    b = body()
    try:
        opens, closes = sgt_naive(b.get("opens_at")), sgt_naive(b.get("closes_at"))
    except ValueError:
        raise ApiError("Enter valid opening and closing times.") from None
    with sql_conn() as conn, conn.cursor() as cur:  # sp_add_slot refuses an overlapping window (SIGNAL)
        # The final 0 stands in for the OUT parameter; out_slot_id reads the new id back.
        cur.callproc("sp_add_slot", (stall_id, opens, closes, b.get("capacity"), 0))
        cur.execute(sql.out_slot_id)
        slot_id = cur.fetchone()["slot_id"]
        conn.commit()
    return {"slot_id": slot_id}


# ---- dishes ---------------------------------------------------------------------------------
@bp.route("/dishes", methods=["GET", "POST"])
@admin_only
def dishes():
    """GET: the dish catalogue. POST: add a dish to it (not yet on any stall's menu)."""
    if request.method == "GET":
        return {"dishes": fetch_all(sql.dishes_all)}
    b = body()
    if not text(b, "name"):
        raise ApiError("A dish needs a name.")
    return {"dish_id": execute(sql.dish_insert, merged(DISH_FIELDS, b, {}))}


@bp.patch("/dishes/<int:dish_id>")
@admin_only
def dish_edit(dish_id: int):
    """Partial update of a catalogue dish (name, romanised name, description)."""
    dish = fetch_one(sql.dish, (dish_id,))
    if not dish:
        raise ApiError("Dish not found.", 404)
    execute(sql.dish_update, (*merged(DISH_FIELDS, body(), dish), dish_id))
    return {"ok": True}


# ---- centres / closures ---------------------------------------------------------------------
@bp.get("/centres")
@admin_only
def centres():
    """Every hawker centre with today's status (v_centre_status_today), for the closures page."""
    return {"centres": fetch_all(sql.centres_today)}


@bp.route("/centres/<int:centre_id>/closures", methods=["GET", "POST"])
@admin_only
def closures(centre_id: int):
    """GET: a centre's closure windows (cleaning, repairs). POST: add one.

    sp_add_closure locks the centre row so concurrent inserts for one centre run one at a time,
    then refuses a window that overlaps an existing closure.
    """
    centre = fetch_one(sql.centre, (centre_id,))
    if not centre:
        raise ApiError("Hawker centre not found.", 404)
    if request.method == "GET":
        return {"centre": {"centre_id": centre["centre_id"], "name": centre["name"]},
                "closures": fetch_all(sql.centre_closures, (centre_id,))}
    b = body()
    with sql_conn() as conn, conn.cursor() as cur:  # sp_add_closure refuses an overlapping window (SIGNAL)
        cur.callproc("sp_add_closure", (centre_id, b.get("starts_on") or None, b.get("ends_on") or None,
                                        text(b, "reason") or "cleaning", text(b, "remarks") or None, 0))
        cur.execute(sql.out_closure_id)
        closure_id = cur.fetchone()["closure_id"]
        conn.commit()
    return {"closure_id": closure_id}


# ---- consistency ----------------------------------------------------------------------------
@bp.route("/consistency", methods=["GET", "POST"])
@admin_only
def consistency_report():
    """GET: list ratings and reviews that lost their partner in the other database.
    POST: repair them. See hawkerhub/consistency.py for what counts as an orphan."""
    if request.method == "GET":
        return consistency.find_orphans()
    result = consistency.repair()
    return {"sql_cleared": result["sql_cleared"], "mongo_deleted": result["mongo_deleted"]}
