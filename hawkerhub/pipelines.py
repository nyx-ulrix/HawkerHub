"""MongoDB aggregation pipelines, the NoSQL twins of the SQL views.

Each function only builds the stage list; callers run it with collection.aggregate(...).

Keeping the builders as plain functions that return lists means the same pipeline can be run by the API,
the worker, the benchmark and the tests (mongo/02_pipelines.js holds the same pipelines for mongosh).
Each pipeline mirrors a SQL view or procedure in sql/01_schema.sql, so the report can compare how the
relational and the document model answer the same question.
"""

from __future__ import annotations

PRIOR_M = 5  # m: each stall starts with 5 imaginary reviews at the site-wide mean
# Why Bayesian: a stall with one 5-star review would otherwise outrank a stall with 200 reviews averaging
# 4.8. The prior pulls small samples towards the site-wide mean C; with many reviews the stall's own mean
# dominates. The same m is used by v_stall_scores in SQL, so both stores rank stalls the same way.


def bayesian_scores(stall_ids: list[int] | None = None) -> list[dict]:
    """Per-stall raw mean, Bayesian score and histogram, like v_stall_scores; None = all stalls."""
    pipeline: list[dict] = [
        # Stage 1, $group: one document per stall; n1..n5 count reviews per star rating
        # (a conditional sum, the same trick as SUM(score = k) in SQL). score_sum is kept for stage 2.
        {
            "$group": {
                "_id": "$stall_id",
                "review_count": {"$sum": 1},
                "score_sum": {"$sum": "$score"},
                "raw_mean": {"$avg": "$score"},
                **{f"n{k}": {"$sum": {"$cond": [{"$eq": ["$score", k]}, 1, 0]}} for k in range(1, 6)},
            }
        },
        # Stage 2, $setWindowFields: site-wide totals on every stall, like SUM(...) OVER () in SQL
        # No partitionBy and an unbounded window, so every stall document sees the same grand totals.
        {
            "$setWindowFields": {
                "output": {
                    "total_sum": {"$sum": "$score_sum", "window": {"documents": ["unbounded", "unbounded"]}},
                    "total_n": {"$sum": "$review_count", "window": {"documents": ["unbounded", "unbounded"]}},
                }
            }
        },
        # Stage 3, $project: the final shape. Rounded in the database so every caller shows the same digits.
        {
            "$project": {
                "_id": 1,
                "review_count": 1,
                "raw_mean": {"$round": ["$raw_mean", 2]},
                # (n * mean + m * C) / (n + m), C = total_sum / total_n
                "bayesian": {"$round": [{"$divide": [
                    {"$add": [{"$multiply": ["$review_count", "$raw_mean"]},
                              {"$multiply": [PRIOR_M, {"$divide": ["$total_sum", "$total_n"]}]}]},
                    {"$add": ["$review_count", PRIOR_M]},
                ]}, 3]},
                "histogram": {"5": "$n5", "4": "$n4", "3": "$n3", "2": "$n2", "1": "$n1"},
            }
        },
    ]
    # filter after the window so the global mean still covers all reviews
    # Inserted at index 2, between the window stage and the projection. Filtering first would be cheaper,
    # but C would then be the mean of just the requested stalls and the scores would change with the request.
    if stall_ids:
        pipeline.insert(2, {"$match": {"_id": {"$in": stall_ids}}})
    return pipeline


def hygiene_vs_sentiment() -> list[dict]:
    """Twin of v_hygiene_vs_sentiment: per grade, stalls, reviews and review-weighted mean score.

    Runs on stall_profiles, not reviews: the profile already holds each stall's grade (copied from SQL)
    and its review count and mean, so no join is needed. The mean is weighted by review count
    (sum of mean * count / total count), so it equals the mean over all reviews of that grade rather
    than an average of stall averages. Note that grades and ratings in this project are generated data
    with a built-in grade effect (etl/load.py), so the pattern this shows is by construction.
    """
    return [
        # stalls without a grade or without reviews would add nothing (or divide by zero) to the means
        {"$match": {"hygiene.grade": {"$ne": None}, "scores.review_count": {"$gt": 0}}},
        {
            "$group": {
                "_id": "$hygiene.grade",
                "stalls": {"$sum": 1},
                "ratings": {"$sum": "$scores.review_count"},
                "weighted_sum": {"$sum": {"$multiply": ["$scores.raw_mean", "$scores.review_count"]}},
                "mean_demerits": {"$avg": "$hygiene.demerit_points"},
            }
        },
        {
            "$project": {
                "hygiene_grade": "$_id", "_id": 0, "stalls": 1, "ratings": 1,
                "mean_score": {"$round": [{"$divide": ["$weighted_sum", "$ratings"]}, 3]},
                "mean_demerits": {"$round": ["$mean_demerits", 2]},
            }
        },
        {"$sort": {"hygiene_grade": 1}},
    ]


def stalls_near(lon: float, lat: float, radius_m: int, limit: int = 20) -> list[dict]:
    """Twin of sp_stalls_near(): nearest stalls first, with distance in metres.

    Benchmark only (bench/bench.py): the live near-me endpoint calls sp_stalls_near in MariaDB.
    $geoNear must be the first stage and uses the 2dsphere index ix_geo on stall_profiles.location;
    spherical=True gives distances in metres on the earth's surface, matching ST_Distance_Sphere in SQL.
    """
    return [
        {
            "$geoNear": {
                "near": {"type": "Point", "coordinates": [lon, lat]},
                "distanceField": "metres",
                "maxDistance": radius_m,
                "spherical": True,
                "key": "location",
            }
        },
        {"$limit": limit},
        {"$project": {"name": 1, "centre": 1, "hygiene": 1, "scores.bayesian": 1, "metres": {"$round": ["$metres", 0]}}},
    ]


def text_search(q: str, limit: int = 20) -> list[dict]:
    """Weighted text search on reviews (ix_text index); best match first, then newest.

    ix_text weights title 5, dish_tags 3 and body 1, so a word in a title counts more than in the body.
    $text must be in the first $match stage; the relevance score is only reachable through $meta,
    so it is copied into a field before sorting on it. Stemming is English (default_language).
    """
    return [
        {"$match": {"$text": {"$search": q}}},
        {"$addFields": {"text_score": {"$meta": "textScore"}}},
        {"$sort": {"text_score": -1, "created_at": -1}},
        {"$limit": limit},
        {"$project": {"stall_id": 1, "title": 1, "body": 1, "score": 1, "dish_tags": 1, "created_at": 1, "text_score": 1}},
    ]


def rainfall_by_hour(date_from, date_to) -> list[dict]:
    """Total rainfall and reporting stations per hour in [date_from, date_to).

    weather_readings is a MongoDB time-series collection (mongo/schema.py): one document per station per reading.
    $dateTrunc buckets the timestamps by hour (in UTC; the API shifts to Singapore time for display).
    $addToSet then $size counts distinct stations per hour, like COUNT(DISTINCT station) in SQL.
    """
    return [
        {"$match": {"ts": {"$gte": date_from, "$lt": date_to}, "station.kind": "rainfall"}},
        {"$group": {"_id": {"$dateTrunc": {"date": "$ts", "unit": "hour"}}, "rain_mm": {"$sum": "$value"}, "stations": {"$addToSet": "$station.id"}}},
        {"$project": {"hour": "$_id", "_id": 0, "rain_mm": {"$round": ["$rain_mm", 1]}, "stations": {"$size": "$stations"}}},
        {"$sort": {"hour": 1}},
    ]
