"""Save the HawkerHub schema, procedures, views, MongoDB collections, pipelines and verification
queries as notebooks in the Deployer project's Query tab (folder "HawkerHub"), one cell per statement.

    set DEPLOYER_TOKEN=<access token>      # user session token (developer+ on the project)
    python scripts/deployer_snippets.py    # creates or updates the notebooks

Sources: sql/01_schema.sql (split by section), mongo/01_collections.js, hawkerhub/pipelines.py,
plus a set of verification queries. Re-running updates the existing notebooks (new versions).
"""

from __future__ import annotations

import json
import os
import re
import sys
import uuid
from pathlib import Path

import requests
import sqlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from hawkerhub import pipelines  # noqa: E402
from scripts.snippet_docs import DOCS, INTRO  # noqa: E402

URL = os.environ.get("DEPLOYER_URL", "http://localhost:8080/v1")
PROJECT = os.environ.get("DEPLOYER_PROJECT", "1d79c642-38fb-449a-8cdb-30bde96ef3c6")
FOLDER = "HawkerHub"


OBJECT_RE = re.compile(r"CREATE (?:OR REPLACE )?(?:TABLE|PROCEDURE|VIEW)\s+(\w+)|createCollection\(\"(\w+)\"", re.I)


def comment(text: str, kind: str) -> str:
    prefix = "// " if kind == "nosql" else "-- "
    return "\n".join(prefix + line if line else prefix.strip() for line in text.strip().splitlines())


def documented(name: str, kind: str, cells: list[str]) -> list[str]:
    """Prepend the notebook intro as its own cell and each object's explanation to its cell."""
    out = [comment(INTRO[name], kind)] if name in INTRO else []
    for c in cells:
        m = OBJECT_RE.search(c)
        obj = (m.group(1) or m.group(2)) if m else None
        doc = DOCS.get(obj) if obj else None
        out.append((comment(doc, kind) + "\n" + c.strip()) if doc else c.strip())
    return out


def notebook(cells: list[str]) -> str:
    return json.dumps({"cells": [{"id": uuid.uuid4().hex[:8], "text": c.strip()} for c in cells if c.strip()]})


def sql_sections() -> dict[str, list[str]]:
    """Split sql/01_schema.sql into the file's numbered sections, one statement per cell."""
    text = (ROOT / "sql" / "01_schema.sql").read_text(encoding="utf-8")
    parts = re.split(r"\n-- =+\n-- (\d)\. ([A-Z][A-Z ,&()]+?)\s*(?:\(.*?\))?\n-- =+\n", text)
    sections: dict[str, list[str]] = {}
    for i in range(1, len(parts), 3):
        title = f"{parts[i]}. {parts[i + 1].strip().title()}"
        stmts = [s for s in sqlparse.split(parts[i + 2]) if s.strip()]
        sections[title] = ["\n".join(stmts)] if title.startswith("1.") else stmts   # teardown reads best as one cell
    return sections


def mongo_cells() -> list[str]:
    """One cell per collection block of mongo/01_collections.js."""
    text = (ROOT / "mongo" / "01_collections.js").read_text(encoding="utf-8")
    blocks = re.split(r"\n(?=// -{10,} \w)", text)
    return [b for b in blocks if "db." in b]


def pipeline_cells() -> list[str]:
    from datetime import datetime

    def js(pipeline) -> str:
        return json.dumps(pipeline, indent=2, default=lambda d: {"$date": d.isoformat()})

    return [
        "// Bayesian score per stall — twin of the SQL view v_stall_scores\n"
        f"db.reviews.aggregate({js(pipelines.bayesian_scores())}).sort({{bayesian: -1}}).limit(20)",
        "// Hygiene grade vs sentiment — twin of v_hygiene_vs_sentiment\n"
        f"db.stall_profiles.aggregate({js(pipelines.hygiene_vs_sentiment())})",
        "// Stalls within 1500 m of Maxwell Food Centre — twin of sp_stalls_near()\n"
        f"db.stall_profiles.aggregate({js(pipelines.stalls_near(103.84479, 1.28036, 1500, 20))})",
        "// Weighted text search on reviews — twin of MATCH ... AGAINST\n"
        f"db.reviews.aggregate({js(pipelines.text_search('chicken rice', 20))})",
        "// Rainfall per hour from the time-series collection\n"
        f"db.weather_readings.aggregate({js(pipelines.rainfall_by_hour(datetime(2026, 9, 21), datetime(2026, 9, 22)))})",
        "// A stall profile document (denormalised read model)\ndb.stall_profiles.find({\"scores.review_count\": {$gt: 20}}).limit(1)",
        "// Reviews with nested replies\ndb.reviews.find({\"replies.0.replies.0\": {$exists: true}}).limit(3)",
    ]


