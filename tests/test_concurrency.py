"""Concurrency demo: 8 clients race for the last seat in a capacity-1 collection slot.

    python tests/test_concurrency.py

Part 1 - guarded: every client calls sp_book_preorder, whose SELECT ... FOR UPDATE on the slot
         row serialises them. Exactly one booking succeeds; the other seven get 'Slot is full'.
Part 2 - unsafe: the same race written as read-check-write in Python with no lock. Every client
         reads booked = 0, so every client inserts a preorder header; the CHECK constraint
         ck_slot_booked (booked BETWEEN 0 AND capacity) is the backstop that stops the seat count
         itself from exceeding capacity - but it cannot un-insert the phantom preorder rows.

What it proves: a CHECK constraint alone is not enough for "last seat" logic; the row lock taken
by SELECT ... FOR UPDATE inside the procedure is what keeps bookings and seat counts consistent.
Uses two slots in the far future and deletes them (and their pre-orders) at the end.
"""

from __future__ import annotations

import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pymysql

from hawkerhub.db import sql_conn

N_CLIENTS = 8
ER_SIGNAL, ER_CONSTRAINT_FAILED = 1644, 4025      # MariaDB: SIGNAL from a procedure, CHECK constraint failed


def call(cur, proc: str, args: tuple):
    """CALL proc(args..., @out) and return the OUT parameter."""
    cur.execute(f"CALL {proc}({','.join(['%s'] * len(args))}, @out)", args)
    while cur.nextset():
        pass
    cur.execute("SELECT @out AS v")
    return cur.fetchone()["v"]


def race(worker) -> tuple[list, float]:
    """Run `worker(i, results)` on N_CLIENTS threads released together by a Barrier."""
    barrier = threading.Barrier(N_CLIENTS)
    results: list = [None] * N_CLIENTS

    def run(i):
        try:
            barrier.wait()          # all threads wait here and start at the same moment, making the race real
            results[i] = worker(i)
        except Exception as exc:  # noqa: BLE001 - the whole point is to collect the failures
            results[i] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(N_CLIENTS)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results, time.perf_counter() - t0


