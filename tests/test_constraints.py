"""Negative tests: every database rule must reject bad data with the named constraint / SIGNAL.

    python tests/test_constraints.py

Creates its own centre / stall / dishes / user, exercises every CHECK, UNIQUE, composite FK,
stored procedure guard and MongoDB validator/index, and deletes everything it inserted.

What it proves: the rules live in the databases themselves, not only in the app's Python code, so
bad data is refused no matter which program writes it. Each check tries a bad write and passes
only if the database refuses it with the expected error code and the expected constraint name.
A final line "ALL CONSTRAINT CHECKS PASSED" means every rule fired.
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

# MariaDB error numbers: duplicate key, foreign key target missing, SIGNAL raised by a procedure, CHECK failed
ER_DUP_ENTRY, ER_NO_REFERENCED_ROW, ER_SIGNAL, ER_CONSTRAINT_FAILED = 1062, 1452, 1644, 4025
TAG = uuid.uuid4().hex[:8]       # random suffix so test rows never clash with real data or an earlier run
DEMO_USER = "11111111-1111-4111-8111-111111111111"


def expect(errno: int, needle: str, fn, *args):
    """Run fn(*args); it must raise a MySQL error with this errno whose message contains needle."""
    try:
        fn(*args)
    except pymysql.MySQLError as exc:
        code, msg = exc.args[0], str(exc.args[1])
        assert code == errno and needle in msg, f"expected {errno} '{needle}', got {code} '{msg}'"
        return
    raise AssertionError(f"expected error {errno} '{needle}' but the statement succeeded")


def call(cur, proc: str, args: tuple, out: bool = True):
    """CALL proc(args..., @out) and return @out (or None when the procedure has no OUT param)."""
    placeholders = ",".join(["%s"] * len(args)) + (", @out" if out else "")
    cur.execute(f"CALL {proc}({placeholders})", args)
    while cur.nextset():
        pass
    if out:
        cur.execute("SELECT @out AS v")
        return cur.fetchone()["v"]


def main() -> None:
    """Create throwaway fixtures, run every negative check, then delete the fixtures again."""
    conn = sql_conn(autocommit=True)
    cur = conn.cursor()
    db = mongo_db()
    ids: dict = {}               # everything created, so the finally block knows what to delete
    try:
        # ---------------------------------------------------------------- fixtures
        # A private centre, stall, two dishes (one on the stall's menu, one not) and a user.
        cur.execute("INSERT INTO hawker_centre (nea_dataset_ref, name, latitude, longitude, geom) "
                    "VALUES (%s, %s, 1.30, 103.85, POINT(103.85, 1.30))", (f"TEST-{TAG}", f"ZZ Test Centre {TAG}"))
        ids["centre"] = cur.lastrowid
        cur.execute("INSERT INTO stall (centre_id, unit_number, name) VALUES (%s, 'T-01', %s)",
                    (ids["centre"], f"ZZ Test Stall {TAG}"))
        ids["stall"] = cur.lastrowid
        cur.execute("INSERT INTO dish (name) VALUES (%s)", (f"ZZ Test Dish {TAG}",))
        ids["dish"] = cur.lastrowid
        cur.execute("INSERT INTO dish (name) VALUES (%s)", (f"ZZ Unsold Dish {TAG}",))
        ids["dish_unsold"] = cur.lastrowid
        cur.execute("INSERT INTO stall_dish (stall_id, dish_id, price) VALUES (%s, %s, 4.50)", (ids["stall"], ids["dish"]))
        pw_hash = bcrypt.hashpw(b"hawker123", bcrypt.gensalt(4)).decode()
        ids["user"] = str(uuid.uuid4())
        cur.execute("INSERT INTO app_user (user_id, email, password_hash, display_name) VALUES (%s, %s, %s, %s)",
                    (ids["user"], f"test.{TAG}@example.test", pw_hash, f"zz_test_{TAG}"))
        stall, user = ids["stall"], ids["user"]

        # ---------------------------------------------------------------- CHECK constraints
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

        # ---------------------------------------------------------------- UNIQUE
        cur.execute("INSERT INTO rating (user_id, stall_id, score) VALUES (%s, %s, 4)", (user, stall))
        expect(ER_DUP_ENTRY, "uq_rating_user_stall", cur.execute,
               "INSERT INTO rating (user_id, stall_id, score) VALUES (%s, %s, 5)", (user, stall))
        print("PASS uq_rating_user_stall: second rating by same user for same stall rejected (errno 1062)")
        cur.execute("DELETE FROM rating WHERE user_id = %s", (user,))

        # ---------------------------------------------------------------- sp_upsert_rating
        # Rating the same stall twice through the procedure must update the one row, not add a second.
        r1 = call(cur, "sp_upsert_rating", (user, stall, 4, None))
        r2 = call(cur, "sp_upsert_rating", (user, stall, 2, None))
        cur.execute("SELECT COUNT(*) AS n, MAX(score) AS score FROM rating WHERE user_id = %s AND stall_id = %s", (user, stall))
        row = cur.fetchone()
        assert r1 == r2 and row["n"] == 1 and row["score"] == 2, (r1, r2, row)
        print(f"PASS sp_upsert_rating: second call updated rating {r1} (score 4 -> 2) instead of duplicating")

        # ---------------------------------------------------------------- slots and bookings
        # A capacity-1 slot in 2031 (far from any seed data): overlap guard, seat count CHECK,
        # menu check, the composite FK on preorder_item, "slot is full", and cancel releasing the seat.
        t0 = datetime(2031, 1, 1, 12, 0)
        slot = call(cur, "sp_add_slot", (stall, t0, t0 + timedelta(hours=1), 1))
        expect(ER_SIGNAL, "overlaps", call, cur, "sp_add_slot", (stall, t0 + timedelta(minutes=30), t0 + timedelta(hours=2), 5))
        print("PASS sp_add_slot: overlapping slot rejected (SIGNAL 'overlaps')")

        expect(ER_CONSTRAINT_FAILED, "ck_slot_booked", cur.execute,
               "UPDATE collection_slot SET booked = capacity + 1 WHERE slot_id = %s", (slot,))
        print("PASS ck_slot_booked: booked = capacity + 1 rejected (errno 4025)")

        items_ok = f'[{{"dish_id": {ids["dish"]}, "quantity": 2}}]'
        items_bad = f'[{{"dish_id": {ids["dish_unsold"]}, "quantity": 1}}]'
        expect(ER_SIGNAL, "Dish is not on the menu", call, cur, "sp_book_preorder", (user, slot, items_bad))
        cur.execute("SELECT booked FROM collection_slot WHERE slot_id = %s", (slot,))
        assert cur.fetchone()["booked"] == 0, "failed booking must not consume a seat"
        print("PASS sp_book_preorder: dish not on the menu rejected (SIGNAL) and no seat consumed")

        preorder = call(cur, "sp_book_preorder", (user, slot, items_ok))
        cur.execute("SELECT total_amount FROM preorder WHERE preorder_id = %s", (preorder,))
        assert float(cur.fetchone()["total_amount"]) == 9.0
        expect(ER_NO_REFERENCED_ROW, "fk_item_stall_dish", cur.execute,
               "INSERT INTO preorder_item (preorder_id, stall_id, dish_id, quantity, unit_price) VALUES (%s, %s, %s, 1, 1.00)",
               (preorder, stall, ids["dish_unsold"]))
        print("PASS fk_item_stall_dish: direct INSERT of a dish the stall does not sell rejected (errno 1452)")

        expect(ER_SIGNAL, "Slot is full", call, cur, "sp_book_preorder", (user, slot, items_ok))
        print("PASS sp_book_preorder: second booking on a capacity-1 slot rejected (SIGNAL 'Slot is full')")

        call(cur, "sp_cancel_preorder", (preorder, user), out=False)
        cur.execute("SELECT booked FROM collection_slot WHERE slot_id = %s", (slot,))
        assert cur.fetchone()["booked"] == 0
        preorder2 = call(cur, "sp_book_preorder", (user, slot, items_ok))
        assert preorder2 and preorder2 != preorder
        print("PASS sp_cancel_preorder: seat released (booked 1 -> 0) and re-bookable")

        # ---------------------------------------------------------------- closures
        d0 = date(2031, 3, 1)
        call(cur, "sp_add_closure", (ids["centre"], d0, d0 + timedelta(days=3), "cleaning", None))
        expect(ER_SIGNAL, "overlaps", call, cur, "sp_add_closure", (ids["centre"], d0 + timedelta(days=2), d0 + timedelta(days=5), "repairs", None))
        print("PASS sp_add_closure: overlapping closure rejected (SIGNAL 'overlaps')")

        # ---------------------------------------------------------------- grade history atomicity
        # sp_record_grade updates the stall and inserts a history row in one transaction. When the
        # history insert fails (duplicate date), the stall update must be undone too.
        awarded = date(2031, 6, 1)
        call(cur, "sp_record_grade", (stall, "B", 2, awarded), out=False)
        cur.execute("SELECT hygiene_grade, demerit_points FROM stall WHERE stall_id = %s", (stall,))
        assert cur.fetchone() == {"hygiene_grade": "B", "demerit_points": 2}
        cur.execute("SELECT COUNT(*) AS n FROM stall_grade_history WHERE stall_id = %s", (stall,))
        assert cur.fetchone()["n"] == 1
        expect(ER_DUP_ENTRY, "uq_grade_hist_event", call, cur, "sp_record_grade", (stall, "C", 6, awarded), False)
        cur.execute("SELECT hygiene_grade, demerit_points FROM stall WHERE stall_id = %s", (stall,))
        assert cur.fetchone() == {"hygiene_grade": "B", "demerit_points": 2}, "stall update must roll back with the history insert"
        cur.execute("SELECT COUNT(*) AS n FROM stall_grade_history WHERE stall_id = %s", (stall,))
        assert cur.fetchone()["n"] == 1
        print("PASS sp_record_grade: stall + history written together; duplicate (stall_id, awarded_on) rolled both back")

        # ---------------------------------------------------------------- MongoDB validator + partial unique index
        # The reviews collection has a $jsonSchema validator (code 121 on failure) and a unique index
        # that allows only one source='user' review per (user, stall).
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

        ids["doc"] = db["reviews"].insert_one({**base, "score": 5}).inserted_id
        try:
            db["reviews"].insert_one({**base, "_id": ObjectId(), "score": 3})
            raise AssertionError("duplicate user review accepted")
        except DuplicateKeyError as exc:
            assert "uq_user_stall_user_source" in str(exc), exc
        print("PASS uq_user_stall_user_source: second source='user' review for same (user, stall) rejected (E11000)")
        print("ALL CONSTRAINT CHECKS PASSED")
    finally:
        # Cleanup runs in `finally`, so it also happens when a check fails half-way: the database is
        # left as it was and the test can be re-run. Children are deleted before their parents.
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
