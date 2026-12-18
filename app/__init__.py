"""HawkerHub JSON API (Flask, no ORM) plus the built React app in web/dist.

Shared pieces: create_app, the JSON encoder, error handlers and the login / role checks.

Error mapping: most input rules live in the databases, not in Python (CHECK, UNIQUE and FOREIGN KEY
constraints, SIGNALs in stored procedures, MongoDB's $jsonSchema validators). A view simply runs the write
and lets the database refuse it. The error handlers in create_app() then turn each refusal into a JSON
{"error": "..."} with a plain-English sentence and the right status: 400 for something the user can fix,
503 when a database is busy or down (try again later), 500 for a real fault (logged with its traceback).
So a rule is written once, in the schema, and still gives a friendly message.

Sessions: Flask's signed cookie session holds the logged-in user's public fields. There is no server-side
session table; the signature (SECRET_KEY) stops a client from editing the cookie to change role or id.
"""

from __future__ import annotations

import os
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from functools import wraps
from pathlib import Path

import pymysql
from bson import ObjectId
from flask import Flask, Response, abort, g, jsonify, request, send_from_directory, session
from flask.json.provider import DefaultJSONProvider
from pymongo import errors as mongo_errors
from werkzeug.exceptions import HTTPException

SGT = timezone(timedelta(hours=8))  # Singapore time, UTC+08:00, no daylight saving
DIST = Path(__file__).resolve().parent.parent / "web" / "dist"


class ApiError(Exception):
    """Raise in a view to answer {"error": message} with `status`."""

    def __init__(self, message: str, status: int = 400):
        """Keep the plain-English message and the HTTP status to send back."""
        super().__init__(message)
        self.message, self.status = message, status


class JSONProvider(DefaultJSONProvider):
    """Encode Decimal, date, datetime and ObjectId, which the standard encoder cannot."""
    sort_keys = False  # keep keys in the order the view wrote them

    @staticmethod
    def default(o):
        """Turn MariaDB and MongoDB values (Decimal, dates, ObjectId) into JSON-friendly ones."""
        if isinstance(o, Decimal):
            return float(o)
        # datetime before date, because a datetime is also a date
        if isinstance(o, datetime):
            # naive datetimes come from MariaDB, whose sessions run in +08:00
            return (o if o.tzinfo else o.replace(tzinfo=SGT)).isoformat()
        if isinstance(o, date):
            return o.isoformat()
        if isinstance(o, ObjectId):
            return str(o)
        return DefaultJSONProvider.default(o)


# Plain-English text for each rule a user can break (CHECK and UNIQUE constraints in sql/01_schema.sql).
# Keyed by constraint name, which is why every constraint in the schema is named: MariaDB puts the name in
# its error message and db_error() pulls it out. A constraint not listed here falls back to a generic sentence.
RULES = {
    "ck_closure_bounded": "The closure must end after it starts.",
    "ck_closure_reason": "Choose a valid closure reason.",
    "ck_stall_grade": "The hygiene grade must be A, B, C or D.",
    "ck_grade_hist_grade": "The hygiene grade must be A, B, C or D.",
    "ck_stall_demerits": "Demerit points must be between 0 and 24.",
    "ck_grade_hist_demerits": "Demerit points must be between 0 and 24.",
    "ck_stall_rental": "The monthly rental can't be negative.",
    "ck_stall_trade_type": "Choose a valid trade type.",
    "ck_stall_dish_price": "The price must be more than $0 and less than $1,000.",
    "ck_user_email_shape": "That doesn't look like an email address.",
    "ck_user_postal": "A postal code must be 6 digits.",
    "ck_user_hash_not_plain": "The password could not be saved safely.",
    "ck_rating_score": "The rating must be between 1 and 5 stars.",
    "ck_slot_capacity": "A collection slot needs room for at least one order.",
    "ck_slot_booked": "That collection slot is full.",
    "ck_slot_bounded": "The collection slot must close after it opens.",
    "ck_item_quantity": "Each dish quantity must be at least 1.",
    "uq_stall_unit_in_centre": "Another stall in this centre already uses that unit number.",
    "uq_dish_name": "A dish with that name already exists.",
    "uq_grade_hist_event": "This stall already has a grade recorded on that date.",
    "uq_user_display_name": "That display name is taken.",
}
OFFLINE = ("Can't reach the database. It isn't running right now — start HawkerHub with start.bat "
           "(or python run.py) and try again.")


