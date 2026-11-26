"""Admin JSON endpoints under /api/admin (admin role; slots also allow stall owners).

Most validation is in the database: procedures SIGNAL and constraints reject, app/__init__.py makes that a 400.
"""

from __future__ import annotations

from datetime import datetime

from flask import Blueprint, current_app, request
from pymongo.errors import PyMongoError

from app import SGT, ApiError, queries as sql, role_required
from app.routes import body, execute, fetch_all, fetch_one, text
from hawkerhub import consistency, profiles
from hawkerhub.db import sql_conn

bp = Blueprint("admin", __name__, url_prefix="/api/admin")
# column order of the INSERT/UPDATE statements in sql/03_app_queries.sql
STALL_FIELDS = ("centre_id", "cuisine_id", "unit_number", "name", "trade_type", "monthly_rental", "is_active")
DISH_FIELDS = ("name", "romanised_name", "description")
admin_only = role_required("admin")


def merged(fields: tuple, b: dict, base: dict) -> tuple:
    """Body values over `base` for every column ("" -> NULL, bool -> 1/0), so PATCH is partial."""
    out = []
    for k in fields:
        v = b[k] if k in b else base.get(k)
        v = v.strip() if isinstance(v, str) else v
        out.append(int(v) if isinstance(v, bool) else (None if v == "" else v))
    return tuple(out)


def stall_or_404(stall_id: int) -> dict:
    """The raw stall row (inactive included), or 404."""
    row = fetch_one(sql.admin_stall, (stall_id,))
    if not row:
        raise ApiError("Stall not found.", 404)
    return row


def refresh(stall_ids: list[int]) -> None:
    """Rebuild these stalls' MongoDB profiles after an SQL edit. The SQL change is already committed,
    so a MongoDB outage only logs; the next review or edit of the stall rebuilds it."""
    try:
        profiles.rebuild(stall_ids)
    except PyMongoError as exc:
        current_app.logger.warning("profile rebuild for %s skipped: %s", stall_ids, exc)


def sgt_naive(value) -> datetime:
    """ISO text -> naive Singapore time; text without a zone is already SGT. Bad text raises ValueError."""
    dt = datetime.fromisoformat(str(value or ""))
    return dt.astimezone(SGT).replace(tzinfo=None) if dt.tzinfo else dt


# ---- stalls ---------------------------------------------------------------------------------
@bp.get("/stalls")
@admin_only
def stalls():
    """Search stalls by name for the admin list."""
    return {"stalls": fetch_all(sql.admin_stalls, (f"%{request.args.get('q', '').strip()}%",))}


@bp.post("/stalls")
@admin_only
def stall_create():
    """Add a new stall to a centre (admin)."""
    b = body()
    if not (b.get("centre_id") and text(b, "unit_number") and text(b, "name")):
        raise ApiError("Centre, unit number and name are required.")
    stall_id = execute(sql.stall_insert, merged(STALL_FIELDS, b, {"is_active": 1}))
    refresh([stall_id])
    return {"stall_id": stall_id}


@bp.get("/stalls/<int:stall_id>")
@admin_only
def stall_get(stall_id: int):
    """One stall with its grade history, plus the centre and cuisine lists for the edit form."""
    return {"stall": {**stall_or_404(stall_id), "grades": fetch_all(sql.stall_grades, (stall_id,))},
            "centres": fetch_all(sql.centres_all), "cuisines": fetch_all(sql.cuisine_tree)}


@bp.patch("/stalls/<int:stall_id>")
@admin_only
def stall_edit(stall_id: int):
    """Update a stall's fields; anything not sent keeps its current value."""
    execute(sql.stall_update, (*merged(STALL_FIELDS, body(), stall_or_404(stall_id)), stall_id))
    refresh([stall_id])
    return {"ok": True}


@bp.post("/stalls/<int:stall_id>/deactivate")
@admin_only
def stall_deactivate(stall_id: int):
    """Soft delete: is_active = 0, history kept."""
    stall_or_404(stall_id)
    execute(sql.stall_deactivate, (stall_id,))
    refresh([stall_id])
    return {"ok": True}


@bp.post("/stalls/<int:stall_id>/grade")
@admin_only
def stall_grade(stall_id: int):
    """Record a new hygiene grade through sp_record_grade (stall row and history in one go)."""
    stall_or_404(stall_id)
    b = body()
    grade = text(b, "hygiene_grade").upper()
    if grade not in ("A", "B", "C", "D"):
        raise ApiError("Grade must be A, B, C or D.")
    with sql_conn() as conn, conn.cursor() as cur:  # stall row + history row in one transaction
        cur.callproc("sp_record_grade", (stall_id, grade, b.get("demerit_points") or 0, b.get("awarded_on") or None))
        conn.commit()
    refresh([stall_id])
    return {"ok": True}


