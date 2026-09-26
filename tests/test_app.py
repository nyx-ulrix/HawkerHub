"""The JSON API end to end, through Flask's test client (no server needed).

Every public GET endpoint answers 200 with the keys docs/api.md promises and no coordinates;
unknown things are 404; session login / logout / register; the member write paths (review
create -> edit -> reply -> nested reply -> delete across MariaDB and MongoDB, favourite, tag,
pre-order book / cancel); the admin write paths (stall, grade, menu, slot, dish, closure,
consistency, leaderboard refresh). Everything created is deleted again in a finally block.

    python tests/test_app.py

What it proves: every API route behaves as docs/api.md describes, including error answers, login
and role checks, and that writes reach both databases together. Each write test registers an
"undo" step as it goes; the undo steps run in reverse order in `finally`, so the database is left
as it was even if a check fails half-way.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app as app_pkg  # noqa: E402
from app import create_app  # noqa: E402
from hawkerhub import profiles  # noqa: E402
from hawkerhub.db import mongo_db, sql_conn  # noqa: E402

DEMO_ID = "11111111-1111-4111-8111-111111111111"   # the fixed demo member created by etl/load.py
PW = "hawker123"
# Public answers must never contain raw coordinates; any of these keys in a response fails the test.
COORD_KEYS = {"latitude", "longitude", "lat", "lon", "geom", "geometry", "coordinates", "location"}
TAG = uuid.uuid4().hex[:8]


def one(query: str, params=()) -> dict | None:
    """Run a SQL query directly and return the first row (to check what the API really stored)."""
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchone()


def run(query: str, params=()) -> None:
    """Run and commit one SQL statement directly (used by the cleanup steps)."""
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(query, params)
        conn.commit()


def keys_anywhere(value) -> set[str]:
    """Every dict key at any depth of a JSON value, used to look for leaked coordinate fields."""
    if isinstance(value, dict):
        return set(value) | set().union(*(keys_anywhere(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(*(keys_anywhere(v) for v in value)) if value else set()
    return set()


def get(c, url: str, status: int = 200, keys: tuple = ()) -> dict:
    """GET url, assert the status code and that the listed top-level keys are present; return the JSON."""
    r = c.get(url)
    assert r.status_code == status, (url, r.status_code, r.get_data(as_text=True)[:300])
    j = r.get_json()
    missing = set(keys) - set(j)
    assert not missing, (url, "missing keys", missing)
    return j


def call(c, method: str, url: str, json=None, status: int = 200) -> dict:
    """Send any method with a JSON body, assert the status code and return the JSON answer."""
    r = c.open(url, method=method, json=json)
    assert r.status_code == status, (method, url, r.status_code, r.get_data(as_text=True)[:300])
    return r.get_json()


def login(c, email: str) -> dict:
    """Log the test client in as a seed account (the session cookie is kept by the client)."""
    return call(c, "POST", "/api/auth/login", {"email": email, "password": PW})["user"]


def public_checks(c, sid: int, cid: int, slot_id: int) -> None:
    """Read-only endpoints: status codes, documented keys, no coordinates, ranking, 404/400 errors."""
    card = ("stall_id", "stall_name", "unit_number", "centre_id", "centre_name", "cuisine_name", "hygiene_grade",
            "raw_mean", "review_count", "cheapest_dish", "centre_open_today", "photo")
    endpoints = [
        ("/api/me", ("user",)),
        ("/api/meta", ("cuisines", "tags", "totals")),
        ("/api/centres", ("centres",)),
        ("/api/stalls", ("results", "sort")),
        ("/api/stalls?q=laksa", ("results", "sort")),
        ("/api/stalls?q=chicken+rice&sort=price", ("results", "sort")),
        ("/api/stalls?cuisine=1&grade=A&open=1&sort=grade", ("results", "sort")),
        ("/api/nearby?address=069184&radius=1000", ("origin", "radius", "results")),
        ("/api/nearby?lat=1.28036&lon=103.84479&radius=500", ("origin", "radius", "results")),
        ("/api/search?q=laksa", ("stalls", "dishes", "reviews")),
        (f"/api/centres/{cid}", ("centre", "status", "photos", "closures", "stalls", "sort")),
        (f"/api/centres/{cid}?sort=reviews", ("centre", "status", "photos", "closures", "stalls", "sort")),
        (f"/api/stalls/{sid}", ("stall", "photos", "menu", "top_dishes", "hours", "today", "open_now", "grades",
                                "is_favourite", "my_review")),
        (f"/api/stalls/{sid}/reviews?page=1", ("reviews", "page", "pages", "total")),
        (f"/api/stalls/{sid}/slots", ("stall", "slots")),
        (f"/api/slots/{slot_id}", ("slot", "menu")),
        ("/api/insights/hygiene", ("rows",)),
        ("/api/insights/top", ("refreshed_at", "rows")),
        ("/api/insights/centres", ("rows",)),
        ("/api/insights/weather", ("day", "rows")),
    ]
    for url, keys in endpoints:
        j = get(c, url, 200, keys)
        leaked = keys_anywhere(j) & COORD_KEYS
        assert not leaked, (url, "coordinates in response", leaked)
    print(f"PASS {len(endpoints)} public endpoints: 200, documented keys, no coordinates")

    j = get(c, "/api/stalls?q=laksa")
    assert j["results"] and "laksa" in j["results"][0]["stall_name"].lower(), "name matches must come first"
    assert set(j["results"][0]) == set(card), set(j["results"][0]) ^ set(card)
    assert len(get(c, "/api/stalls")["results"]) == 50, "empty search browses the top 50"
    j = get(c, "/api/nearby?address=069184&radius=1000")
    assert j["origin"] == {"label": "069184"} and j["results"] and "metres" in j["results"][0]
    j = get(c, f"/api/centres/{cid}")
    assert j["stalls"] and j["stalls"][0]["rank_in_centre"] == 1 and isinstance(j["centre"]["is_sheltered"], bool)
    print("PASS search ranks name matches first, near-me resolves a postal code, centre stalls are ranked")

    for url in ("/api/stalls/99999999", "/api/centres/99999999", "/api/slots/99999999", "/api/nope",
                "/api/stalls/99999999/reviews", "/api/stalls/99999999/slots"):
        assert "error" in get(c, url, 404), url
    assert c.post("/api/does/not/exist").status_code == 404
    j = get(c, "/api/nearby?address=zzqqxxnowhere", 400)
    assert j["error"].startswith("Could not find 'zzqqxxnowhere'"), j
    get(c, "/api/nearby?address=069184&radius=7", 400)
    print("PASS unknown ids and paths are 404 JSON, bad near-me input is 400 JSON")

    real = app_pkg.DIST
    try:
        app_pkg.DIST = Path(__file__).parent / "no-such-dist"
        r = c.get("/centres/1")
        assert r.status_code == 503 and b"npm --prefix web run build" in r.data, r.status_code
    finally:
        app_pkg.DIST = real
    if real.is_dir():
        r = c.get("/some/client/route")
        assert r.status_code == 200 and b"<html" in r.data.lower()
    print("PASS non-/api paths: 503 build hint without web/dist, SPA index.html fallback with it")


def auth_checks(c, cleanup: list) -> None:
    """Login, logout, /api/me and registration, including the bcrypt check on the stored password."""
    assert get(c, "/api/me")["user"] is None
    j = call(c, "POST", "/api/auth/login", {"email": "demo@hawkerhub.sg", "password": "wrong"}, 400)
    assert j["error"] == "Wrong email or password.", j
    user = login(c, "demo@hawkerhub.sg")
    assert user == {"user_id": DEMO_ID, "email": "demo@hawkerhub.sg", "display_name": user["display_name"], "role": "member"}
    assert get(c, "/api/me")["user"]["user_id"] == DEMO_ID
    assert call(c, "POST", "/api/auth/logout") == {"ok": True}
    assert get(c, "/api/me")["user"] is None
    print("PASS login (wrong password 400, right password sets the session), /api/me, logout")

    email = f"apitest-{TAG}@example.com"
    cleanup.append(("throwaway user", lambda: run("DELETE FROM app_user WHERE email = %s", (email,))))
    body = {"email": email, "display_name": f"apitest{TAG}", "password": "secret123"}
    call(c, "POST", "/api/auth/register", {**body, "password": "123"}, 400)
    user = call(c, "POST", "/api/auth/register", body)["user"]
    assert user["email"] == email and user["role"] == "member" and get(c, "/api/me")["user"] == user
    j = call(c, "POST", "/api/auth/register", {**body, "display_name": f"apitest{TAG}b"}, 400)
    assert "already registered" in j["error"], j
    row = one("SELECT password_hash FROM app_user WHERE email = %s", (email,))
    assert row["password_hash"].startswith("$2"), "password must be stored as a bcrypt hash"
    call(c, "POST", "/api/auth/logout")
    print("PASS register: short password 400, account created and logged in, duplicate email 400")


def review_checks(c, sid: int, cleanup: list) -> None:
    """A review's whole life: create, edit, reply, nested reply, delete, checked in both databases.

    Proves the two-way link: the rating row stores the document id and the document stores the
    rating id, and a delete removes both.
    """
    from bson import ObjectId

    login(c, "demo@hawkerhub.sg")
    dish = one("SELECT d.name FROM stall_dish sd JOIN dish d ON d.dish_id = sd.dish_id WHERE sd.stall_id = %s LIMIT 1", (sid,))
    call(c, "POST", f"/api/stalls/{sid}/review", {"score": 4}, 400)

    def drop_review():  # only does anything if the API delete below did not run
        doc = mongo_db()["reviews"].find_one_and_delete({"user_id": DEMO_ID, "stall_id": sid, "source": "user"})
        run("DELETE FROM rating WHERE user_id = %s AND stall_id = %s", (DEMO_ID, sid))
        if doc:
            profiles.rebuild([sid])
    cleanup.append(("demo review", drop_review))

    rv = call(c, "POST", f"/api/stalls/{sid}/review",
              {"score": 4, "title": "api test", "body": "first visit, solid", "dish_tags": [dish["name"]] if dish else []})["review"]
    oid = ObjectId(rv["review_id"])
    row = one("SELECT rating_id, score, review_doc_id FROM rating WHERE user_id = %s AND stall_id = %s", (DEMO_ID, sid))
    doc = mongo_db()["reviews"].find_one({"_id": oid})
    assert row["review_doc_id"] == str(oid) and doc["rating_ref"] == row["rating_id"], "stores not linked both ways"
    assert rv["score"] == 4 and rv["can_delete"] and rv["edit_history"] == [] and rv["created_at"].endswith("+00:00")
    print(f"PASS review created: rating {row['rating_id']} <-> document {oid}")

    rv = call(c, "POST", f"/api/stalls/{sid}/review", {"score": 5, "title": "api test", "body": "second visit, better",
                                                       "dish_tags": []})["review"]
    doc = mongo_db()["reviews"].find_one({"_id": oid})
    row2 = one("SELECT rating_id, score FROM rating WHERE user_id = %s AND stall_id = %s", (DEMO_ID, sid))
    assert rv["review_id"] == str(oid) and len(rv["edit_history"]) == 1 and rv["edit_history"][0]["previous_body"] == "first visit, solid"
    assert doc["score"] == 5 and row2["score"] == 5 and row2["rating_id"] == row["rating_id"] == doc["rating_ref"]
    print("PASS review edited: both stores updated, edit_history grew, same rating row and document")

    assert call(c, "POST", f"/api/reviews/{oid}/replies", {"body": "top-level reply"}) == {"ok": True}
    mine = get(c, f"/api/stalls/{sid}")["my_review"]
    parent = mine["replies"][0]["reply_id"]
    call(c, "POST", f"/api/reviews/{oid}/replies", {"body": "nested reply", "parent_reply_id": parent})
    call(c, "POST", f"/api/reviews/{oid}/replies", {"body": "x", "parent_reply_id": str(ObjectId())}, 404)
    call(c, "POST", f"/api/reviews/{oid}/replies", {"body": ""}, 400)
    feed = get(c, f"/api/stalls/{sid}/reviews?page=1")["reviews"]
    mine = next(r for r in feed if r["review_id"] == str(oid))
    assert mine["replies"][0]["replies"][0]["body"] == "nested reply" and mine["replies"][0]["author"]
    print("PASS reply and nested reply appear in the review feed")

    assert call(c, "DELETE", f"/api/reviews/{oid}") == {"ok": True}
    call(c, "DELETE", f"/api/reviews/{oid}", status=404)
    assert mongo_db()["reviews"].find_one({"_id": oid}) is None
    assert one("SELECT 1 AS x FROM rating WHERE user_id = %s AND stall_id = %s", (DEMO_ID, sid)) is None
    print("PASS review deleted from both stores")


def favourite_tag_checks(c, sid: int, cleanup: list) -> None:
    """Favourite on/off and adding a tag (a duplicate tag must be refused)."""
    was_fav = get(c, f"/api/stalls/{sid}")["is_favourite"]
    cleanup.append(("favourite", lambda: run(
        "INSERT IGNORE INTO favourite (user_id, stall_id) VALUES (%s, %s)" if was_fav else
        "DELETE FROM favourite WHERE user_id = %s AND stall_id = %s", (DEMO_ID, sid))))
    assert call(c, "PUT", f"/api/stalls/{sid}/favourite") == {"is_favourite": True}
    assert get(c, f"/api/stalls/{sid}")["is_favourite"] is True
    assert call(c, "DELETE", f"/api/stalls/{sid}/favourite") == {"is_favourite": False}
    assert one("SELECT 1 AS x FROM favourite WHERE user_id = %s AND stall_id = %s", (DEMO_ID, sid)) is None
    call(c, "PUT", "/api/stalls/99999999/favourite", status=404)
    print("PASS favourite put / delete")

    tag = one("SELECT tag_id, label FROM tag WHERE tag_id NOT IN (SELECT tag_id FROM stall_tag WHERE stall_id = %s) "
              "ORDER BY tag_id LIMIT 1", (sid,))
    cleanup.append(("tag", lambda: run("DELETE FROM stall_tag WHERE stall_id = %s AND tag_id = %s", (sid, tag["tag_id"]))))
    assert tag["label"] in call(c, "POST", f"/api/stalls/{sid}/tags", {"tag_id": tag["tag_id"]})["tags"]
    j = call(c, "POST", f"/api/stalls/{sid}/tags", {"tag_id": tag["tag_id"]}, 400)
    assert "already tagged" in j["error"], j
    print("PASS tag added, duplicate tag 400")


def preorder_checks(c, cleanup: list) -> None:
    """Book a pre-order into a future slot and cancel it; the slot's seat count must go up and back down."""
    slot = one("SELECT v.slot_id, v.stall_id FROM v_slot_availability v WHERE v.is_future = 1 AND v.seats_left > 0 "
               "AND EXISTS (SELECT 1 FROM stall_dish sd WHERE sd.stall_id = v.stall_id AND sd.is_available = 1) "
               "ORDER BY v.opens_at LIMIT 1")
    booked = lambda: one("SELECT booked FROM collection_slot WHERE slot_id = %s", (slot["slot_id"],))["booked"]  # noqa: E731
    before = booked()
    menu = get(c, f"/api/slots/{slot['slot_id']}", keys=("slot", "menu"))["menu"]
    j = call(c, "POST", f"/api/slots/{slot['slot_id']}/preorders", {"items": []}, 400)
    assert j["error"] == "A pre-order must contain at least one item", j
    pid = call(c, "POST", f"/api/slots/{slot['slot_id']}/preorders",
               {"items": [{"dish_id": menu[0]["dish_id"], "quantity": 2}]})["preorder_id"]

    def drop_preorder():
        with sql_conn() as conn, conn.cursor() as cur:
            status = one("SELECT status FROM preorder WHERE preorder_id = %s", (pid,))
            if status and status["status"] != "cancelled":
                cur.callproc("sp_cancel_preorder", (pid, DEMO_ID))
            cur.execute("DELETE FROM preorder WHERE preorder_id = %s", (pid,))
            conn.commit()
    cleanup.append(("pre-order", drop_preorder))
    assert booked() == before + 1
    mine = next(p for p in get(c, "/api/me/preorders", keys=("preorders",))["preorders"] if p["preorder_id"] == pid)
    assert mine["status"] == "confirmed" and mine["items"][0]["quantity"] == 2 and mine["centre_name"]
    print(f"PASS pre-order #{pid} booked (seat taken), empty order refused with the SIGNAL message")
    assert call(c, "POST", f"/api/me/preorders/{pid}/cancel") == {"ok": True}
    assert booked() == before
    j = call(c, "POST", f"/api/me/preorders/{pid}/cancel", status=400)
    assert "cancelled" in j["error"], j
    print("PASS pre-order cancelled, seat released, second cancel 400")


