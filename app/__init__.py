"""HawkerHub JSON API (Flask, no ORM) + the built React app.

Where this file sits:
    browser -> React app (web/dist) -> Flask /api (this package) -> MariaDB (facts) + MongoDB (reviews)

This file builds the Flask application (`create_app`) and holds the pieces every endpoint shares:
the JSON encoder, the error handlers, and the login / role checks.

Run:   python -m flask --app app run      or      python run.py
Env:   HH_SQL_* / HH_MONGO_* (see .env.example), HH_SECRET_KEY for the session cookie.

Every endpoint lives under /api and is specified in docs/api.md: public + member endpoints in
app/routes.py, admin in app/admin.py. Every other GET path serves web/dist (the React build), with
index.html as the SPA fallback. All SQL is in sql/03_app_queries.sql (loaded by app/queries.py) and
is parameterised (%s); React escapes user-written text when it renders it.

Two ideas to hold on to:
  * A view never builds an error response itself. It raises ApiError (or lets a database error
    bubble up), and the handlers at the bottom of create_app() turn that into JSON.
  * Errors are always JSON `{"error": "..."}`: 400 for validation and database rule violations
    (SIGNAL message text, CHECK / duplicate / foreign key made readable), 401 not logged in,
    403 wrong role, 404 unknown. Never SQL, never a traceback.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps
from pathlib import Path

import pymysql
from bson import ObjectId
from flask import Flask, Response, abort, jsonify, send_from_directory, session
from flask.json.provider import DefaultJSONProvider
from werkzeug.exceptions import HTTPException

SGT = timezone(timedelta(hours=8))  # Singapore time, UTC+08:00, no daylight saving
DIST =Path(__file__).resolve().parent.parent / "web" / "dist"


class ApiError(Exception):
    """Raise anywhere in a view to answer {"error": message} with `status`."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


class JSONProvider(DefaultJSONProvider):
    """Teach Flask's JSON encoder the types our databases hand back.

    The standard json module cannot encode these, so without this class a view would crash:
      Decimal  (MariaDB DECIMAL, e.g. prices)   -> float
      date     (MariaDB DATE)                   -> "2026-09-21"
      datetime (MariaDB DATETIME, Mongo dates)  -> ISO text with its UTC offset
      ObjectId (MongoDB _id)                    -> 24-character hex string

    Naive datetimes (no time zone attached) come from MariaDB, whose sessions run in Singapore
    time (+08:00), so they are labelled +08:00. MongoDB datetimes are made UTC-aware before they
    get here (app.reviews.utc), so the browser always receives an unambiguous instant.
    """
    sort_keys = False  # keep keys in the order the view wrote them, which reads better in the browser

    @staticmethod
    def default(o):
        # Called only for objects the standard encoder does not understand.
        # datetime is checked before date because a datetime is also a date.
        if isinstance(o, Decimal):
            return float(o)
        if isinstance(o, datetime):
            return (o if o.tzinfo else o.replace(tzinfo=SGT)).isoformat()
        if isinstance(o, date):
            return o.isoformat()
        if isinstance(o, ObjectId):
            return str(o)
        return DefaultJSONProvider.default(o)


def db_error(exc: Exception) -> tuple[str, int]:
    """Readable message + status for a PyMySQL error: business rules and constraints are 400.

    PyMySQL errors carry (MariaDB error number, message). The number tells us what went wrong, so
    we map the ones a user can cause to a friendly 400 and treat anything else as a server fault
    (500). The raw SQL message is never sent, except for SIGNAL, whose text we wrote ourselves.
    """
    code = exc.args[0] if exc.args else 0
    msg = str(exc.args[1]) if len(exc.args) > 1 else ""
    if code == 1644:  # SIGNAL SQLSTATE '45000' from a stored procedure = business rule, text is for users
        return msg, 400
    if code == 4025:  # "CHECK constraint 'ck_item_quantity' failed for `hawkerhub`.`preorder_item`"
        # Pull the constraint name out of the quotes and turn "ck_item_quantity" into "item quantity".
        m = re.search(r"'(\w+)'", msg)
        name = m.group(1) if m else "a CHECK constraint"
        readable = re.sub(r"^ck_", "", name).replace("_", " ")
        return f"Rejected by a CHECK constraint: {readable} ({name}).", 400
    if code == 1062:  # a UNIQUE or PRIMARY KEY would be repeated
        return "That record already exists (duplicate key).", 400
    if code in (1451, 1452):  # 1452: child points at a missing parent; 1451: parent still has children
        return ("A referenced record does not exist (foreign key)." if code == 1452
                else "Other records still depend on this one (foreign key)."), 400
    if code == 1048:  # NULL written to a NOT NULL column
        return "A required field is missing.", 400
    if code in (1264, 1265, 1292, 1366, 1406):  # strict mode: out of range, truncated, bad date/number, too long
        return "A value is out of range or in the wrong format.", 400
    return f"Database error {code}.", 500


