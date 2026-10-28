"""MongoDB aggregation pipelines, the NoSQL twins of the SQL views.

Each function only builds the stage list; callers run it with collection.aggregate(...).
"""

from __future__ import annotations

PRIOR_M = 5  # m: each stall starts with 5 imaginary reviews at the site-wide mean


def bayesian_scores(stall_ids: list[int] | None = None) -> list[dict]:
    """Per-stall raw mean, Bayesian score and histogram, like v_stall_scores; None = all stalls."""
    pipeline: list[dict] = [
        # one document per stall; n1..n5 count reviews per star rating
        {
            "$group": {
                "_id": "$stall_id",
                "review_count": {"$sum": 1},
                "score_sum": {"$sum": "$score"},
                "raw_mean": {"$avg": "$score"},
                **{f"n{k}": {"$sum": {"$cond": [{"$eq": ["$score", k]}, 1, 0]}} for k in range(1, 6)},
            }
        },
        # site-wide totals on every stall, like SUM(...) OVER () in SQL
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
    if stall_ids:
        pipeline.insert(2, {"$match": {"_id": {"$in": stall_ids}}})
    return pipeline


def hygiene_vs_sentiment() -> list[dict]:
    """Twin of v_hygiene_vs_sentiment: per grade, stalls, reviews and review-weighted mean score."""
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
    """Twin of sp_stalls_near(): nearest stalls first, with distance in metres."""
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
    """Weighted text search on reviews (ix_text index); best match first, then newest."""
    return [
        {"$match": {"$text": {"$search": q}}},
        {"$addFields": {"text_score": {"$meta": "textScore"}}},
        {"$sort": {"text_score": -1, "created_at": -1}},
        {"$limit": limit},
        {"$project": {"stall_id": 1, "title": 1, "body": 1, "score": 1, "dish_tags": 1, "created_at": 1, "text_score": 1}},
    ]


def rainfall_by_hour(date_from, date_to) -> list[dict]:
    """Total rainfall and reporting stations per hour in [date_from, date_to)."""
    return [
        {"$match": {"ts": {"$gte": date_from, "$lt": date_to}, "station.kind": "rainfall"}},
        {"$group": {"_id": {"$dateTrunc": {"date": "$ts", "unit": "hour"}}, "rain_mm": {"$sum": "$value"}, "stations": {"$addToSet": "$station.id"}}},
        {"$project": {"hour": "$_id", "_id": 0, "rain_mm": {"$round": ["$rain_mm", 1]}, "stations": {"$size": "$stations"}}},
        {"$sort": {"hour": 1}},
    ]
