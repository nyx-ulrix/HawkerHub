"""Create a pinned, labelled snapshot ("version") of every managed database in the Deployer project.

    set DEPLOYER_TOKEN=<access token>          # a user session token (API keys are refused on backup routes)
    python scripts/deployer_snapshot.py --label hawkerhub-m1

The token is the `access_token` the dashboard holds after sign-in (POST /v1/auth/refresh with the
session cookie returns a fresh one). Deployer URL and project id default to this project's.
"""

from __future__ import annotations

import argparse
import os
import sys
import time

import requests

DEFAULT_URL = "http://localhost:8080/v1"
DEFAULT_PROJECT = "1d79c642-38fb-449a-8cdb-30bde96ef3c6"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--url", default=os.environ.get("DEPLOYER_URL", DEFAULT_URL))
    ap.add_argument("--project", default=os.environ.get("DEPLOYER_PROJECT", DEFAULT_PROJECT))
    ap.add_argument("--timeout", type=int, default=600, help="seconds to wait per snapshot job")
    args = ap.parse_args()
    token = os.environ.get("DEPLOYER_TOKEN")
    if not token:
        print("DEPLOYER_TOKEN is not set", file=sys.stderr)
        return 2

    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {token}"
    base = f"{args.url}/projects/{args.project}"
    sources = s.get(f"{base}/data-sources", timeout=30)
    sources.raise_for_status()
    managed = [d for d in sources.json() if d.get("mode") == "managed" and not d.get("deleted_at")]
    if not managed:
        print("no managed data sources in this project", file=sys.stderr)
        return 1

    failures = 0
    for ds in managed:
        r = s.post(f"{base}/data-sources/{ds['id']}/backups", json={"label": args.label}, timeout=30)
        if r.status_code >= 400:
            print(f"{ds['name']}: {r.status_code} {r.text}")
            failures += 1
            continue
        job, backup_id = r.json()["job"], r.json()["backup_id"]
        deadline = time.time() + args.timeout
        while job["status"] in ("queued", "running") and time.time() < deadline:
            time.sleep(2)
            job = s.get(f"{base}/jobs/{job['id']}", timeout=30).json()
        if job["status"] != "succeeded":
            print(f"{ds['name']}: snapshot job {job['status']}: {job.get('error') or job.get('message')}")
            failures += 1
            continue
        s.patch(f"{base}/data-sources/{ds['id']}/backups/{backup_id}", json={"pinned": True}, timeout=30).raise_for_status()
        backup = next(b for b in s.get(f"{base}/data-sources/{ds['id']}/backups", timeout=30).json() if b["id"] == backup_id)
        size = backup.get("size_bytes") or 0
        print(f"{ds['name']} ({ds['engine']}): version {backup_id} '{args.label}' pinned, {size / 1e6:.2f} MB, "
              f"row counts: {backup.get('row_counts')}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
