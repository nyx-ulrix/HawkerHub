"""Concurrency demo: 8 clients race for the last seat in a capacity-1 collection slot.

    python tests/test_concurrency.py

Part 1: sp_book_preorder (SELECT ... FOR UPDATE) lets exactly one client book.
Part 2: unlocked read-check-write in Python; ck_slot_booked stops overselling but phantom preorders remain.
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

# Why this test matters: a pre-order slot has a fixed capacity, and the
# classic way to oversell it is a lost update. Two clients both read
# booked = 0, both decide there is room, and both write. The test runs the
# same race twice, once through the locking procedure and once without a
# lock, so the difference is visible in the numbers it prints.
#
# Eight clients is enough to make the race real on a laptop: every thread
# waits on a barrier and then fires at the same moment, so they really do
# overlap inside the database rather than running one after another.
N_CLIENTS = 8
# The two error numbers the test expects. 1644 is what a stored procedure's
# SIGNAL SQLSTATE '45000' surfaces as ("Slot is full"). 4025 is MariaDB's
# CHECK constraint failure, raised here by ck_slot_booked (booked <= capacity).
# Any other error is treated as a test failure.
ER_SIGNAL, ER_CONSTRAINT_FAILED = 1644, 4025      # MariaDB: procedure SIGNAL, CHECK failed


def call(cur, proc: str, args: tuple):
    """CALL proc(args..., @out) and return @out."""
    # A procedure can return extra result sets, so they are drained with
    # nextset() before the session variable @out is read back.
    cur.execute(f"CALL {proc}({','.join(['%s'] * len(args))}, @out)", args)
    while cur.nextset():
        pass
    cur.execute("SELECT @out AS v")
    return cur.fetchone()["v"]


def race(worker) -> tuple[list, float]:
    """Run worker(i) on N_CLIENTS threads started together; return results (or exceptions) and seconds."""
    barrier = threading.Barrier(N_CLIENTS)
    results: list = [None] * N_CLIENTS

    def run(i):
        """Start together with the other threads, then record this worker's result."""
        try:
            barrier.wait()          # all threads start at the same moment
            results[i] = worker(i)
        except Exception as exc:  # noqa: BLE001 - collect the failures
            results[i] = exc

    threads = [threading.Thread(target=run, args=(i,)) for i in range(N_CLIENTS)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results, time.perf_counter() - t0


def main() -> None:
    """Race 8 clients for one seat, with and without the locking procedure."""
    # This connection only does setup, checks and cleanup. Every racing client
    # opens its own connection below, because a row lock belongs to a
    # transaction and a transaction belongs to one connection.
    conn = sql_conn(autocommit=True)
    cur = conn.cursor()
    cur.execute("SELECT sd.stall_id, sd.dish_id FROM stall_dish sd JOIN stall s ON s.stall_id = sd.stall_id "
                "WHERE s.is_active = 1 AND sd.is_available = 1 ORDER BY sd.stall_id LIMIT 1")
    stall_id, dish_id = cur.fetchone().values()
    cur.execute("SELECT user_id FROM app_user ORDER BY user_id LIMIT %s", (N_CLIENTS,))
    users = [r["user_id"] for r in cur.fetchall()]
    items = f'[{{"dish_id": {dish_id}, "quantity": 1}}]'
    # Slots are created far in the future, offset by the current time, so a
    # rerun never collides with seed slots or with a slot left by an earlier run.
    t0 = datetime(2032, 1, 1, 12, 0) + timedelta(minutes=int(time.time()) % 100000)  # far future: no overlap with seed slots
    slots = []
    try:
        # Part 1. sp_book_preorder starts a transaction and reads the slot with
        # SELECT ... FOR UPDATE. That takes an exclusive row lock, so the eight
        # calls queue on the slot row one at a time. The first sees booked = 0,
        # inserts the preorder and its items, bumps booked and commits. Each later
        # caller then reads the committed booked = 1 and SIGNALs 'Slot is full'.
        # Part 1: guarded (FOR UPDATE)
        safe_slot = call(cur, "sp_add_slot", (stall_id, t0, t0 + timedelta(minutes=30), 1))
        slots.append(safe_slot)

        def guarded(i):
            """Book through sp_book_preorder (locks the slot row)."""
            with sql_conn(autocommit=True) as c, c.cursor() as k:
                return call(k, "sp_book_preorder", (users[i], safe_slot, items))

        results, elapsed = race(guarded)
        # What has to hold: exactly one preorder id came back, the other seven
        # failed with the procedure's own message (not a deadlock or a timeout),
        # the slot counter is 1 of 1, and the database holds exactly one preorder
        # with its one item. Together that proves no seat was oversold and no
        # half-written booking was left behind.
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

        # Part 2. The same booking done the naive way in Python, with no lock and
        # no transaction around the read and the writes (autocommit is on, so each
        # statement commits on its own). The sleep widens the gap between the
        # check and the write so every client reads booked = 0 before anyone writes.
        # Part 2: unsafe read-check-write
        unsafe_slot = call(cur, "sp_add_slot", (stall_id, t0 + timedelta(hours=1), t0 + timedelta(hours=1, minutes=30), 1))
        slots.append(unsafe_slot)
        connected = threading.Barrier(N_CLIENTS)  # read only once every client is connected (connecting can outlast the sleep)

        def unsafe(i):
            """Book with a plain read then write (no lock), to show the race."""
            with sql_conn(autocommit=True) as c, c.cursor() as k:
                connected.wait()
                k.execute("SELECT booked, capacity FROM collection_slot WHERE slot_id = %s", (unsafe_slot,))  # no FOR UPDATE
                seen = k.fetchone()
                if seen["booked"] >= seen["capacity"]:
                    return "full"
                time.sleep(0.2)  # gap where every other client also reads booked = 0
                k.execute("INSERT INTO preorder (user_id, stall_id, slot_id, status) VALUES (%s, %s, %s, 'confirmed')",
                          (users[i], stall_id, unsafe_slot))
                k.execute("UPDATE collection_slot SET booked = booked + 1 WHERE slot_id = %s", (unsafe_slot,))
                return "booked"

        # The CHECK constraint (ck_slot_booked: booked BETWEEN 0 AND capacity) is the
        # last line of defence. UPDATE booked = booked + 1
        # is atomic per row, so the second increment would make booked = 2 > capacity
        # and ck_slot_booked rejects it. The seat is never oversold. But each client
        # had already committed its preorder INSERT, so seven preorders exist with
        # no seat behind them ("phantom" preorders). That is the reason the real
        # path does the check, the insert and the increment inside one locked
        # transaction: a constraint guards a single row, not a multi-step rule.
        # expected: all 8 insert a preorder, 1 UPDATE fits, 7 hit the CHECK, 7 phantom preorders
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
    # Child rows go first (preorder_item, then preorder, then the slot) because
    # of the foreign keys between them.
    finally:            # clean up even if an assertion failed
        if slots:
            marks = ",".join(["%s"] * len(slots))
            cur.execute(f"DELETE FROM preorder_item WHERE preorder_id IN (SELECT preorder_id FROM preorder WHERE slot_id IN ({marks}))", slots)
            cur.execute(f"DELETE FROM preorder WHERE slot_id IN ({marks})", slots)
            cur.execute(f"DELETE FROM collection_slot WHERE slot_id IN ({marks})", slots)
            print(f"cleaned up slots {slots} and their preorders")
        conn.close()


if __name__ == "__main__":
    main()
