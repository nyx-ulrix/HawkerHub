"""Negative tests: every database rule must reject bad data with the named constraint / SIGNAL.

    python tests/test_constraints.py

Uses its own centre / stall / dishes / user and deletes them at the end.
"""

from __future__ import annotations

import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bcrypt
import pymysql
from bson import ObjectId
from pymongo.errors import DuplicateKeyError, WriteError

from hawkerhub.db import mongo_db, sql_conn

# Why this test matters: the schema puts business rules in the database
# (CHECK, UNIQUE, composite foreign keys, procedures that SIGNAL), so they
# hold no matter which client writes. Each check below sends one bad write
# straight to the database, with no API in front, and asserts that it fails
# with the exact constraint or message named in the schema. Matching the
# name, not just the error number, proves the intended rule fired rather
# than some other one by accident.
# MariaDB errors: duplicate key, missing FK target, procedure SIGNAL, CHECK failed
ER_DUP_ENTRY, ER_NO_REFERENCED_ROW, ER_SIGNAL, ER_CONSTRAINT_FAILED = 1062, 1452, 1644, 4025
TAG = uuid.uuid4().hex[:8]       # random suffix so test rows never clash


def expect(errno: int, needle: str, fn, *args):
    # A statement that succeeds is a failure here: the bad data got in.
    """fn(*args) must raise a MySQL error with this errno and needle in its message."""
    try:
        fn(*args)
    except pymysql.MySQLError as exc:
        code, msg = exc.args[0], str(exc.args[1])
        assert code == errno and needle in msg, f"expected {errno} '{needle}', got {code} '{msg}'"
        return
    raise AssertionError(f"expected error {errno} '{needle}' but the statement succeeded")


def call(cur, proc: str, args: tuple, out: bool = True):
    """CALL proc(args..., @out) and return @out (None when out=False)."""
    placeholders = ",".join(["%s"] * len(args)) + (", @out" if out else "")
    cur.execute(f"CALL {proc}({placeholders})", args)
    while cur.nextset():
        pass
    if out:
        cur.execute("SELECT @out AS v")
        return cur.fetchone()["v"]


