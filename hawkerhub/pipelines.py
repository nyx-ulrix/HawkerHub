"""MongoDB aggregation pipelines — the NoSQL twins of the SQL views.

`bayesian_scores()` mirrors `v_stall_scores` (sql/01_schema.sql, 4.2) exactly:
    bayesian = (n * mean + m * C) / (n + m), C = global mean score, m = 5 prior votes.
"""

from __future__ import annotations

PRIOR_M = 5


def bayesian_scores(stall_ids: list[int] | None = None) -> list[dict]:
    """Per-stall raw mean, Bayesian score and 1..5 histogram over `reviews`."""
    match = {"$match": {"stall_id": {"$in": stall_ids}}} if stall_ids else None
    pipeline: list[dict] = [
        {
            "$group": {
                "_id": "$stall_id",
                "review_count": {"$sum": 1},
                "score_sum": {"$sum": "$score"},
                "raw_mean": {"$avg": "$score"},
                **{f"n{k}": {"$sum": {"$cond": [{"$eq": ["$score", k]}, 1, 0]}} for k in range(1, 6)},
            }
        },
        # Global mean across every review = one window over the whole grouped set (MongoDB 5.0+).
        {
            "$setWindowFields": {
                "output": {
                    "total_sum": {"$sum": "$score_sum", "window": {"documents": ["unbounded", "unbounded"]}},
                    "total_n": {"$sum": "$review_count", "window": {"documents": ["unbounded", "unbounded"]}},
                }
            }
        },
        {
            "$project": {
                "_id": 1,
                "review_count": 1,
                "raw_mean": {"$round": ["$raw_mean", 2]},
                "bayesian": {
                    "$round": [
                        {
                            "$divide": [
                                {"$add": [{"$multiply": ["$review_count", "$raw_mean"]},
                                          {"$multiply": [PRIOR_M, {"$divide": ["$total_sum", "$total_n"]}]}]},
                                {"$add": ["$review_count", PRIOR_M]},
                            ]
                        },
                        3,
                    ]
                },
                "histogram": {"5": "$n5", "4": "$n4", "3": "$n3", "2": "$n2", "1": "$n1"},
            }
        },
    ]
    # The global mean must be computed over ALL reviews even when we only project a few stalls,
    # so the $match (if any) goes after the window stage.
    if match:
        pipeline.insert(2, {"$match": {"_id": {"$in": stall_ids}}})
    return pipeline


def hygiene_vs_sentiment() -> list[dict]:
    """Mongo twin of v_hygiene_vs_sentiment, from the denormalised stall_profiles."""
    return [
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
    """$geoNear on stall_profiles.location — twin of sp_stalls_near()."""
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
    """Weighted text search on reviews — twin of MATCH ... AGAINST on stall/dish names."""
    return [
        {"$match": {"$text": {"$search": q}}},
        {"$addFields": {"text_score": {"$meta": "textScore"}}},
        {"$sort": {"text_score": -1, "created_at": -1}},
        {"$limit": limit},
        {"$project": {"stall_id": 1, "title": 1, "body": 1, "score": 1, "dish_tags": 1, "created_at": 1, "text_score": 1}},
    ]


def rainfall_by_hour(date_from, date_to) -> list[dict]:
    """Time-series rollup: total rainfall per hour across all stations."""
    return [
        {"$match": {"ts": {"$gte": date_from, "$lt": date_to}, "station.kind": "rainfall"}},
        {"$group": {"_id": {"$dateTrunc": {"date": "$ts", "unit": "hour"}}, "rain_mm": {"$sum": "$value"}, "stations": {"$addToSet": "$station.id"}}},
        {"$project": {"hour": "$_id", "_id": 0, "rain_mm": {"$round": ["$rain_mm", 1]}, "stations": {"$size": "$stations"}}},
        {"$sort": {"hour": 1}},
    ]