def db_error(exc: Exception) -> tuple[str, int]:
    """Readable message + status for a PyMySQL error; user-caused errors are 400.

    PyMySQL errors carry (MariaDB error number, message). The number decides the kind of failure; for
    CHECK and UNIQUE failures the constraint name in the message picks the sentence from RULES.
    """
    code = exc.args[0] if exc.args else 0
    msg = str(exc.args[1]) if len(exc.args) > 1 else ""
    rule = re.search(r"'(?:\w+\.)?((?:ck|uq)_\w+)'", msg)  # the constraint MariaDB names in its message
    if code == 1644:  # SIGNAL from a stored procedure: our own text, safe to show
        return msg, 400
    if code == 4025:  # CHECK failed
        return RULES.get(rule.group(1) if rule else "", "One of the values isn't allowed. Check the form and try again."), 400
    if code == 1062:  # duplicate UNIQUE / PRIMARY KEY
        return RULES.get(rule.group(1) if rule else "", "That already exists."), 400
    # 1452 / 1451 are the two sides of a foreign key: inserting a child whose parent is missing, and
    # deleting a parent that children still reference (ON DELETE RESTRICT, e.g. a dish on a pre-order).
    if code == 1452:  # points at a row that doesn't exist
        return "Something this refers to doesn't exist any more. Reload the page and try again.", 400
    if code == 1451:  # still used by other rows
        return "This is still in use (for example on a pre-order), so it can't be removed.", 400
    if code in (1213, 1205):  # deadlock / lock wait timeout: InnoDB rolled the statement back, a retry is safe
        return "The database was busy with another request. Please try again.", 503
    if code == 1048:  # NULL in a NOT NULL column
        return "A required field is missing.", 400
    if code in (1264, 1265, 1292, 1366, 1406):  # strict mode: out of range, truncated, bad format, too long
        return "A value is too long, out of range or in the wrong format.", 400
    if code in (2002, 2003, 2006, 2013):  # server down, refused, gone away, lost connection
        return OFFLINE, 503
    return "The database couldn't complete that request. Please try again.", 500


# The public demo accounts made by etl/load.py, one per role. "Try the demo" signs in as them without a
# password, so they are read-only: demo_read_only() in create_app refuses every write they send.
DEMO_ACCOUNTS = {"member": "demo@hawkerhub.sg", "moderator": "moderator@hawkerhub.sg", "admin": "admin@hawkerhub.sg"}


def start_local_databases() -> None:
    """Start the local MariaDB and MongoDB if scripts/localdb.py installed them and they are not running."""
    if os.name != "nt" or not (DIST.parent.parent / ".localdb" / "mariadb").exists():
        return  # no local instances: HH_* settings point at servers someone else runs
    from scripts import localdb
    if not all(localdb.listening(port) for port, _ in localdb.SERVERS):
        localdb.start()


def current_user() -> dict | None:
    """The logged-in user from the session cookie, or None.

    The result of the check is remembered in flask.g, which lives for one request, so a view that calls
    this several times (decorator, then view body) costs one primary-key lookup, not several.

    Checked against app_user once per request: after a data reload the cookie can name an account
    that no longer exists, and every write would then fail its foreign key. Such a session is dropped.
    """
    user = session.get("user")
    if user and not g.get("user_checked"):
        g.user_checked = True
        from app import queries
        from hawkerhub.db import sql_conn
        with sql_conn() as conn, conn.cursor() as cur:
            cur.execute(queries.user_exists, (user["user_id"],))
            if not cur.fetchone():
                session.pop("user", None)
                user = None
    return user


def login_required(view):
    """Decorator: 401 unless someone is logged in."""
    @wraps(view)
    def wrapped(*a, **kw):
        """401 if nobody is logged in, else run the view."""
        if not current_user():
            raise ApiError("Please log in first.", 401)
        return view(*a, **kw)
    return wrapped


def role_required(*roles):
    """Decorator: 401 if not logged in, 403 if the user's role is not in `roles`.

    401 means "log in first" (the frontend shows a log-in link); 403 means "you are logged in but this is
    not for your role". The role comes from the signed session, set at login from app_user.role.
    """
    def deco(view):
        """Wrap a view so only the given roles can call it."""
        @wraps(view)
        def wrapped(*a, **kw):
            """401 if nobody is logged in, 403 if the role isn't allowed, else run the view."""
            user = current_user()
            if not user:
                raise ApiError("Please log in first.", 401)
            if user["role"] not in roles:
                raise ApiError("You do not have permission for that.", 403)
            return view(*a, **kw)
        return wrapped
    return deco