def main() -> None:
    """Try each bad write, check the database rejects it, then clean up."""
    conn = sql_conn(autocommit=True)
    cur = conn.cursor()
    db = mongo_db()
    ids: dict = {}               # everything created, for cleanup
    try:
        # The test builds its own small world instead of borrowing seed rows, so a
        # rejected write can never damage real data and cleanup knows every id.
        # bcrypt cost 4 keeps the hash fast; it only has to look like a bcrypt hash
        # to pass ck_user_hash_not_plain.
        # fixtures: centre, stall, a dish on its menu, a dish not on it, a user
        cur.execute("INSERT INTO hawker_centre (nea_dataset_ref, name, latitude, longitude, geom) "
                    "VALUES (%s, %s, 1.30, 103.85, POINT(103.85, 1.30))", (f"TEST-{TAG}", f"ZZ Test Centre {TAG}"))
        ids["centre"] = cur.lastrowid
        cur.execute("INSERT INTO stall (centre_id, unit_number, name) VALUES (%s, 'T-01', %s)",
                    (ids["centre"], f"ZZ Test Stall {TAG}"))
        ids["stall"] = cur.lastrowid
        for key, name in (("dish", "ZZ Test Dish"), ("dish_unsold", "ZZ Unsold Dish")):
            cur.execute("INSERT INTO dish (name) VALUES (%s)", (f"{name} {TAG}",))
            ids[key] = cur.lastrowid
        cur.execute("INSERT INTO stall_dish (stall_id, dish_id, price) VALUES (%s, %s, 4.50)", (ids["stall"], ids["dish"]))
        pw_hash = bcrypt.hashpw(b"hawker123", bcrypt.gensalt(4)).decode()
        ids["user"] = str(uuid.uuid4())
        cur.execute("INSERT INTO app_user (user_id, email, password_hash, display_name) VALUES (%s, %s, %s, %s)",
                    (ids["user"], f"test.{TAG}@example.test", pw_hash, f"zz_test_{TAG}"))
        stall, user = ids["stall"], ids["user"]

        # Domain rules as CHECK constraints (MariaDB enforces CHECK since 10.2):
        #   ck_stall_grade: NEA grades are A to D only.
        #   ck_centre_lat_sg: latitude must be inside Singapore (1.15 to 1.50). A row
        #     with latitude and longitude swapped has latitude 103.85 and fails, which
        #     is the most common mistake when loading geodata.
        #   ck_user_hash_not_plain: password_hash must start like a bcrypt or argon2
        #     hash, so a bug that stores the raw password is refused by the database.
        # CHECK constraints
        expect(ER_CONSTRAINT_FAILED, "ck_stall_grade", cur.execute,
               "INSERT INTO stall (centre_id, unit_number, name, hygiene_grade) VALUES (%s, 'T-02', 'bad', 'E')", (ids["centre"],))
        print("PASS ck_stall_grade: grade 'E' rejected (errno 4025)")

        expect(ER_CONSTRAINT_FAILED, "ck_centre_lat_sg", cur.execute,
               "INSERT INTO hawker_centre (nea_dataset_ref, name, latitude, longitude, geom) "
               "VALUES (%s, 'swapped', 103.85, 1.30, POINT(1.30, 103.85))", (f"TEST-{TAG}-swap",))
        print("PASS ck_centre_lat_sg: swapped lat/long rejected (errno 4025)")

        expect(ER_CONSTRAINT_FAILED, "ck_user_hash_not_plain", cur.execute,
               "INSERT INTO app_user (email, password_hash, display_name) VALUES (%s, 'hawker123', %s)",
               (f"plain.{TAG}@example.test", f"zz_plain_{TAG}"))
        print("PASS ck_user_hash_not_plain: plaintext password rejected (errno 4025)")

        # One rating per user per stall. The UNIQUE key is what makes "one review
        # per user" true even if two requests arrive at once; an application check
        # alone could be raced.
        # UNIQUE
        cur.execute("INSERT INTO rating (user_id, stall_id, score) VALUES (%s, %s, 4)", (user, stall))
        expect(ER_DUP_ENTRY, "uq_rating_user_stall", cur.execute,
               "INSERT INTO rating (user_id, stall_id, score) VALUES (%s, %s, 5)", (user, stall))
        print("PASS uq_rating_user_stall: second rating by same user for same stall rejected (errno 1062)")
        cur.execute("DELETE FROM rating WHERE user_id = %s", (user,))

        # sp_upsert_rating uses INSERT ... ON DUPLICATE KEY UPDATE against that same
        # unique key, so a second vote edits the first. LAST_INSERT_ID(rating_id) in
        # the update branch makes the procedure return the existing id, which is why
        # r1 == r2 is expected.
        # sp_upsert_rating twice must update the one row
        r1 = call(cur, "sp_upsert_rating", (user, stall, 4, None))
        r2 = call(cur, "sp_upsert_rating", (user, stall, 2, None))
        cur.execute("SELECT COUNT(*) AS n, MAX(score) AS score FROM rating WHERE user_id = %s AND stall_id = %s", (user, stall))
        row = cur.fetchone()
        assert r1 == r2 and row["n"] == 1 and row["score"] == 2, (r1, r2, row)
        print(f"PASS sp_upsert_rating: second call updated rating {r1} (score 4 -> 2) instead of duplicating")

        # Overlap between two time ranges cannot be written as a CHECK (a CHECK only
        # sees one row), so sp_add_slot checks for an overlapping slot itself and
        # SIGNALs. ck_slot_booked is the single-row rule that a seat count never
        # exceeds capacity.
        # slots and bookings on a capacity-1 slot in 2031 (clear of seed data)
        t0 = datetime(2031, 1, 1, 12, 0)
        slot = call(cur, "sp_add_slot", (stall, t0, t0 + timedelta(hours=1), 1))
        expect(ER_SIGNAL, "overlaps", call, cur, "sp_add_slot", (stall, t0 + timedelta(minutes=30), t0 + timedelta(hours=2), 5))
        print("PASS sp_add_slot: overlapping slot rejected (SIGNAL 'overlaps')")

        expect(ER_CONSTRAINT_FAILED, "ck_slot_booked", cur.execute,
               "UPDATE collection_slot SET booked = capacity + 1 WHERE slot_id = %s", (slot,))
        print("PASS ck_slot_booked: booked = capacity + 1 rejected (errno 4025)")

        # Booking rules. A dish the stall does not sell must be refused, and the
        # refusal must leave nothing behind. The procedure locks the slot and
        # inserts the preorder header before it prices the bad item; its EXIT
        # HANDLER then rolls the whole transaction back. The seat is only taken
        # in the last step, so booked staying at 0 shows a failed booking never
        # consumes a seat.
        items_ok = f'[{{"dish_id": {ids["dish"]}, "quantity": 2}}]'
        items_bad = f'[{{"dish_id": {ids["dish_unsold"]}, "quantity": 1}}]'
        expect(ER_SIGNAL, "Dish is not on the menu", call, cur, "sp_book_preorder", (user, slot, items_bad))
        cur.execute("SELECT booked FROM collection_slot WHERE slot_id = %s", (slot,))
        assert cur.fetchone()["booked"] == 0, "failed booking must not consume a seat"
        print("PASS sp_book_preorder: dish not on the menu rejected (SIGNAL) and no seat consumed")

        preorder = call(cur, "sp_book_preorder", (user, slot, items_ok))
        cur.execute("SELECT total_amount FROM preorder WHERE preorder_id = %s", (preorder,))
        assert float(cur.fetchone()["total_amount"]) == 9.0
        # The composite foreign key (stall_id, dish_id) -> stall_dish guards the same
        # rule one level down: even a direct INSERT that skips the procedure cannot
        # put a dish on a pre-order unless that stall sells it. A plain FK on dish_id
        # alone would only check that the dish exists somewhere.
        expect(ER_NO_REFERENCED_ROW, "fk_item_stall_dish", cur.execute,
               "INSERT INTO preorder_item (preorder_id, stall_id, dish_id, quantity, unit_price) VALUES (%s, %s, %s, 1, 1.00)",
               (preorder, stall, ids["dish_unsold"]))
        print("PASS fk_item_stall_dish: direct INSERT of a dish the stall does not sell rejected (errno 1452)")

        expect(ER_SIGNAL, "Slot is full", call, cur, "sp_book_preorder", (user, slot, items_ok))
        print("PASS sp_book_preorder: second booking on a capacity-1 slot rejected (SIGNAL 'Slot is full')")

        # Cancelling must give the seat back, so the same capacity-1 slot can be
        # booked again by a new pre-order.
        call(cur, "sp_cancel_preorder", (preorder, user), out=False)
        cur.execute("SELECT booked FROM collection_slot WHERE slot_id = %s", (slot,))
        assert cur.fetchone()["booked"] == 0
        preorder2 = call(cur, "sp_book_preorder", (user, slot, items_ok))
        assert preorder2 and preorder2 != preorder
        print("PASS sp_cancel_preorder: seat released (booked 1 -> 0) and re-bookable")

        # Centre closures use the same overlap guard as slots, in sp_add_closure.
        # closures
        d0 = date(2031, 3, 1)
        call(cur, "sp_add_closure", (ids["centre"], d0, d0 + timedelta(days=3), "cleaning", None))
        expect(ER_SIGNAL, "overlaps", call, cur, "sp_add_closure", (ids["centre"], d0 + timedelta(days=2), d0 + timedelta(days=5), "repairs", None))
        print("PASS sp_add_closure: overlapping closure rejected (SIGNAL 'overlaps')")

        # sp_record_grade writes two tables in one transaction: it updates the
        # cached grade on `stall` and appends to stall_grade_history. The second
        # call reuses the same awarded_on, so the history INSERT hits
        # uq_grade_hist_event after the stall UPDATE already ran. The stall must
        # still show B: that proves the UPDATE was rolled back with the INSERT,
        # and the cache never disagrees with the history.
        # sp_record_grade: a failed history insert must roll back the stall update too
        def grade_state():
            """The stall's current grade and demerits."""
            cur.execute("SELECT hygiene_grade, demerit_points FROM stall WHERE stall_id = %s", (stall,))
            row = cur.fetchone()
            cur.execute("SELECT COUNT(*) AS n FROM stall_grade_history WHERE stall_id = %s", (stall,))
            return row, cur.fetchone()["n"]

        awarded = date(2031, 6, 1)
        call(cur, "sp_record_grade", (stall, "B", 2, awarded), out=False)
        assert grade_state() == ({"hygiene_grade": "B", "demerit_points": 2}, 1)
        expect(ER_DUP_ENTRY, "uq_grade_hist_event", call, cur, "sp_record_grade", (stall, "C", 6, awarded), False)
        assert grade_state() == ({"hygiene_grade": "B", "demerit_points": 2}, 1), "stall update must roll back with the history insert"
        print("PASS sp_record_grade: stall + history written together; duplicate (stall_id, awarded_on) rolled both back")
        # A grade dated before the current one is refused, because the stall row
        # caches the newest grade and an older one would overwrite it.
        expect(ER_SIGNAL, "newer hygiene grade", call, cur, "sp_record_grade", (stall, "A", 0, awarded - timedelta(days=30)), False)
        assert grade_state() == ({"hygiene_grade": "B", "demerit_points": 2}, 1), "a back-dated grade must change nothing"
        print("PASS sp_record_grade: back-dated grade rejected (SIGNAL), cached grade stays the newest")

        # The same idea on the document side. The `reviews` collection has a
        # $jsonSchema validator with validationLevel strict, so a bad document is
        # refused by MongoDB itself with code 121 (DocumentValidationFailure).
        # MongoDB: $jsonSchema validator (code 121) and one source='user' review per (user, stall)
        base = {"stall_id": stall, "user_id": user, "rating_ref": None, "title": None, "body": "test body",
                "language": "en", "dish_tags": [], "photos": [], "replies": [], "edit_history": [],
                "helpful_votes": 0, "source": "user", "created_at": datetime.now(timezone.utc), "updated_at": None}
        try:
            db["reviews"].insert_one({**base, "score": 6})
            raise AssertionError("score 6 accepted")
        except WriteError as exc:
            assert exc.code == 121, exc
        print("PASS reviews validator: score 6 rejected (code 121 DocumentValidationFailure)")
        try:
            doc = {**base, "score": 5}
            del doc["body"]
            db["reviews"].insert_one(doc)
            raise AssertionError("missing body accepted")
        except WriteError as exc:
            assert exc.code == 121, exc
        print("PASS reviews validator: missing body rejected (code 121)")

        # uq_user_stall_user_source is a unique index with a partial filter on
        # source = 'user'. It allows only one member review per (user, stall),
        # mirroring the SQL rule, while leaving 'import' documents (reserved for
        # bulk imports) free of that limit.
        ids["doc"] = db["reviews"].insert_one({**base, "score": 5}).inserted_id
        try:
            db["reviews"].insert_one({**base, "_id": ObjectId(), "score": 3})
            raise AssertionError("duplicate user review accepted")
        except DuplicateKeyError as exc:
            assert "uq_user_stall_user_source" in str(exc), exc
        print("PASS uq_user_stall_user_source: second source='user' review for same (user, stall) rejected (E11000)")
        print("ALL CONSTRAINT CHECKS PASSED")
    finally:
        # cleanup even after a failure, children before parents
        db["reviews"].delete_many({"user_id": ids.get("user", "-")})
        for sql, key in [
            ("DELETE FROM preorder_item WHERE stall_id = %s", "stall"),
            ("DELETE FROM preorder WHERE stall_id = %s", "stall"),
            ("DELETE FROM stall WHERE stall_id = %s", "stall"),       # cascades slots, ratings, grade history, stall_dish
            ("DELETE FROM dish WHERE dish_id = %s", "dish"),
            ("DELETE FROM dish WHERE dish_id = %s", "dish_unsold"),
            ("DELETE FROM hawker_centre WHERE centre_id = %s", "centre"),  # cascades closures
            ("DELETE FROM app_user WHERE user_id = %s", "user"),
        ]:
            if key in ids:
                cur.execute(sql, (ids[key],))
        conn.close()


if __name__ == "__main__":
    main()
