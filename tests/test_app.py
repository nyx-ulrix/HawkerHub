"""Smoke test of the web app through Flask's test client (no server needed).

Every public page must render, unknown pages must 404, and a member must be able to post,
edit and delete a review: the cross-store write path (MariaDB rating row first, then the
MongoDB review document, linked both ways). Everything created is deleted again.

    python tests/test_app.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402
from hawkerhub.db import mongo_db, sql_conn  # noqa: E402

DEMO_ID = "11111111-1111-4111-8111-111111111111"


def one(query: str, params=()) -> dict | None:
    with sql_conn() as conn, conn.cursor() as cur:
        cur.execute(query, params)
        return cur.fetchone()


def main() -> None:
    app = create_app()
    app.testing = True
    client = app.test_client()

    st = one("SELECT s.stall_id, s.centre_id FROM stall s WHERE s.is_active = 1 AND NOT EXISTS "
             "(SELECT 1 FROM rating r WHERE r.stall_id = s.stall_id AND r.user_id = %s) ORDER BY s.stall_id LIMIT 1",
             (DEMO_ID,))
    sid, cid = st["stall_id"], st["centre_id"]
    pages = ["/", "/?q=laksa", "/?q=", "/?q=chicken+rice&sort=price", "/?cuisine=1&grade=A&open=1",
             "/?address=069184&radius=1000", "/?lat=1.28036&lon=103.84479&radius=1000",
             f"/centres/{cid}", f"/centres/{cid}?sort=reviews", f"/stalls/{sid}", f"/stalls/{sid}/slots",
             "/search?q=laksa", "/analytics", "/analytics/hygiene", "/analytics/top", "/analytics/centres",
             "/analytics/weather", "/login", "/register"]
    for page in pages:
        r = client.get(page)
        assert r.status_code == 200, (page, r.status_code)
    print(f"PASS {len(pages)} pages render (200)")
    for page in ("/analytics/nope", "/stalls/99999999", "/centres/99999999"):
        assert client.get(page).status_code == 404, page
    print("PASS unknown pages return 404")

    home = client.get("/?q=laksa").get_data(as_text=True)
    assert "stall(s) for" in home and "/stalls/" in home, "search returned no stalls for 'laksa'"
    near = client.get("/?address=069184&radius=1000").get_data(as_text=True)
    assert "Within 1000 m of 069184" in near, "near-me search did not resolve a postal code"
    print("PASS stall search and near-me search return results")

    r = client.post("/login", data={"email": "demo@hawkerhub.sg", "password": "hawker123"})
    assert r.status_code == 302, r.status_code
    oid = None
    try:
        r = client.post(f"/stalls/{sid}/review", data={"score": "4", "title": "smoke test", "body": "first visit, solid"})
        assert r.status_code == 302, r.status_code
        row = one("SELECT rating_id, score, review_doc_id FROM rating WHERE user_id = %s AND stall_id = %s", (DEMO_ID, sid))
        assert row and row["review_doc_id"], "rating row missing after posting a review"
        from bson import ObjectId
        oid = ObjectId(row["review_doc_id"])
        doc = mongo_db()["reviews"].find_one({"_id": oid})
        assert doc and doc["rating_ref"] == row["rating_id"] and doc["score"] == 4, "review document not linked both ways"
        print(f"PASS review posted: rating {row['rating_id']} <-> document {oid}")

        client.post(f"/stalls/{sid}/review", data={"score": "5", "title": "smoke test", "body": "second visit, better"})
        doc = mongo_db()["reviews"].find_one({"_id": oid})
        row = one("SELECT score FROM rating WHERE user_id = %s AND stall_id = %s", (DEMO_ID, sid))
        assert doc["score"] == 5 and row["score"] == 5 and len(doc["edit_history"]) == 1, "edit not applied to both stores"
        print("PASS review edited in both stores, edit history kept")

        page = client.get(f"/stalls/{sid}").get_data(as_text=True)
        assert "second visit, better" in page and re.search(r"reviews/[0-9a-f]{24}/delete", page)
        print("PASS the stall page shows the review")
    finally:
        if oid is not None:
            r = client.post(f"/reviews/{oid}/delete")
            assert r.status_code == 302, r.status_code
    assert mongo_db()["reviews"].find_one({"_id": oid}) is None
    assert one("SELECT 1 AS x FROM rating WHERE user_id = %s AND stall_id = %s", (DEMO_ID, sid)) is None
    print("PASS review deleted from both stores")
    print("ALL APP CHECKS PASSED")


if __name__ == "__main__":
    main()