def main() -> None:
    """Run the guarded race, then the unsafe race, and check the outcome of each."""
    conn = sql_conn(autocommit=True)
    cur = conn.cursor()
    cur.execute("SELECT sd.stall_id, sd.dish_id FROM stall_dish sd JOIN stall s ON s.stall_id = sd.stall_id "
                "WHERE s.is_active = 1 AND sd.is_available = 1 ORDER BY sd.stall_id LIMIT 1")
    stall_id, dish_id = cur.fetchone().values()
    cur.execute("SELECT user_id FROM app_user ORDER BY user_id LIMIT %s", (N_CLIENTS,))
    users = [r["user_id"] for r in cur.fetchall()]
    items = f'[{{"dish_id": {dish_id}, "quantity": 1}}]'
    t0 = datetime(2032, 1, 1, 12, 0) + timedelta(minutes=int(time.time()) % 100000)  # far future: no overlap with seed slots
    slots = []
    try:
        # ------------------------------------------------------------ Part 1: guarded (FOR UPDATE)
        safe_slot = call(cur, "sp_add_slot", (stall_id, t0, t0 + timedelta(minutes=30), 1))
        slots.append(safe_slot)

        def guarded(i):
            """One client booking through the procedure, on its own connection."""
            with sql_conn(autocommit=True) as c, c.cursor() as k:
                return call(k, "sp_book_preorder", (users[i], safe_slot, items))

        results, elapsed = race(guarded)
        winners = [r for r in results if not isinstance(r, Exception)]
        full = [r for r in results if isinstance(r, pymysql.MySQLError) and r.args[0] == ER_SIGNAL and "Slot is full" in str(r.args[1])]
        others = [r for r in results if isinstance(r, Exception) and r not in full]
        assert others == [], f"unexpected errors: {others}"
        assert len(winners) == 1 and len(full) == N_CLIENTS - 1, (winners, full)
        cur.execute("SELECT booked, capacity FROM collection_slot WHERE slot_id = %s", (safe_slot,))
        row = cur.fetchone()
        assert row["booked"] == 1 == row["capacity"], row
        cur.execute("SELECT preorder_id FROM preorder WHERE slot_id = %s", (safe_slot,))
        preorders = [r["preorder_id"] for r in cur.fetchall()]
        assert preorders == [winners[0]], preorders
        cur.execute("SELECT COUNT(*) AS n FROM preorder_item WHERE preorder_id = %s", (winners[0],))
        assert cur.fetchone()["n"] == 1
        print(f"PASS guarded booking: {N_CLIENTS} clients raced sp_book_preorder on slot {safe_slot} in {elapsed*1000:.0f} ms -> "
              f"1 confirmed (preorder {winners[0]}), {len(full)} x 'Slot is full', booked = {row['booked']} / {row['capacity']}, "
              f"preorder rows = {len(preorders)}")

        # ------------------------------------------------------------ Part 2: unsafe read-check-write
        unsafe_slot = call(cur, "sp_add_slot", (stall_id, t0 + timedelta(hours=1), t0 + timedelta(hours=1, minutes=30), 1))
        slots.append(unsafe_slot)

        def unsafe(i):
            """One client doing check-then-write in Python with no lock (the bug being demonstrated)."""
            with sql_conn(autocommit=True) as c, c.cursor() as k:
                k.execute("SELECT booked, capacity FROM collection_slot WHERE slot_id = %s", (unsafe_slot,))  # no FOR UPDATE
                seen = k.fetchone()
                if seen["booked"] >= seen["capacity"]:
                    return "full"
                time.sleep(0.2)  # the gap between check and write where every other client also read booked = 0
                k.execute("INSERT INTO preorder (user_id, stall_id, slot_id, status) VALUES (%s, %s, %s, 'confirmed')",
                          (users[i], stall_id, unsafe_slot))
                k.execute("UPDATE collection_slot SET booked = booked + 1 WHERE slot_id = %s", (unsafe_slot,))
                return "booked"

        # Expected: all 8 insert a preorder, only the first seat UPDATE fits, the other 7 hit the
        # CHECK, and 7 preorder rows are left without a seat ("phantoms").
        results, elapsed = race(unsafe)
        booked_ok = results.count("booked")
        check_hits = [r for r in results if isinstance(r, pymysql.MySQLError) and r.args[0] == ER_CONSTRAINT_FAILED and "ck_slot_booked" in str(r.args[1])]
        others = [r for r in results if isinstance(r, Exception) and r not in check_hits]
        assert others == [], f"unexpected errors: {others}"
        cur.execute("SELECT booked, capacity FROM collection_slot WHERE slot_id = %s", (unsafe_slot,))
        row = cur.fetchone()
        cur.execute("SELECT COUNT(*) AS n FROM preorder WHERE slot_id = %s", (unsafe_slot,))
        phantom = cur.fetchone()["n"] - row["booked"]
        assert row["booked"] == 1 == row["capacity"], row
        assert booked_ok == 1 and len(check_hits) == N_CLIENTS - 1, (booked_ok, len(check_hits))
        assert phantom == N_CLIENTS - 1, phantom
        print(f"PASS unsafe booking: {N_CLIENTS} clients did read-check-write without a lock on slot {unsafe_slot} in {elapsed*1000:.0f} ms -> "
              f"all {N_CLIENTS} saw booked = 0 and inserted a preorder; 1 UPDATE succeeded, {len(check_hits)} raised errno 4025 ck_slot_booked; "
              f"booked = {row['booked']} / {row['capacity']} (never oversold) but {phantom} phantom preorder rows were left behind")
        print("ALL CONCURRENCY CHECKS PASSED")
    finally:            # clean up even if an assertion failed, so the next run starts from the same state
        if slots:
            marks = ",".join(["%s"] * len(slots))
            cur.execute(f"DELETE FROM preorder_item WHERE preorder_id IN (SELECT preorder_id FROM preorder WHERE slot_id IN ({marks}))", slots)
            cur.execute(f"DELETE FROM preorder WHERE slot_id IN ({marks})", slots)
            cur.execute(f"DELETE FROM collection_slot WHERE slot_id IN ({marks})", slots)
            print(f"cleaned up slots {slots} and their preorders")
        conn.close()


if __name__ == "__main__":
    main()