VERIFY_SQL = [
    "-- Row counts per table\nSELECT table_name, table_rows FROM information_schema.tables WHERE table_schema = DATABASE() ORDER BY table_name;",
    "-- Constraint inventory (PK, FK, UNIQUE, CHECK)\nSELECT table_name, constraint_name, constraint_type FROM information_schema.table_constraints WHERE table_schema = DATABASE() ORDER BY table_name, constraint_type;",
    "-- Routines and views\nSELECT routine_name, routine_type FROM information_schema.routines WHERE routine_schema = DATABASE();\nSELECT table_name FROM information_schema.views WHERE table_schema = DATABASE();",
    "-- Does hygiene track sentiment?\nSELECT * FROM v_hygiene_vs_sentiment;",
    "-- Window-function leaderboard\nSELECT stall_name, centre_name, bayesian_score, rank_in_centre, rank_overall, percentile, vs_centre_mean FROM v_stall_rank_in_centre ORDER BY rank_overall LIMIT 20;",
    "-- Recursive cuisine tree\nSELECT breadcrumb, depth FROM v_cuisine_tree ORDER BY breadcrumb;",
    "-- Centres open/closed today\nSELECT name, status, reason, next_closure_on FROM v_centre_status_today ORDER BY status, name;",
    "-- Materialised leaderboard vs live view\nSELECT * FROM mv_stall_scores ORDER BY bayesian_score DESC LIMIT 10;\nSELECT * FROM v_stall_scores ORDER BY bayesian_score DESC LIMIT 10;",
    "-- Spatial: stalls within 1500 m of Maxwell Food Centre\nCALL sp_stalls_near(1.28036, 103.84479, 1500, 20);",
    "-- Recursive descendants of cuisine 1 (Chinese)\nCALL sp_cuisine_descendants(1);",
    "-- Full-text search on stall names\nSELECT stall_id, name, MATCH(name) AGAINST('chicken rice' IN BOOLEAN MODE) AS relevance FROM stall WHERE MATCH(name) AGAINST('chicken rice' IN BOOLEAN MODE) ORDER BY relevance DESC LIMIT 20;",
    "-- Guarded booking (needs a real slot id and user id; fails with 'Slot is full' when oversold)\n-- CALL sp_book_preorder('11111111-1111-4111-8111-111111111111', 1, '[{\"dish_id\": 1, \"quantity\": 2}]', @preorder_id); SELECT @preorder_id;",
    "-- Negative tests: each MUST fail\n-- INSERT INTO stall (centre_id, unit_number, name, hygiene_grade) VALUES (1, '99-99', 'Bad Grade', 'E');          -- ck_stall_grade\n-- INSERT INTO hawker_centre (nea_dataset_ref, name, latitude, longitude, geom) VALUES ('X', 'Swapped', 103.8, 1.3, POINT(1.3, 103.8)); -- ck_centre_lat_sg\n-- UPDATE collection_slot SET booked = capacity + 1 WHERE slot_id = 1;                                        -- ck_slot_booked\n-- CALL sp_add_closure(1, '2026-12-07', '2026-12-09', 'cleaning', NULL, @id);                                   -- overlaps -> SIGNAL 45000",
]


def main() -> int:
    token = os.environ.get("DEPLOYER_TOKEN")
    if not token:
        print("DEPLOYER_TOKEN is not set", file=sys.stderr)
        return 2
    s = requests.Session()
    s.headers["Authorization"] = f"Bearer {token}"
    base = f"{URL}/projects/{PROJECT}"
    sources = {d["kind"]: d["id"] for d in s.get(f"{base}/data-sources", timeout=30).json() if d.get("mode") == "managed"}
    existing = {q["name"]: q for q in s.get(f"{base}/saved-queries", timeout=30).json()}

    docs: list[tuple[str, str, str | None, list[str]]] = []  # (name, kind, source, cells)
    for title, cells in sql_sections().items():
        docs.append((f"SQL {title}", "sql", sources.get("sql"), cells))
    docs.append(("SQL 5. Verification Queries", "sql", sources.get("sql"), VERIFY_SQL))
    docs.append(("MongoDB 1. Collections, Validators & Indexes", "nosql", sources.get("nosql"), mongo_cells()))
    docs.append(("MongoDB 2. Aggregation Pipelines", "nosql", sources.get("nosql"), pipeline_cells()))

    for name, kind, source, cells in docs:
        cells = documented(name, kind, cells)
        body = {"name": name, "folder": FOLDER, "query_text": notebook(cells), "data_source_id": source, "kind": kind,
                "message": "HawkerHub build scripts"}
        if name in existing:
            body["version"] = existing[name]["version"]
            r = s.patch(f"{base}/saved-queries/{existing[name]['id']}", json=body, timeout=30)
        else:
            r = s.post(f"{base}/saved-queries", json=body, timeout=30)
        if r.status_code >= 400:
            print(f"FAILED {name}: {r.status_code} {r.text[:200]}")
            return 1
        print(f"{'updated' if name in existing else 'created'}: {name} ({len(cells)} cells)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