@bp.get("/stalls/<int:stall_id>/menu")
@admin_only
def stall_menu(stall_id: int):
    """A stall's menu plus every dish, for the menu editor."""
    return {"stall": stall_or_404(stall_id), "menu": fetch_all(sql.stall_menu, (stall_id,)),
            "dishes": fetch_all(sql.dishes_all)}


@bp.put("/stalls/<int:stall_id>/menu/<int:dish_id>")
@admin_only
def menu_put(stall_id: int, dish_id: int):
    """Add a dish to the menu or update its price/flags (upsert)."""
    stall_or_404(stall_id)
    b = body()
    execute(sql.stall_dish_upsert, (stall_id, dish_id, b.get("price"), 1 if b.get("is_signature") else 0,
                                    1 if b.get("is_available", True) else 0))
    refresh([stall_id])
    return {"ok": True}


@bp.delete("/stalls/<int:stall_id>/menu/<int:dish_id>")
@admin_only
def menu_delete(stall_id: int, dish_id: int):
    """Remove a dish from the menu; refused (1451) while a pre-order still uses it."""
    execute(sql.stall_dish_delete, (stall_id, dish_id))
    refresh([stall_id])
    return {"ok": True}


@bp.route("/stalls/<int:stall_id>/slots", methods=["GET", "POST"])
@role_required("admin", "stall_owner")
def stall_slots(stall_id: int):
    """List a stall's collection slots (GET) or add one (POST)."""
    stall_or_404(stall_id)
    if request.method == "GET":
        return {"slots": fetch_all(sql.stall_all_slots, (stall_id,))}
    b = body()
    try:
        opens, closes = sgt_naive(b.get("opens_at")), sgt_naive(b.get("closes_at"))
    except ValueError:
        raise ApiError("Enter valid opening and closing times.") from None
    # sp_add_slot locks the stall row and refuses an overlapping window (SIGNAL)
    with sql_conn() as conn, conn.cursor() as cur:
        cur.callproc("sp_add_slot", (stall_id, opens, closes, b.get("capacity"), 0))  # 0 = OUT param placeholder
        cur.execute(sql.out_slot_id)
        slot_id = cur.fetchone()["slot_id"]
        conn.commit()
    return {"slot_id": slot_id}


# ---- dishes ---------------------------------------------------------------------------------
@bp.route("/dishes", methods=["GET", "POST"])
@admin_only
def dishes():
    """List the dish catalogue (GET) or add a dish (POST)."""
    if request.method == "GET":
        return {"dishes": fetch_all(sql.dishes_all)}
    b = body()
    if not text(b, "name"):
        raise ApiError("A dish needs a name.")
    return {"dish_id": execute(sql.dish_insert, merged(DISH_FIELDS, b, {}))}


@bp.patch("/dishes/<int:dish_id>")
@admin_only
def dish_edit(dish_id: int):
    """Update a dish's name, romanised name or description."""
    dish = fetch_one(sql.dish, (dish_id,))
    if not dish:
        raise ApiError("Dish not found.", 404)
    execute(sql.dish_update, (*merged(DISH_FIELDS, body(), dish), dish_id))
    refresh([r["stall_id"] for r in fetch_all(sql.stalls_selling_dish, (dish_id,))])  # profiles list dish names
    return {"ok": True}


# ---- centres / closures ---------------------------------------------------------------------
@bp.get("/centres")
@admin_only
def centres():
    """Every centre with today's open or closed status."""
    return {"centres": fetch_all(sql.centres_today)}


@bp.route("/centres/<int:centre_id>/closures", methods=["GET", "POST"])
@admin_only
def closures(centre_id: int):
    """List a centre's cleaning closures (GET) or add one (POST)."""
    centre = fetch_one(sql.centre, (centre_id,))
    if not centre:
        raise ApiError("Hawker centre not found.", 404)
    if request.method == "GET":
        return {"centre": {"centre_id": centre["centre_id"], "name": centre["name"]},
                "closures": fetch_all(sql.centre_closures, (centre_id,))}
    b = body()
    # sp_add_closure locks the centre row and refuses an overlapping window (SIGNAL)
    with sql_conn() as conn, conn.cursor() as cur:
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
    """GET lists cross-store orphans, POST repairs them (hawkerhub/consistency.py)."""
    if request.method == "GET":
        return consistency.find_orphans()
    result = consistency.repair()
    return {"sql_cleared": result["sql_cleared"], "mongo_deleted": result["mongo_deleted"]}
