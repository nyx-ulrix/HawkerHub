"""Benchmark: MariaDB vs MongoDB on HawkerHub's read models and write path.

    python bench/bench.py            # writes bench/results/latest.md and latest.json

3 warm-up runs, then N=30 timed runs per variant (p50 / p95 / mean in ms) on reused connections.
Sections: (a) leaderboard (b) stall page (c) proximity (d) text search (e) hygiene (f) writes.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bson import ObjectId
from pymongo import DESCENDING, WriteConcern

from hawkerhub import pipelines
from hawkerhub.db import mongo_db, sql_conn

# Method: each question is answered once the relational way and once the
# document way, on the same data, so the report compares like with like.
# Warm-up runs fill the buffer pool / WiredTiger cache and the query plan
# caches first, so the timed runs measure steady-state reads rather than
# the first cold disk read. p50 is the headline figure because a mean is
# pulled about by the odd slow run; p95 shows that tail.
N, WARMUPS = 30, 3
OUT = ROOT / "bench" / "results"
CENTRE_LAT, CENTRE_LON, RADIUS_M, LIMIT = 1.28036, 103.84479, 1500, 20   # Chinatown Complex, a dense area
QUERY = "chicken rice"

SQL_LEADERBOARD = ("SELECT stall_id, stall_name, review_count, raw_mean, bayesian_score FROM v_stall_scores "
                   "ORDER BY bayesian_score DESC LIMIT 20")
SQL_LEADERBOARD_MV = ("SELECT stall_id, stall_name, review_count, raw_mean, bayesian_score FROM mv_stall_scores "
                      "ORDER BY bayesian_score DESC LIMIT 20")
SQL_TEXT = ("SELECT stall_id, name, MATCH(name) AGAINST(%s IN BOOLEAN MODE) AS relevance FROM stall "
            "WHERE MATCH(name) AGAINST(%s IN BOOLEAN MODE) ORDER BY relevance DESC LIMIT 20")


def timed(fn, n: int = N, warmups: int = WARMUPS) -> dict:
    """Warm up, then time n runs of fn (which returns its row count); latency stats in ms."""
    for _ in range(warmups):
        fn()
    samples, returned = [], 0
    for _ in range(n):
        t0 = time.perf_counter()
        returned = fn()
        samples.append((time.perf_counter() - t0) * 1000)
    # Nearest-rank p95: with n = 30 this is the 29th fastest sample.
    samples.sort()
    return {"p50_ms": round(statistics.median(samples), 3), "p95_ms": round(samples[max(0, int(round(0.95 * n)) - 1)], 3),
            "mean_ms": round(statistics.fmean(samples), 3), "min_ms": round(samples[0], 3), "max_ms": round(samples[-1], 3),
            "n": n, "returned": returned}


def sql_rows(cur, sql: str, params=()) -> int:
    """Run a query, fetch every row and return the row count."""
    cur.execute(sql, params)
    rows = cur.fetchall()
    while cur.nextset():        # drain the extra result sets a CALL returns
        pass
    return len(rows)


def find_key(obj, key: str):
    """First value of `key` anywhere inside a nested explain document."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        obj = obj.values()
    elif not isinstance(obj, list):
        return None
    for v in obj:
        if (hit := find_key(v, key)) is not None:
            return hit
    return None


def mongo_explain_summary(explain: dict) -> dict:
    """Keys and docs examined, time and index used, from a MongoDB explain."""
    st = find_key(explain, "executionStats") or {}
    return {"totalDocsExamined": st.get("totalDocsExamined"), "totalKeysExamined": st.get("totalKeysExamined"),
            "executionTimeMillis": st.get("executionTimeMillis"), "nReturned": st.get("nReturned"),
            "index": find_key(explain, "indexName")}


def md_table(rows: list[dict], cols: list[str] | None = None) -> str:
    """Render rows as a Markdown table."""
    if not rows:
        return "_(no rows)_"
    cols = cols or list(rows[0])
    out = ["| " + " | ".join(cols) + " |", "|" + "|".join(["---"] * len(cols)) + "|"]
    for r in rows:
        out.append("| " + " | ".join("" if r.get(c) is None else str(r[c]) for c in cols) + " |")
    return "\n".join(out)


