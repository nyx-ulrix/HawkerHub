"""Admin CRUD: stalls, grades, dishes, menus, slots, closures, cross-store consistency."""

from __future__ import annotations

from datetime import datetime

import pymysql
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from app import flash_db_error, queries, role_required
from app.routes import fetch_all, fetch_one
from hawkerhub import consistency
from hawkerhub.db import sql_conn

bp = Blueprint("admin", __name__, url_prefix="/admin")
TRADE_TYPES = ("cooked_food", "market_produce", "lock_up", "other")


def run(sql: str, params=()) -> bool:
    """Execute one write; flash a readable message on constraint errors. Returns success."""
    with sql_conn() as conn, conn.cursor() as cur:
        try:
            cur.execute(sql, params)
            conn.commit()
            return True
        except pymysql.MySQLError as exc:
            flash_db_error(exc)
            return False


def stall_form_values():
    f = request.form
    return (f.get("centre_id", type=int), f.get("cuisine_id", type=int) or None, f.get("unit_number", "").strip(),
            f.get("name", "").strip(), f.get("trade_type") or None, f.get("monthly_rental", type=float),
            1 if f.get("is_active") else 0)


@bp.get("/")
@role_required("admin", "stall_owner")
def index():
    return render_template("admin/index.html")


# ---- stalls ---------------------------------------------------------------------------------
@bp.get("/stalls")
@role_required("admin")
def stalls():
    q = request.args.get("q", "").strip()
    return render_template("admin/stalls.html", stalls=fetch_all(queries.ADMIN_STALLS, (f"%{q}%",)), q=q)


@bp.route("/stalls/new", methods=["GET", "POST"])
@role_required("admin")
def stall_new():
    if request.method == "POST" and run(queries.STALL_INSERT, stall_form_values()):
        flash("Stall created.", "ok")
        return redirect(url_for("admin.stalls"))
    return render_template("admin/stall_form.html", stall=None, centres=fetch_all(queries.CENTRES_ALL),
                           cuisines=fetch_all(queries.CUISINE_TREE), trade_types=TRADE_TYPES)


@bp.route("/stalls/<int:stall_id>/edit", methods=["GET", "POST"])
@role_required("admin")
def stall_edit(stall_id: int):
    stall = fetch_one(queries.ADMIN_STALL, (stall_id,))
    if not stall:
        abort(404)
    if request.method == "POST" and run(queries.STALL_UPDATE, (*stall_form_values(), stall_id)):
        flash("Stall updated.", "ok")
        return redirect(url_for("admin.stall_edit", stall_id=stall_id))
    return render_template("admin/stall_form.html", stall=stall, centres=fetch_all(queries.CENTRES_ALL),
                           cuisines=fetch_all(queries.CUISINE_TREE), trade_types=TRADE_TYPES,
                           grades=fetch_all(queries.STALL_GRADES, (stall_id,)))


@bp.post("/stalls/<int:stall_id>/deactivate")
@role_required("admin")
def stall_deactivate(stall_id: int):
    if run(queries.STALL_DEACTIVATE, (stall_id,)):
        flash("Stall deactivated.", "ok")
    return redirect(url_for("admin.stalls"))


@bp.post("/stalls/<int:stall_id>/grade")
@role_required("admin")
def stall_grade(stall_id: int):
    f = request.form
    with sql_conn() as conn, conn.cursor() as cur:
        try:
            cur.callproc("sp_record_grade", (stall_id, f.get("grade", "").upper(), f.get("demerits", 0, type=int), f.get("awarded_on")))
            conn.commit()
            flash("Grade recorded (stall row + history row).", "ok")
        except pymysql.MySQLError as exc:
            flash_db_error(exc)
    return redirect(url_for("admin.stall_edit", stall_id=stall_id))