def admin_checks(c, cid: int, cleanup: list) -> None:
    """Admin-only endpoints: access control first, then each write path and the database rule behind its 400."""
    login(c, "demo@hawkerhub.sg")
    for method, url in (("GET", "/api/admin/stalls"), ("POST", "/api/insights/refresh"), ("GET", "/api/admin/consistency")):
        call(c, method, url, status=403)
    call(c, "POST", "/api/auth/logout")
    call(c, "GET", "/api/admin/stalls", status=401)
    login(c, "admin@hawkerhub.sg")
    print("PASS admin endpoints: 401 logged out, 403 for a member")

    dish_id = call(c, "POST", "/api/admin/dishes", {"name": f"API Test Dish {TAG}", "romanised_name": ""})["dish_id"]
    cleanup.append(("test dish", lambda: run("DELETE FROM dish WHERE dish_id = %s", (dish_id,))))
    call(c, "POST", "/api/admin/dishes", {"name": f"API Test Dish {TAG}"}, 400)  # uq_dish_name
    assert call(c, "PATCH", f"/api/admin/dishes/{dish_id}", {"romanised_name": "api test"}) == {"ok": True}
    row = one("SELECT name, romanised_name FROM dish WHERE dish_id = %s", (dish_id,))
    assert row == {"name": f"API Test Dish {TAG}", "romanised_name": "api test"}, row
    assert any(d["dish_id"] == dish_id for d in get(c, "/api/admin/dishes", keys=("dishes",))["dishes"])
    print(f"PASS dish {dish_id} created, duplicate name 400, patched")

    name = f"API Test Stall {TAG}"
    new = call(c, "POST", "/api/admin/stalls", {"centre_id": cid, "unit_number": f"T-{TAG}", "name": name,
                                                "trade_type": "cooked_food", "is_active": True})["stall_id"]

    def drop_stall():  # children first (FK order), then the stall, then any profile document
        for table in ("stall_dish", "collection_slot", "stall_grade_history", "stall_tag", "favourite", "rating", "stall"):
            run(f"DELETE FROM {table} WHERE stall_id = %s", (new,))
        mongo_db()["stall_profiles"].delete_one({"_id": new})
    cleanup.append(("test stall", drop_stall))
    call(c, "POST", "/api/admin/stalls", {"centre_id": cid, "unit_number": f"T-{TAG}", "name": "dup"}, 400)
    assert call(c, "PATCH", f"/api/admin/stalls/{new}", {"name": name + " v2", "monthly_rental": 1234.5}) == {"ok": True}
    j = get(c, f"/api/admin/stalls/{new}", keys=("stall", "centres", "cuisines"))
    assert j["stall"]["name"] == name + " v2" and j["stall"]["monthly_rental"] == 1234.5 and j["stall"]["trade_type"] == "cooked_food"
    assert any(s["stall_id"] == new for s in get(c, f"/api/admin/stalls?q={TAG}")["stalls"])
    call(c, "PATCH", f"/api/admin/stalls/{new}", {"trade_type": "bogus"}, 400)  # ck_stall_trade_type
    print(f"PASS stall {new} created, duplicate unit 400, edited, bad trade type 400")

    assert call(c, "POST", f"/api/admin/stalls/{new}/grade",
                {"hygiene_grade": "B", "demerit_points": 6, "awarded_on": "2026-09-01"}) == {"ok": True}
    call(c, "POST", f"/api/admin/stalls/{new}/grade", {"hygiene_grade": "E", "awarded_on": "2026-09-02"}, 400)
    call(c, "POST", f"/api/admin/stalls/{new}/grade", {"hygiene_grade": "A", "awarded_on": "2026-09-01"}, 400)  # same day
    assert one("SELECT hygiene_grade, demerit_points FROM stall WHERE stall_id = %s", (new,)) == {"hygiene_grade": "B", "demerit_points": 6}
    assert get(c, f"/api/admin/stalls/{new}")["stall"]["grades"][0]["hygiene_grade"] == "B"
    print("PASS grade recorded (stall + history), bad grade and same-day regrade 400")

    url = f"/api/admin/stalls/{new}/menu/{dish_id}"
    call(c, "PUT", url, {"price": 4.5, "is_signature": True, "is_available": True})
    call(c, "PUT", url, {"price": 5, "is_signature": False, "is_available": True})
    call(c, "PUT", url, {"price": 0}, 400)  # ck_stall_dish_price
    menu = get(c, f"/api/admin/stalls/{new}/menu", keys=("stall", "menu", "dishes"))["menu"]
    assert [(d["dish_id"], d["price"], d["is_signature"]) for d in menu] == [(dish_id, 5.0, False)], menu
    assert call(c, "DELETE", url) == {"ok": True} and get(c, f"/api/admin/stalls/{new}/menu")["menu"] == []
    print("PASS menu upsert (insert then update), bad price 400, delete")

    slots = f"/api/admin/stalls/{new}/slots"
    slot_id = call(c, "POST", slots, {"opens_at": "2030-01-01T11:00", "closes_at": "2030-01-01T12:00", "capacity": 5})["slot_id"]
    j = call(c, "POST", slots, {"opens_at": "2030-01-01T11:30", "closes_at": "2030-01-01T12:30", "capacity": 5}, 400)
    assert "overlaps" in j["error"], j
    call(c, "POST", slots, {"opens_at": "tomorrow", "closes_at": "", "capacity": 5}, 400)
    assert [s["slot_id"] for s in get(c, slots, keys=("slots",))["slots"]] == [slot_id]
    print(f"PASS slot {slot_id} added, overlapping slot 400 (SIGNAL), bad times 400")

    assert call(c, "POST", f"/api/admin/stalls/{new}/deactivate") == {"ok": True}
    assert one("SELECT is_active FROM stall WHERE stall_id = %s", (new,))["is_active"] == 0
    print("PASS stall deactivated")

    clash = one("SELECT 1 AS x FROM centre_closure WHERE centre_id = %s AND starts_on < '2031-01-09' AND ends_on > '2031-01-06'", (cid,))
    assert clash is None, "test closure window is already taken"
    closures = f"/api/admin/centres/{cid}/closures"
    closure_id = call(c, "POST", closures, {"starts_on": "2031-01-06", "ends_on": "2031-01-08", "reason": "repairs"})["closure_id"]
    cleanup.append(("test closure", lambda: run("DELETE FROM centre_closure WHERE closure_id = %s", (closure_id,))))
    j = call(c, "POST", closures, {"starts_on": "2031-01-07", "ends_on": "2031-01-09"}, 400)
    assert "overlaps" in j["error"], j
    call(c, "POST", closures, {"starts_on": "2031-02-06", "ends_on": "2031-02-05"}, 400)  # ck_closure_bounded
    assert any(x["closure_id"] == closure_id for x in get(c, closures, keys=("centre", "closures"))["closures"])
    get(c, "/api/admin/centres", keys=("centres",))
    print(f"PASS closure {closure_id} added, overlap 400 (SIGNAL), inverted window 400 (CHECK)")

    get(c, "/api/admin/consistency", keys=("sql_orphans", "mongo_orphans", "checked_sql", "checked_mongo"))
    assert call(c, "POST", "/api/insights/refresh")["refreshed_at"]
    call(c, "POST", "/api/auth/logout")
    print("PASS consistency report, leaderboard refresh as admin")


def main() -> None:
    """Pick a stall the demo user has not reviewed, run every group of checks, then undo all changes."""
    app = create_app()
    app.testing = True
    c = app.test_client()
    st = one("SELECT s.stall_id, s.centre_id FROM stall s WHERE s.is_active = 1 AND NOT EXISTS "
             "(SELECT 1 FROM rating r WHERE r.stall_id = s.stall_id AND r.user_id = %s) ORDER BY s.stall_id LIMIT 1", (DEMO_ID,))
    slot = one("SELECT slot_id FROM collection_slot ORDER BY slot_id LIMIT 1")
    sid, cid = st["stall_id"], st["centre_id"]
    cleanup: list = []
    try:
        public_checks(c, sid, cid, slot["slot_id"])
        auth_checks(c, cleanup)
        review_checks(c, sid, cleanup)
        favourite_tag_checks(c, sid, cleanup)
        preorder_checks(c, cleanup)
        admin_checks(c, cid, cleanup)
    finally:
        for what, undo in reversed(cleanup):
            try:
                undo()
            except Exception as exc:  # keep cleaning up; report what could not be undone
                print(f"CLEANUP FAILED ({what}): {exc}")
    print("ALL APP CHECKS PASSED")


if __name__ == "__main__":
    main()