def create_app() -> Flask:
    """Build the Flask app: config, JSON encoder, blueprints, error handlers and the React files."""
    # The application factory pattern: run.py, the tests and a WSGI server each call create_app() to get
    # their own configured app, instead of sharing one app object created at import time.
    start_local_databases()  # e.g. after a restart, or when Flask is started on its own
    app = Flask(__name__, static_folder=None)  # spa() below serves web/dist
    app.json = JSONProvider(app)
    # signed cookie, hidden from JavaScript, not sent on cross-site POSTs
    # without HH_SECRET_KEY a random key is used, so a default can't be used to forge a session
    # (logins then last until the server restarts)
    app.config.update(SECRET_KEY=os.environ.get("HH_SECRET_KEY") or secrets.token_hex(32),
                      SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

    # imported here because those modules import from this file
    from app.admin import bp as admin_bp
    from app.routes import bp as api_bp
    app.register_blueprint(api_bp)
    app.register_blueprint(admin_bp)

    # One guard for every route: a demo session may read and sign in/out, but any other write is refused,
    # so the shared demo data stays as loaded. Checked by email from the signed session cookie.
    @app.before_request
    def demo_read_only():
        """403 DEMO_READ_ONLY for a write from a demo account."""
        user = session.get("user")
        if (user and user.get("email") in DEMO_ACCOUNTS.values() and request.method not in ("GET", "HEAD", "OPTIONS")
                and request.path.startswith("/api/") and not request.path.startswith("/api/auth/")):
            return jsonify(error="Demo account: changes are only kept in this tab.", code="DEMO_READ_ONLY"), 403
        return None

    # unknown /api paths are a JSON 404, not the React page
    @app.route("/api", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    @app.route("/api/<path:_>", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def api_not_found(_=None):
        """Unknown /api paths answer a JSON 404, not the React page."""
        abort(404)

    # real files in web/dist are sent as is; any other path gets index.html (React routes it)
    @app.get("/", defaults={"path": ""})
    @app.get("/<path:path>")
    def spa(path: str):
        """Serve the built React app; client-side routes fall back to index.html."""
        if not DIST.is_dir():
            return Response("The React app is not built yet: run `npm --prefix web run build` "
                            "(or `python run.py build`). The JSON API is under /api.\n",
                            503, mimetype="text/plain")
        if path and (DIST / path).is_file():
            return send_from_directory(DIST, path)  # refuses paths that climb out of DIST
        return send_from_directory(DIST, "index.html")

    # Error handlers. Flask picks the handler of the most specific exception class, so the order below does
    # not matter: DuplicateKeyError (a subclass of WriteError) gets its own handler, and the Exception
    # handler only sees what nothing else matched. Every handler answers JSON, so the React client can always
    # read an {"error": ...} body and never has to parse an HTML error page.
    @app.errorhandler(ApiError)
    def on_api_error(exc: ApiError):
        """Send an ApiError back as {error: message} with its status."""
        return jsonify(error=exc.message), exc.status

    @app.errorhandler(pymysql.MySQLError)
    def on_db_error(exc):
        """Turn a MariaDB error into a plain sentence (see db_error)."""
        msg, status = db_error(exc)
        if status == 500:
            app.logger.exception("database error")
        return jsonify(error=msg), status

    @app.errorhandler(mongo_errors.ConnectionFailure)  # MongoDB down or unreachable
    def on_mongo_offline(exc):
        """MongoDB is down: answer 503 with the offline message."""
        app.logger.warning("MongoDB unreachable: %s", exc)
        return jsonify(error=OFFLINE), 503

    @app.errorhandler(mongo_errors.DuplicateKeyError)
    def on_mongo_duplicate(exc):
        """The unique (user, stall) index rejected a second review.

        That is the partial unique index uq_user_stall_user_source on reviews, the MongoDB twin of
        uq_rating_user_stall in MariaDB.
        """
        return jsonify(error="You have already reviewed this stall."), 400

    @app.errorhandler(mongo_errors.WriteError)  # 121 = the collection's $jsonSchema validator said no
    def on_mongo_write(exc):
        """Explain a write the reviews validator rejected; log anything else."""
        if exc.code == 121:
            return jsonify(error="The review is missing something or has a value that isn't allowed."), 400
        app.logger.exception("MongoDB write error")
        return jsonify(error="The review couldn't be saved. Please try again."), 500

    @app.errorhandler(HTTPException)
    def on_http_error(exc: HTTPException):
        """Send Flask's HTTP errors (404, 405, ...) as JSON."""
        return jsonify(error=exc.description if exc.code != 404 else "That page or item doesn't exist."), exc.code

    @app.errorhandler(Exception)
    def on_unexpected(exc):
        """Last resort: log the traceback, show the user a generic sentence."""
        app.logger.exception("unhandled error")  # traceback stays on the server
        return jsonify(error="Something went wrong on the server."), 500

    return app