@bp.route("/stalls/<int:stall_id>/menu", methods=["GET", "POST"])
@role_required("admin")
def stall_menu(stall_id: int):
    stall = fetch_one(queries.ADMIN_STALL, (stall_id,))
    if not stall:
        abort(404)
    if request.method == "POST":
        f = request.form
        dish_id = f.get("dish_id", type=int)
        if f.get("action") == "remove":
            ok = run(queries.STALL_DISH_DELETE, (stall_id, dish_id))
        else:
            ok = run(queries.STALL_DISH_UPSERT, (stall_id, dish_id, f.get("price", type=float),
                                                 1 if f.get("is_signature") else 0, 1 if f.get("is_available") else 0))
        if ok:
            flash("Menu updated.", "ok")
        return redirect(url_for("admin.stall_menu", stall_id=stall_id))
    return render_template("admin/menu.html", stall=stall, menu=fetch_all(queries.STALL_MENU, (stall_id,)),
                           dishes=fetch_all(queries.DISHES_ALL))


@bp.route("/stalls/<int:stall_id>/slots", methods=["GET", "POST"])
@role_required("admin", "stall_owner")
def stall_slots(stall_id: int):
    stall = fetch_one(queries.ADMIN_STALL, (stall_id,))
    if not stall:
        abort(404)
    if request.method == "POST":
        f = request.form
        with sql_conn() as conn, conn.cursor() as cur:
            try:
                opens = datetime.fromisoformat(f.get("opens_at", ""))
                closes = datetime.fromisoformat(f.get("closes_at", ""))
                cur.callproc("sp_add_slot", (stall_id, opens, closes, f.get("capacity", type=int), 0))
                cur.execute("SELECT @_sp_add_slot_4 AS slot_id")
                conn.commit()
                flash(f"Slot #{cur.fetchone()['slot_id']} added.", "ok")
            except ValueError:
                flash("Enter valid opening and closing times.", "error")
            except pymysql.MySQLError as exc:
                flash_db_error(exc)
        return redirect(url_for("admin.stall_slots", stall_id=stall_id))
    return render_template("admin/slots.html", stall=stall, slots=fetch_all(queries.STALL_ALL_SLOTS, (stall_id,)))


# ---- dishes ---------------------------------------------------------------------------------
@bp.route("/dishes", methods=["GET", "POST"])
@role_required("admin")
def dishes():
    if request.method == "POST":
        f = request.form
        vals = (f.get("name", "").strip(), f.get("romanised_name", "").strip() or None, f.get("description", "").strip() or None)
        dish_id = f.get("dish_id", type=int)
        if run(queries.DISH_UPDATE, (*vals, dish_id)) if dish_id else run(queries.DISH_INSERT, vals):
            flash("Dish saved.", "ok")
        return redirect(url_for("admin.dishes"))
    return render_template("admin/dishes.html", dishes=fetch_all(queries.DISHES_ALL))


# ---- centres / closures ---------------------------------------------------------------------
@bp.get("/centres")
@role_required("admin")
def centres():
    return render_template("admin/centres.html", centres=fetch_all(queries.CENTRES_TODAY))


@bp.route("/centres/<int:centre_id>/closures", methods=["GET", "POST"])
@role_required("admin")
def closures(centre_id: int):
    centre = fetch_one(queries.CENTRE, (centre_id,))
    if not centre:
        abort(404)
    if request.method == "POST":
        f = request.form
        with sql_conn() as conn, conn.cursor() as cur:
            try:
                cur.callproc("sp_add_closure", (centre_id, f.get("starts_on"), f.get("ends_on"), f.get("reason", "cleaning"),
                                                f.get("remarks", "").strip() or None, 0))
                cur.execute("SELECT @_sp_add_closure_5 AS closure_id")
                conn.commit()
                flash(f"Closure #{cur.fetchone()['closure_id']} added.", "ok")
            except pymysql.MySQLError as exc:
                flash_db_error(exc)
        return redirect(url_for("admin.closures", centre_id=centre_id))
    return render_template("admin/closures.html", centre=centre, closures=fetch_all(queries.CENTRE_CLOSURES, (centre_id,)))


# ---- consistency ----------------------------------------------------------------------------
@bp.route("/consistency", methods=["GET", "POST"])
@role_required("admin")
def consistency_page():
    if request.method == "POST":
        result = consistency.repair()
        flash(f"Repaired: {result['mongo_deleted']} orphan documents deleted, {result['sql_cleared']} review_doc_id pointers cleared.", "ok")
        return redirect(url_for("admin.consistency_page"))
    return render_template("admin/consistency.html", report=consistency.find_orphans())
