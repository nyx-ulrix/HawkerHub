"""A demo session can read and sign in, but every write is refused with DEMO_READ_ONLY.

    python tests/test_demo.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import create_app  # noqa: E402

c = create_app().test_client()
user = c.post("/api/auth/demo", json={"role": "admin"}).get_json()["user"]
assert user["role"] == "admin", user
assert c.get("/api/meta").status_code == 200
for method, url in (("PUT", "/api/stalls/1/favourite"), ("POST", "/api/admin/dishes"), ("POST", "/api/insights/refresh")):
    r = c.open(url, method=method, json={})
    assert r.status_code == 403 and r.get_json()["code"] == "DEMO_READ_ONLY", (url, r.status_code, r.get_data(as_text=True))
assert c.post("/api/auth/logout").status_code == 200
# The seed password is public, so a password login to a demo account is read-only too.
assert c.post("/api/auth/login", json={"email": "demo@hawkerhub.sg", "password": "hawker123"}).get_json()["user"]["demo"] is True
assert c.post("/api/stalls/1/review", json={"score": 5, "body": "x"}).get_json()["code"] == "DEMO_READ_ONLY"
print("PASS demo session: reads work, writes refused with DEMO_READ_ONLY, logout allowed")
