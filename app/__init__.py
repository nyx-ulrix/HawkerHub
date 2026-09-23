"""HawkerHub web application (Flask + Jinja2, server-rendered, no ORM).

Run:   python -m flask --app app run      or      python run.py
Env:   HH_SQL_* / HH_MONGO_* (see .env.example), HH_SECRET_KEY for the session cookie.

Routes
------
Public
  GET  /                              search (FULLTEXT, cuisine tree, grade, open today, near me) + centre list
  GET  /centres/<id>                  centre facts, today's status, closures, ranked stalls, GeoJSON feature
  GET  /stalls/<id>                   stall facts, menu, grade history, profile document, paginated review feed
  GET  /stalls/<id>/slots             future collection slots (v_slot_availability)
  GET  /search?q=                     MongoDB $text vs MariaDB FULLTEXT, with timings
  GET  /analytics                     hygiene-vs-sentiment (SQL + Mongo), leaderboards, rainfall by hour
  GET/POST /register /login, GET /logout
Member (login required)
  POST /stalls/<id>/review            create or edit own review (cross-store protocol, see app/reviews.py)
  POST /reviews/<oid>/reply           reply to a review or to any nested reply
  POST /reviews/<oid>/delete          delete own review (moderator/admin: any review)
  POST /stalls/<id>/favourite         toggle favourite
  POST /stalls/<id>/tag               tag the stall
  GET/POST /preorder/<slot_id>        choose dishes, CALL sp_book_preorder
  GET  /me/preorders                  my pre-orders; POST /me/preorders/<id>/cancel (sp_cancel_preorder)
Admin (role admin unless noted)
  GET  /admin/                        admin index
  GET  /admin/stalls, GET/POST /admin/stalls/new, GET/POST /admin/stalls/<id>/edit
  POST /admin/stalls/<id>/deactivate, POST /admin/stalls/<id>/grade (sp_record_grade)
  GET/POST /admin/stalls/<id>/menu    stall_dish price / availability / signature
  GET/POST /admin/stalls/<id>/slots   add collection slot via sp_add_slot (admin or stall_owner)
  GET/POST /admin/dishes              create / edit dishes
  GET  /admin/centres, GET/POST /admin/centres/<id>/closures   sp_add_closure
  GET/POST /admin/consistency         cross-store orphan report + repair (hawkerhub.consistency)
  POST /analytics/refresh             CALL sp_refresh_stall_scores

Security notes: every SQL statement is parameterised (%s); Jinja2 autoescaping is on
(Flask default for .html templates) and is the XSS mitigation for user-written
review bodies, titles and display names.
"""

from __future__ import annotations

import os
from functools import wraps

import pymysql
from flask import Flask, flash, redirect, request, session, url_for


def db_error(exc: Exception) -> str:
    """Readable message for the constraint / SIGNAL errors the schema raises."""
    code = exc.args[0] if exc.args else 0
    msg = exc.args[1] if len(exc.args) > 1 else str(exc)
    if code == 1644:  # SIGNAL SQLSTATE '45000' from a stored procedure = business rule
        return msg
    if code == 4025:
        return f"Rejected by a CHECK constraint: {msg}"
    if code == 1062:
        return "That record already exists (duplicate key)."
    if code == 1452:
        return "A referenced record does not exist (foreign key)."
    return f"Database error {code}: {msg}"


def flash_db_error(exc: Exception) -> None:
    flash(db_error(exc), "error")


def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if not session.get("user"):
            flash("Please log in first.", "error")
            return redirect(url_for("main.login", next=request.path))
        return view(*a, **kw)
    return wrapped


def role_required(*roles):
    def deco(view):
        @wraps(view)
        def wrapped(*a, **kw):
            user = session.get("user")
            if not user:
                return redirect(url_for("main.login", next=request.path))
            if user["role"] not in roles:
                flash("You do not have permission for that.", "error")
                return redirect(url_for("main.home"))
            return view(*a, **kw)
        return wrapped
    return deco


def create_app() -> Flask:
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("HH_SECRET_KEY", "dev")

    from app.routes import bp as main_bp
    from app.admin import bp as admin_bp
    app.register_blueprint(main_bp)
    app.register_blueprint(admin_bp)

    @app.context_processor
    def inject_user():
        return {"current_user": session.get("user")}

    @app.template_filter("dt")
    def fmt_dt(value, fmt="%Y-%m-%d %H:%M"):
        return value.strftime(fmt) if value else ""

    @app.errorhandler(pymysql.MySQLError)
    def on_db_error(exc):  # last resort for GET pages; POST handlers catch and flash themselves
        flash_db_error(exc)
        return redirect(url_for("main.home"))

    return app