def stats_table(variants: dict[str, dict]) -> str:
    """Markdown table of the timing stats for each variant."""
    return md_table([{"variant": k, **v} for k, v in variants.items()], ["variant", "p50_ms", "p95_ms", "mean_ms", "returned"])


def faster(variants: dict[str, dict]) -> tuple[str, str, float]:
    """(fastest name, slowest name, slowest/fastest p50 ratio)."""
    ranked = sorted(variants.items(), key=lambda kv: kv[1]["p50_ms"])
    return ranked[0][0], ranked[-1][0], ranked[-1][1]["p50_ms"] / max(ranked[0][1]["p50_ms"], 1e-6)


def main() -> None:
    """Record data size, run (a) to (f), write JSON and Markdown."""
    sys.stdout.reconfigure(encoding="utf-8")
    conn = sql_conn(autocommit=True)
    cur = conn.cursor()
    db = mongo_db()
    reviews, profiles = db["reviews"], db["stall_profiles"]
    results: dict = {"run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "n": N, "warmups": WARMUPS}

    cur.execute("SELECT VERSION() AS v")
    results["env"] = {"mariadb": cur.fetchone()["v"], "mongodb": db.command("buildInfo")["version"],
                      "python": sys.version.split()[0]}
    counts = {}
    for t in ("hawker_centre", "stall", "stall_dish", "app_user", "rating", "stall_grade_history", "mv_stall_scores"):
        cur.execute(f"SELECT COUNT(*) AS n FROM {t}")
        counts[f"sql.{t}"] = cur.fetchone()["n"]
    for c in ("reviews", "stall_profiles", "centre_geo", "weather_readings"):
        counts[f"mongo.{c}"] = db[c].estimated_document_count()
    results["counts"] = counts
    print("data:", counts)

    # Four ways to get the same top 20: compute on read or read a precomputed
    # copy, in each store. This measures the read side of the denormalisation
    # trade-off; the write side is the refresh (sp_refresh_stall_scores) or the
    # profile rebuild that keeps the copy current.
    # (a) leaderboard: scores computed on read vs precomputed
    def mongo_live_leaderboard():
        """Leaderboard computed on read with the Bayesian pipeline."""
        rows = list(reviews.aggregate(pipelines.bayesian_scores()))
        rows.sort(key=lambda r: r["bayesian"], reverse=True)
        return len(rows[:20])

    a = {
        "SQL live view v_stall_scores": timed(lambda: sql_rows(cur, SQL_LEADERBOARD)),
        "SQL materialised mv_stall_scores": timed(lambda: sql_rows(cur, SQL_LEADERBOARD_MV)),
        "Mongo live aggregation (bayesian_scores + sort in Python)": timed(mongo_live_leaderboard),
        "Mongo pre-aggregated stall_profiles": timed(lambda: len(list(profiles.find({}, {"name": 1, "scores": 1})
                                                                      .sort("scores.bayesian", DESCENDING).limit(20)))),
    }
    results["a_leaderboard"] = a
    cur.execute("EXPLAIN " + SQL_LEADERBOARD)
    results["a_explain_sql"] = cur.fetchall()
    print("(a) done")

    # The page data the relational way (several queries, joins) against the one
    # stall_profiles document that embeds the same facts.
    # (b) stall page, for the stall with the most reviews (worst case for the SQL joins)
    busiest = profiles.find_one({}, {"_id": 1, "scores.review_count": 1}, sort=[("scores.review_count", DESCENDING)])
    sid = busiest["_id"]

    def sql_stall_page():
        """Build the stall page the relational way: four queries."""
        n = sql_rows(cur, "SELECT * FROM v_stall_directory WHERE stall_id = %s", (sid,))
        n += sql_rows(cur, "SELECT d.dish_id, d.name, sd.price, sd.is_signature FROM stall_dish sd JOIN dish d ON d.dish_id = sd.dish_id "
                           "WHERE sd.stall_id = %s AND sd.is_available = 1", (sid,))
        n += sql_rows(cur, "SELECT hygiene_grade, demerit_points, awarded_on FROM stall_grade_history WHERE stall_id = %s "
                           "ORDER BY awarded_on DESC", (sid,))
        n += sql_rows(cur, "SELECT r.rating_id, r.score, r.review_doc_id, r.created_at, u.display_name FROM rating r "
                           "JOIN app_user u ON u.user_id = r.user_id WHERE r.stall_id = %s ORDER BY r.created_at DESC LIMIT 5", (sid,))
        return n

    b = {
        "SQL: v_stall_directory + menu + grade history + 5 latest ratings (4 queries)": timed(sql_stall_page),
        "Mongo: one stall_profiles document": timed(lambda: 1 if profiles.find_one({"_id": sid}) else 0),
    }
    results["b_stall_page"] = b
    results["b_stall_id"] = sid
    print("(b) done")

    # The live near-me endpoint uses MariaDB's sp_stalls_near. The $geoNear
    # pipeline is run here only, as a benchmark of the 2dsphere alternative;
    # the app never calls it.
    # (c) proximity: stalls within 1.5 km, plus Mongo's explain
    geo_pipeline = pipelines.stalls_near(CENTRE_LON, CENTRE_LAT, RADIUS_M, LIMIT)
    c = {
        "SQL sp_stalls_near (ST_Distance_Sphere on hawker_centre.geom)": timed(
            lambda: sql_rows(cur, "CALL sp_stalls_near(%s, %s, %s, %s)", (CENTRE_LAT, CENTRE_LON, RADIUS_M, LIMIT))),
        "Mongo $geoNear on stall_profiles.location (2dsphere)": timed(lambda: len(list(profiles.aggregate(geo_pipeline)))),
    }
    results["c_proximity"] = c
    results["c_explain_mongo"] = mongo_explain_summary(
        db.command("explain", {"aggregate": "stall_profiles", "pipeline": geo_pipeline, "cursor": {}}, verbosity="executionStats"))
    print("(c) done")

    # (d) text search: stall names (SQL) vs review text (Mongo), each store's own text
    text_pipeline = pipelines.text_search(QUERY)
    d = {
        "SQL MATCH(name) AGAINST('chicken rice' IN BOOLEAN MODE) on stall": timed(lambda: sql_rows(cur, SQL_TEXT, (QUERY, QUERY))),
        "Mongo $text on reviews (title/body/dish_tags, weighted)": timed(lambda: len(list(reviews.aggregate(text_pipeline)))),
    }
    results["d_text"] = d
    cur.execute("EXPLAIN " + SQL_TEXT, (QUERY, QUERY))
    results["d_explain_sql"] = cur.fetchall()
    results["d_explain_mongo"] = mongo_explain_summary(
        db.command("explain", {"aggregate": "reviews", "pipeline": text_pipeline, "cursor": {}}, verbosity="executionStats"))
    print("(d) done")

    # (e) hygiene vs sentiment: every rating (SQL) vs per-stall averages (Mongo)
    e = {
        "SQL v_hygiene_vs_sentiment (stall JOIN rating, MEDIAN window)": timed(lambda: sql_rows(cur, "SELECT * FROM v_hygiene_vs_sentiment")),
        "Mongo hygiene_vs_sentiment() on stall_profiles": timed(lambda: len(list(profiles.aggregate(pipelines.hygiene_vs_sentiment())))),
    }
    results["e_hygiene"] = e
    print("(e) done")

    # Writes are timed one by one (not as a batch) because that is how the app
    # writes: one review per request. Stalls the user has not rated are picked
    # so every SQL call is a real INSERT, not the cheaper update branch of the
    # upsert, and the asserts stop the run rather than touch real reviews.
    # (f) writes: one user rates 200 unrated stalls (always an insert), then everything is deleted
    cur.execute("SELECT user_id FROM app_user ORDER BY user_id LIMIT 1")
    uid = cur.fetchone()["user_id"]
    cur.execute("SELECT stall_id FROM stall WHERE stall_id NOT IN (SELECT stall_id FROM rating WHERE user_id = %s) "
                "ORDER BY stall_id LIMIT 200", (uid,))
    stall_ids = [r["stall_id"] for r in cur.fetchall()]
    assert len(stall_ids) == 200, "need 200 unrated stalls for the write benchmark"
    existing = {d["stall_id"] for d in reviews.find({"user_id": uid, "stall_id": {"$in": stall_ids}}, {"stall_id": 1})}
    assert not existing, f"user {uid} already has review docs for {sorted(existing)[:5]}..."

    def sql_writes():
        """Per-write times (ms) of 200 sp_upsert_rating calls."""
        ids, samples = [], []
        for s in stall_ids:
            t0 = time.perf_counter()
            cur.execute("CALL sp_upsert_rating(%s, %s, 4, NULL, @rid)", (uid, s))
            while cur.nextset():
                pass
            samples.append((time.perf_counter() - t0) * 1000)
            cur.execute("SELECT @rid AS v")
            ids.append(cur.fetchone()["v"])
        cur.execute("DELETE FROM rating WHERE rating_id IN (" + ",".join(["%s"] * len(ids)) + ")", ids)
        assert cur.rowcount == 200
        return samples

    # w=majority waits until the write is acknowledged as durable, the closest
    # match to a committed SQL transaction, so neither side gets a free ride.
    majority = reviews.with_options(write_concern=WriteConcern(w="majority"))   # durable, like a SQL commit

    def mongo_writes():
        """Per-write times (ms) of 200 majority review inserts."""
        ids, samples = [], []
        for s in stall_ids:
            doc = {"_id": ObjectId(), "stall_id": s, "user_id": uid, "rating_ref": None, "score": 4, "title": None,
                   "body": "Benchmark review body, deleted right after the run.", "language": "en", "dish_tags": [],
                   "photos": [], "replies": [], "edit_history": [], "helpful_votes": 0, "source": "user",
                   "created_at": datetime.now(timezone.utc), "updated_at": None}
            t0 = time.perf_counter()
            majority.insert_one(doc)
            samples.append((time.perf_counter() - t0) * 1000)
            ids.append(doc["_id"])
        assert majority.delete_many({"_id": {"$in": ids}}).deleted_count == 200
        return samples

    def write_stats(samples: list[float]) -> dict:
        """Latency stats plus total time and writes per second."""
        s = sorted(samples)
        return {"p50_ms": round(statistics.median(s), 3), "p95_ms": round(s[int(round(0.95 * len(s))) - 1], 3),
                "mean_ms": round(statistics.fmean(s), 3), "total_ms": round(sum(s), 1),
                "rows_per_s": round(len(s) / (sum(s) / 1000), 1), "returned": len(s)}

    f = {"SQL: 200 x CALL sp_upsert_rating (autocommit, one row each)": write_stats(sql_writes()),
         "Mongo: 200 x reviews.insert_one (w=majority)": write_stats(mongo_writes())}
    results["f_writes"] = f
    print("(f) done")

    conn.close()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "latest.json").write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
    (OUT / "latest.md").write_text(render(results), encoding="utf-8")
    print(f"wrote {OUT / 'latest.md'} and latest.json")
    print(render(results))