def current_user() -> dict | None:
    """The logged-in user stored in the signed session cookie, or None for a visitor.

    The dict holds user_id, email, display_name and role (set by routes._session_user at login).
    """
    return session.get("user")


def login_required(view):
    """Decorator: answer 401 unless someone is logged in."""
    @wraps(view)
    def wrapped(*a, **kw):
        if not current_user():
            raise ApiError("Please log in first.", 401)
        return view(*a, **kw)
    return wrapped


def role_required(*roles):
    """Decorator: 401 if not logged in, 403 if the user's role is not one of `roles`.

    Example: @role_required("admin", "stall_owner"). The role comes from the app_user table.
    """
    def deco(view):
        @wraps(view)
        def wrapped(*a, **kw):
            user = current_user()
            if not user:
                raise ApiError("Please log in first.", 401)
            if user["role"] not in roles:
                raise ApiError("You do not have permission for that.", 403)
            return view(*a, **kw)
        return wrapped
    return deco


def create_app() -> Flask:
    """Build the Flask app: JSON encoder, session cookie, the two blueprints, SPA serving, errors."""
    # static_folder=None: Flask's own /static route is switched off; spa() below serves web/dist.
    app = Flask(__name__, static_folder=None)
    app.json = JSONProvider(app)
    # The session cookie is signed with SECRET_KEY, so a user cannot edit their own role in it.
    # HTTPONLY hides it from JavaScript; SAMESITE=Lax stops other sites from sending it on POSTs.
    app.config.update(SECRET_KEY=os.environ.get("HH_SECRET_KEY", "dev"),
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

    # Imported here, not at the top, because those modules import names from this file.
    from app.admin import bp as admin_bp
    from app.routes import bp as api_bp
    app.register_blueprint(api_bp)
    app.register_blueprint(admin_bp)

    # Any /api path that no blueprint matched is a JSON 404. Without this, the catch-all spa()
    # route below would answer a mistyped API call with the React index.html page.
    @app.route("/api", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    @app.route("/api/<path:_>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def api_not_found(_=None):
        abort(404)

    # SPA fallback: the React app does its own routing in the browser (e.g. /stalls/42). A real file
    # in web/dist (a script, a stylesheet, an image) is sent as is; any other path gets index.html,
    # and React then reads the URL and shows the right page. Refreshing on a deep link therefore works.
    @app.get("/", defaults={"path": ""})
    @app.get("/<path:path>")
    def spa(path: str):
        if not DIST.is_dir():
            return Response("The React app is not built yet: run `npm --prefix web run build` "
                            "(or `python run.py build`). The JSON API is under /api.\n",
                            503, mimetype="text/plain")
        if path and (DIST / path).is_file():
            # send_from_directory refuses paths that climb out of DIST (e.g. "../.env").
            return send_from_directory(DIST, path)
        return send_from_directory(DIST, "index.html")

    # Error handlers: Flask picks the most specific one for the exception raised in a view.
    @app.errorhandler(ApiError)
    def on_api_error(exc: ApiError):
        return jsonify(error=exc.message), exc.status

    @app.errorhandler(pymysql.MySQLError)
    def on_db_error(exc):
        # Stored procedures SIGNAL on a broken business rule; constraints reject bad data. Both
        # arrive here and become a readable 400. Only unexpected codes are logged as server errors.
        msg, status = db_error(exc)
        if status == 500:
            app.logger.exception("database error")
        return jsonify(error=msg), status

    @app.errorhandler(HTTPException)
    def on_http_error(exc: HTTPException):
        # Flask's own errors (404, 405 wrong method, ...) as JSON instead of an HTML page.
        return jsonify(error=exc.description if exc.code != 404 else "Not found."), exc.code

    @app.errorhandler(Exception)
    def on_unexpected(exc):
        # Last resort: log the traceback on the server, show the user only a generic message.
        app.logger.exception("unhandled error")
        return jsonify(error="Something went wrong on the server."), 500

    return app
