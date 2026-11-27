// HawkerHub MongoDB aggregation pipelines: the NoSQL twins of the SQL views and procedures.
// Mirrors hawkerhub/pipelines.py (the source of truth); update both together.
// Run: .localdb\mongosh\bin\mongosh "mongodb://127.0.0.1:27018/hawkerhub?directConnection=true" mongo/02_pipelines.js

// Bayesian score per stall, top 20 (twin of v_stall_scores): (n*mean + 5*C) / (n + 5).
// $setWindowFields gets the global mean C in the same pass.
printjson(db.reviews.aggregate([
  {
    "$group": {
      "_id": "$stall_id",
      "review_count": {
        "$sum": 1
      },
      "score_sum": {
        "$sum": "$score"
      },
      "raw_mean": {
        "$avg": "$score"
      },
      "n1": {
        "$sum": {
          "$cond": [
            {
              "$eq": [
                "$score",
                1
              ]
            },
            1,
            0
          ]
        }
      },
      "n2": {
        "$sum": {
          "$cond": [
            {
              "$eq": [
                "$score",
                2
              ]
            },
            1,
            0
          ]
        }
      },
      "n3": {
        "$sum": {
          "$cond": [
            {
              "$eq": [
                "$score",
                3
              ]
            },
            1,
            0
          ]
        }
      },
      "n4": {
        "$sum": {
          "$cond": [
            {
              "$eq": [
                "$score",
                4
              ]
            },
            1,
            0
          ]
        }
      },
      "n5": {
        "$sum": {
          "$cond": [
            {
              "$eq": [
                "$score",
                5
              ]
            },
            1,
            0
          ]
        }
      }
    }
  },
  {
    "$setWindowFields": {
      "output": {
        "total_sum": {
          "$sum": "$score_sum",
          "window": {
            "documents": [
              "unbounded",
              "unbounded"
            ]
          }
        },
        "total_n": {
          "$sum": "$review_count",
          "window": {
            "documents": [
              "unbounded",
              "unbounded"
            ]
          }
        }
      }
    }
  },
  {
    "$project": {
      "_id": 1,
      "review_count": 1,
      "raw_mean": {
        "$round": [
          "$raw_mean",
          2
        ]
      },
      "bayesian": {
        "$round": [
          {
            "$divide": [
              {
                "$add": [
                  {
                    "$multiply": [
                      "$review_count",
                      "$raw_mean"
                    ]
                  },
                  {
                    "$multiply": [
                      5,
                      {
                        "$divide": [
                          "$total_sum",
                          "$total_n"
                        ]
                      }
                    ]
                  }
                ]
              },
              {
                "$add": [
                  "$review_count",
                  5
                ]
              }
            ]
          },
          3
        ]
      },
      "histogram": {
        "5": "$n5",
        "4": "$n4",
        "3": "$n3",
        "2": "$n2",
        "1": "$n1"
      }
    }
  },
  {
    "$sort": {
      "bayesian": -1
    }
  },
  {
    "$limit": 20
  }
]).toArray())

// Hygiene grade vs sentiment — twin of v_hygiene_vs_sentiment, read from the pre-aggregated stall_profiles.
printjson(db.stall_profiles.aggregate([
  {
    "$match": {
      "hygiene.grade": {
        "$ne": null
      },
      "scores.review_count": {
        "$gt": 0
      }
    }
  },
  {
    "$group": {
      "_id": "$hygiene.grade",
      "stalls": {
        "$sum": 1
      },
      "ratings": {
        "$sum": "$scores.review_count"
      },
      "weighted_sum": {
        "$sum": {
          "$multiply": [
            "$scores.raw_mean",
            "$scores.review_count"
          ]
        }
      },
      "mean_demerits": {
        "$avg": "$hygiene.demerit_points"
      }
    }
  },
  {
    "$project": {
      "hygiene_grade": "$_id",
      "_id": 0,
      "stalls": 1,
      "ratings": 1,
      "mean_score": {
        "$round": [
          {
            "$divide": [
              "$weighted_sum",
              "$ratings"
            ]
          },
          3
        ]
      },
      "mean_demerits": {
        "$round": [
          "$mean_demerits",
          2
        ]
      }
    }
  },
  {
    "$sort": {
      "hygiene_grade": 1
    }
  }
]).toArray())

// Stalls within 1500 m of a point in Chinatown (near Chinatown Complex and Maxwell) — twin of CALL sp_stalls_near(1.28036, 103.84479, 1500, 20).
// $geoNear must be the first stage and uses the 2dsphere index on stall_profiles.location.
printjson(db.stall_profiles.aggregate([
  {
    "$geoNear": {
      "near": {
        "type": "Point",
        "coordinates": [
          103.84479,
          1.28036
        ]
      },
      "distanceField": "metres",
      "maxDistance": 1500,
      "spherical": true,
      "key": "location"
    }
  },
  {
    "$limit": 20
  },
  {
    "$project": {
      "name": 1,
      "centre": 1,
      "hygiene": 1,
      "scores.bayesian": 1,
      "metres": {
        "$round": [
          "$metres",
          0
        ]
      }
    }
  }
]).toArray())

// Weighted text search on reviews (title x5, dish_tags x3, body x1) — twin of MATCH ... AGAINST on stall names.
printjson(db.reviews.aggregate([
  {
    "$match": {
      "$text": {
        "$search": "chicken rice"
      }
    }
  },
  {
    "$addFields": {
      "text_score": {
        "$meta": "textScore"
      }
    }
  },
  {
    "$sort": {
      "text_score": -1,
      "created_at": -1
    }
  },
  {
    "$limit": 20
  },
  {
    "$project": {
      "stall_id": 1,
      "title": 1,
      "body": 1,
      "score": 1,
      "dish_tags": 1,
      "created_at": 1,
      "text_score": 1
    }
  }
]).toArray())

// Rainfall per hour across all NEA stations on 21 Sep 2026, from the time-series collection ($dateTrunc roll-up).
printjson(db.weather_readings.aggregate([
  {
    "$match": {
      "ts": {
        "$gte": ISODate("2026-09-21T00:00:00Z"),
        "$lt": ISODate("2026-09-22T00:00:00Z")
      },
      "station.kind": "rainfall"
    }
  },
  {
    "$group": {
      "_id": {
        "$dateTrunc": {
          "date": "$ts",
          "unit": "hour"
        }
      },
      "rain_mm": {
        "$sum": "$value"
      },
      "stations": {
        "$addToSet": "$station.id"
      }
    }
  },
  {
    "$project": {
      "hour": "$_id",
      "_id": 0,
      "rain_mm": {
        "$round": [
          "$rain_mm",
          1
        ]
      },
      "stations": {
        "$size": "$stations"
      }
    }
  },
  {
    "$sort": {
      "hour": 1
    }
  }
]).toArray())

// One stall profile document: the denormalised read model the stall page renders from.
printjson(db.stall_profiles.find({"scores.review_count": {$gt: 20}}).limit(1).toArray())

// Reviews whose reply thread is at least two levels deep (replies nest to any depth inside one document).
printjson(db.reviews.find({"replies.0.replies.0": {$exists: true}}, {body: 1, replies: 1}).limit(3).toArray())