def render(r: dict) -> str:
    """The Markdown report for bench/results/latest.md."""
    cnt, env = r["counts"], r["env"]
    a, b, c, d, e, f = (r[k] for k in ("a_leaderboard", "b_stall_page", "c_proximity", "d_text", "e_hygiene", "f_writes"))
    cx, dx = r["c_explain_mongo"], r["d_explain_mongo"]

    def ratio_line(variants):
        """Fastest vs slowest variant in one sentence."""
        fast, slow, k = faster(variants)
        return f"**{fast}** is the fastest at p50 {variants[fast]['p50_ms']} ms; **{slow}** is {k:.1f}x slower at {variants[slow]['p50_ms']} ms."

    a_view, a_mv = a["SQL live view v_stall_scores"], a["SQL materialised mv_stall_scores"]
    a_live, a_pre = a["Mongo live aggregation (bayesian_scores + sort in Python)"], a["Mongo pre-aggregated stall_profiles"]
    b_sql, b_mongo = list(b.values())
    c_sql, c_mongo = list(c.values())
    d_sql, d_mongo = list(d.values())
    e_sql, e_mongo = list(e.values())
    f_sql, f_mongo = list(f.values())
    sql_explain_key = (r["d_explain_sql"][0].get("key") if r["d_explain_sql"] else None) or "no index"

    return f"""# HawkerHub benchmark — MariaDB vs MongoDB

Run at {r['run_at']} on MariaDB {env['mariadb']} and MongoDB {env['mongodb']} (single-node replica set), Python {env['python']}.
Each variant: {r['warmups']} warm-up runs, then N = {r['n']} timed runs with `time.perf_counter`; p50 / p95 / mean in milliseconds.
One connection per database is opened before timing starts, so the figures are query latency only.

## Data size

| store | table / collection | rows / docs |
|---|---|---|
""" + "\n".join(f"| {'MariaDB' if k.startswith('sql') else 'MongoDB'} | `{k.split('.', 1)[1]}` | {v:,} |" for k, v in cnt.items()) + f"""

## (a) Bayesian leaderboard, top 20

Same formula on both sides: `(n * mean + 5 * C) / (n + 5)` with C = global mean score.

{stats_table(a)}

{ratio_line(a)}
Reading from a precomputed table is the win on both stores: `mv_stall_scores` at {a_mv['p50_ms']} ms and `stall_profiles` at
{a_pre['p50_ms']} ms simply walk an index on the score (`ix_mv_bayesian`, `ix_bayesian`) and stop after 20 rows, whereas the
live `v_stall_scores` view ({a_view['p50_ms']} ms) has to aggregate all {cnt['sql.rating']:,} ratings, join {cnt['sql.stall']:,}
stalls and sort before it can take the first 20, and the live Mongo pipeline ({a_live['p50_ms']} ms) does the same group over
{cnt['mongo.reviews']:,} review docs plus a `$setWindowFields` pass for the global mean and then sorts in Python. The live view
is {a_view['p50_ms'] / max(a_mv['p50_ms'], 1e-6):.1f}x the materialised table and the live pipeline is
{a_live['p50_ms'] / max(a_pre['p50_ms'], 1e-6):.1f}x the pre-aggregated document, which is the cost the change-stream worker
pays once per write so that every read does not.

EXPLAIN of the live view query:

{md_table(r['a_explain_sql'])}

## (b) Stall page read (stall {r['b_stall_id']}, the stall with the most reviews)

{stats_table(b)}

{ratio_line(b)}
The relational page needs four round trips (`v_stall_directory`, the menu join, the grade history, the five latest ratings
joined to `app_user`) and `v_stall_directory` itself pulls the Bayesian view and three correlated sub-queries per row. The
document read is one `_id` lookup that returns the same facts already embedded (menu, hygiene, scores, five recent reviews),
so it costs {b_mongo['p50_ms']} ms against {b_sql['p50_ms']} ms — the textbook case for a denormalised read model, paid for by
the rebuild on every review event and by the `source_version` guard that keeps stale rebuilds out.

## (c) Proximity: stalls within {RADIUS_M} m of ({CENTRE_LAT}, {CENTRE_LON}), limit {LIMIT}

{stats_table(c)}

{ratio_line(c)}
`sp_stalls_near` filters with `ST_Distance_Sphere(h.geom, POINT(...)) <= radius`, which MariaDB cannot serve from the SPATIAL
index (a function of the column is not a bounding-box predicate), so it evaluates the distance for every active stall's
centre and sorts; with only {cnt['sql.hawker_centre']} distinct centre points feeding {cnt['sql.stall']:,} stalls that costs
{c_sql['p50_ms']} ms. `$geoNear` walks the 2dsphere index `{cx['index']}` (totalKeysExamined = {cx['totalKeysExamined']},
totalDocsExamined = {cx['totalDocsExamined']}, executionTimeMillis = {cx['executionTimeMillis']} on the server) but must
compute and distance-sort every hit inside the radius (nReturned = {cx['nReturned']}) before the `$limit` {LIMIT} applies, and
returns the fuller document; it costs {c_mongo['p50_ms']} ms. At this data size the {'SQL procedure' if c_sql['p50_ms'] <= c_mongo['p50_ms'] else 'Mongo pipeline'} is
ahead by {abs(c_sql['p50_ms'] - c_mongo['p50_ms']):.2f} ms; the SQL cost grows with the number of stalls (every row is
scanned), the Mongo cost with the number of hits inside the radius, so the index-backed `$geoNear` is the one that keeps its
latency as the directory grows.

Mongo explain (executionStats) for the `$geoNear` pipeline: {json.dumps(cx)}

## (d) Text search: "{QUERY}"

{stats_table(d)}

{ratio_line(d)}
The two queries answer different questions on purpose: MariaDB searches {cnt['sql.stall']:,} stall *names* through the InnoDB
FULLTEXT index `{sql_explain_key}` (see EXPLAIN below) and returns stalls; MongoDB searches {cnt['mongo.reviews']:,} review
*bodies/titles/dish tags* through the weighted text index `{dx['index']}` (totalKeysExamined = {dx['totalKeysExamined']},
totalDocsExamined = {dx['totalDocsExamined']}, nReturned = {dx['nReturned']}, executionTimeMillis = {dx['executionTimeMillis']})
and returns reviews ranked by `textScore`. MariaDB comes back in {d_sql['p50_ms']} ms and MongoDB in {d_mongo['p50_ms']} ms;
the Mongo side examines every matching review before sorting by score, so its cost scales with how common the words are in the
corpus, not with the collection size.

EXPLAIN of the MariaDB query:

{md_table(r['d_explain_sql'])}

Mongo explain (executionStats) for the `$text` pipeline: {json.dumps(dx)}

## (e) Hygiene grade vs community sentiment

{stats_table(e)}

{ratio_line(e)}
`v_hygiene_vs_sentiment` joins every graded stall to its ratings ({cnt['sql.rating']:,} rows), computes a `MEDIAN()` window
per grade and then groups, all live, in {e_sql['p50_ms']} ms. The Mongo twin never touches the reviews: it groups the
{cnt['mongo.stall_profiles']:,} `stall_profiles` documents by `hygiene.grade` using the per-stall `raw_mean` and
`review_count` that the worker already computed, so it is a {cnt['mongo.stall_profiles']:,}-document scan with no join
({e_mongo['p50_ms']} ms). The SQL version is the more precise one (it also returns the standard deviation and the true median),
the Mongo version is the cheaper one; which is "right" depends on whether the analysis must see the latest review or may lag
by one change-stream debounce.

## (f) Write throughput: 200 single-row writes

{md_table([{"variant": k, **v} for k, v in f.items()], ["variant", "p50_ms", "p95_ms", "mean_ms", "total_ms", "rows_per_s"])}

Per-row latency of one committed write; the rows/docs were deleted again afterwards.
{ratio_line(f)}
Each `sp_upsert_rating` call is one autocommitted InnoDB transaction that checks two foreign keys, the `(user_id, stall_id)`
unique key and the score CHECK, then fsyncs the redo log; each `insert_one` with `w: "majority"` runs the `$jsonSchema`
validator and the partial unique index and waits for the journal on the single member. At {f_sql['rows_per_s']:.0f} rows/s
versus {f_mongo['rows_per_s']:.0f} docs/s the two are in the same band; the app pays both on every review (SQL first, then
Mongo), so the user-visible write cost is roughly their sum ({f_sql['p50_ms'] + f_mongo['p50_ms']:.2f} ms at p50).
"""


if __name__ == "__main__":
    main()
