"""MongoDB aggregation pipelines — the NoSQL twins of the SQL views.

Where this file sits: each function only BUILDS a pipeline (a list of stages) and returns it; the
caller runs it with collection.aggregate(...). Users: hawkerhub/profiles.py (scores for the stall
profiles), app/routes.py (review text search, rainfall chart), and bench/bench.py, which times
each pipeline against its SQL twin.

An aggregation pipeline is MongoDB's answer to SELECT ... GROUP BY: documents flow through the
stages in order ($match = WHERE, $group = GROUP BY, $project = the SELECT list, $sort = ORDER BY).

`bayesian_scores()` mirrors `v_stall_scores` (sql/01_schema.sql, 4.2) exactly:
    bayesian = (n * mean + m * C) / (n + m), C = global mean score, m = 5 prior votes.
Read it as: every stall starts with 5 imaginary reviews at the site-wide average C, then its real
reviews are added. A stall with two 5-star reviews scores about (2*5 + 5*C) / 7, well below 5, while
a stall with a hundred 4.5s stays close to 4.5. So a handful of reviews cannot top the ranking.
"""

from __future__ import annotations

PRIOR_M = 5  # m in the formula: how many "imaginary average reviews" each stall starts with


def bayesian_scores(stall_ids: list[int] | None = None) -> list[dict]:
    """Per-stall raw mean, Bayesian score and 1..5 histogram over `reviews`.

    Pass stall_ids to get only those stalls (the change-stream worker rebuilds a few at a time);
    None means every stall. Output documents: {_id: stall_id, review_count, raw_mean, bayesian,
    histogram}.
    """
    match = {"$match": {"stall_id": {"$in": stall_ids}}} if stall_ids else None
    pipeline: list[dict] = [
        # One output document per stall. n1..n5 count the reviews with each star rating:
        # $cond adds 1 when the score equals k, otherwise 0.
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
        # Like SUM(...) OVER () in SQL: every stall document gets the site-wide totals added to it,
        # so C = total_sum / total_n can be computed next to each stall's own n and mean.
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
                # (n * mean + m * C) / (n + m), written out in MongoDB operators.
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
    # (Index 2 = after $group and $setWindowFields, before $project. It filters on _id because
    # after $group the stall_id is stored in _id.)
    if match:
        pipeline.insert(2, {"$match": {"_id": {"$in": stall_ids}}})
    return pipeline


def hygiene_vs_sentiment() -> list[dict]:
    """Mongo twin of v_hygiene_vs_sentiment, from the denormalised stall_profiles.

    Per hygiene grade: number of stalls, number of reviews, and the review-weighted mean score
    (sum of mean * count / total count, so a busy stall counts more than a quiet one).
    """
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
    """$geoNear on stall_profiles.location — twin of sp_stalls_near().

    $geoNear must be the first stage and uses the 2dsphere index; it adds the distance in metres
    to each document (distanceField) and returns the nearest first. Note the [lon, lat] order.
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
    """Weighted text search on reviews — twin of MATCH ... AGAINST on stall/dish names.

    Uses the `ix_text` index (mongo/schema.py), where a word in the title counts 5x and a dish
    tag 3x as much as a word in the body. textScore is that relevance; newest first on a tie.
    """
    return [
        {"$match": {"$text": {"$search": q}}},
        {"$addFields": {"text_score": {"$meta": "textScore"}}},
        {"$sort": {"text_score": -1, "created_at": -1}},
        {"$limit": limit},
        {"$project": {"stall_id": 1, "title": 1, "body": 1, "score": 1, "dish_tags": 1, "created_at": 1, "text_score": 1}},
    ]


def rainfall_by_hour(date_from, date_to) -> list[dict]:
    """Time-series rollup: total rainfall per hour across all stations.

    $dateTrunc rounds each reading's timestamp down to the hour, so grouping by it buckets the
    readings hour by hour. `stations` counts how many distinct stations reported in that hour.
    date_from is included and date_to is not.
    """
    return [
        {"$match": {"ts": {"$gte": date_from, "$lt": date_to}, "station.kind": "rainfall"}},
        {"$group": {"_id": {"$dateTrunc": {"date": "$ts", "unit": "hour"}}, "rain_mm": {"$sum": "$value"}, "stations": {"$addToSet": "$station.id"}}},
        {"$project": {"hour": "$_id", "_id": 0, "rain_mm": {"$round": ["$rain_mm", 1]}, "stations": {"$size": "$stations"}}},
        {"$sort": {"hour": 1}},
    ]
