// ============================================================================
//  HawkerHub — MongoDB 5.0 collections, validators and indexes
//  Run with mongosh against the project database:
//      .localdb\mongosh\bin\mongosh "mongodb://127.0.0.1:27018/hawkerhub?directConnection=true" mongo/01_collections.js
//  or `python etl/load.py --schema-only`, which applies the same definitions
//  through PyMongo (mongo/schema.py). Aggregations: mongo/02_pipelines.js.
//
//  Four collections, each justified individually (see README):
//    reviews          variable-shape review bodies, replies nested to any depth
//    stall_profiles   denormalised, pre-aggregated read model (_id = stall_id)
//    weather_readings genuine time-series collection (timeField / metaField)
//    centre_geo       NEA GeoJSON features kept whole, 2dsphere indexed
// ============================================================================

// Four collections, each with a reason for not being a table:
//
//   reviews           variable shape (optional title / photos / edit history), replies nested to ANY
//                     depth inside one document, GeoJSON location, weighted text index. In SQL this
//                     would be a recursive CTE plus one round trip per level to render a thread.
//   stall_profiles    deliberately denormalised read model, _id = stall_id. One document = everything
//                     the stall page needs. Rebuilt by a change stream on reviews; source_version is a
//                     monotonic counter so an out-of-order event can never resurrect a stale copy.
//   weather_readings  a real time-series collection (timeField ts, metaField station): NEA readings
//                     stored in compressed buckets, rolled up with $dateTrunc.
//   centre_geo        the NEA GeoJSON features kept whole, 2dsphere-indexed.
//
// Validators use $jsonSchema so a bad document (score 6, missing body) is refused by the server, the
// NoSQL equivalent of a CHECK constraint. The partial unique index on reviews (user_id, stall_id) for
// source="user" is the NoSQL twin of uq_rating_user_stall.
//
// Cross-store links: reviews.rating_ref <-> rating.review_doc_id (two-way), stall_profiles._id =
// stall.stall_id, centre_geo.centre_id = hawker_centre.centre_id. See docs/consistency.md for the
// write-order protocol that keeps the two stores reconcilable without a distributed transaction.
//
// This script drops nothing: on a rebuild drop the collections first (db.reviews.drop() etc.)
// or run `python etl/load.py`, which recreates them through mongo/schema.py.

// ---------------------------------------------------------------- reviews
//   reviews — one document per review; the body, title, dish tags, photos, edit history and the reply
//   thread (replies[].replies[]... to any depth) all live here. Indexes: (stall_id, created_at) for the
//   stall page feed, weighted text index (title x5, dish_tags x3, body x1), 2dsphere on location, and a
//   UNIQUE PARTIAL index on (user_id, stall_id) for source="user". language_override points at a
//   non-existent field so the UI `language` field (en/zh/ms) is not mistaken for a stemmer name.
db.createCollection("reviews", {
  validator: {
    $jsonSchema: {
      bsonType: "object",
      required: ["stall_id", "user_id", "score", "body", "source", "created_at"],
      properties: {
        stall_id:      { bsonType: "int" },
        user_id:       { bsonType: "string", pattern: "^[0-9a-f-]{36}$" },
        rating_ref:    { bsonType: ["long", "int", "null"] },      // SQL rating.rating_id (two-way link)
        score:         { bsonType: "int", minimum: 1, maximum: 5 },
        title:         { bsonType: ["string", "null"] },
        body:          { bsonType: "string", minLength: 1 },
        language:      { bsonType: "string" },
        dish_tags:     { bsonType: "array", items: { bsonType: "string" } },
        location:      { bsonType: "object", required: ["type", "coordinates"],
                         properties: { type: { enum: ["Point"] },
                                       coordinates: { bsonType: "array", minItems: 2, maxItems: 2 } } },
        photos:        { bsonType: "array", items: { bsonType: "object", required: ["url"] } },
        replies:       { bsonType: "array" },                         // recursive: reply.replies[]
        edit_history:  { bsonType: "array" },
        helpful_votes: { bsonType: "int", minimum: 0 },
        source:        { enum: ["user", "import"] },
        created_at:    { bsonType: "date" },
        updated_at:    { bsonType: ["date", "null"] },
      },
    },
  },
  validationLevel: "strict",
});
db.reviews.createIndex({ stall_id: 1, created_at: -1 }, { name: "ix_stall_recent" });
db.reviews.createIndex({ user_id: 1, stall_id: 1 },
  { name: "uq_user_stall_user_source", unique: true, partialFilterExpression: { source: "user" } });
db.reviews.createIndex({ title: "text", body: "text", dish_tags: "text" },
  { name: "ix_text", weights: { title: 5, dish_tags: 3, body: 1 }, default_language: "english",
    language_override: "text_language" });   // `language` is the UI locale (en/zh/ms), not a stemmer name
db.reviews.createIndex({ location: "2dsphere" }, { name: "ix_geo" });
db.reviews.createIndex({ rating_ref: 1 }, { name: "ix_rating_ref", sparse: true });

// ---------------------------------------------------------- stall_profiles
//   stall_profiles — pre-aggregated read model per stall (_id = stall_id): centre, cuisine, hygiene, GeoJSON
//   location, scores {raw_mean, bayesian, review_count, histogram}, top_dishes with mention counts, the
//   5 most recent reviews, opening_hours and photos. Indexes for the leaderboard (scores.bayesian),
//   per-centre ranking, grade filter, $geoNear and text search on names.
db.createCollection("stall_profiles", {
  validator: {
    $jsonSchema: {
      bsonType: "object",
      required: ["_id", "name", "centre", "location", "scores", "refreshed_at", "source_version"],
      properties: {
        _id:            { bsonType: "int" },                          // = SQL stall.stall_id
        name:           { bsonType: "string" },
        centre:         { bsonType: "object", required: ["centre_id", "name"] },
        cuisine:        { bsonType: ["object", "null"] },
        hygiene:        { bsonType: ["object", "null"] },
        opening_hours:  { bsonType: ["object", "null"] },             // {"mon":[["07:00","14:00"]], ...}
        location:       { bsonType: "object", required: ["type", "coordinates"] },
        scores:         { bsonType: "object", required: ["raw_mean", "bayesian", "review_count", "histogram"] },
        top_dishes:     { bsonType: "array" },
        recent_reviews: { bsonType: "array", maxItems: 5 },
        refreshed_at:   { bsonType: "date" },
        source_version: { bsonType: ["long", "int"] },                // monotonic; guards out-of-order rebuilds
      },
    },
  },
});
db.stall_profiles.createIndex({ location: "2dsphere" }, { name: "ix_geo" });
db.stall_profiles.createIndex({ "scores.bayesian": -1 }, { name: "ix_bayesian" });
db.stall_profiles.createIndex({ "centre.centre_id": 1, "scores.bayesian": -1 }, { name: "ix_centre_rank" });
db.stall_profiles.createIndex({ "hygiene.grade": 1 }, { name: "ix_grade" });
db.stall_profiles.createIndex({ name: "text", "top_dishes.name": "text" }, { name: "ix_text", weights: { name: 5, "top_dishes.name": 2 } });

// --------------------------------------------------------- weather_readings
//   weather_readings — time-series collection (MongoDB 5.0+): timeField ts, metaField station,
//   granularity minutes, documents expire after a year. NEA rainfall / temperature / humidity readings,
//   76,740 per day, queried with $dateTrunc roll-ups.
db.createCollection("weather_readings", {
  timeseries: { timeField: "ts", metaField: "station", granularity: "minutes" },
  expireAfterSeconds: 60 * 60 * 24 * 365,
});
db.weather_readings.createIndex({ "station.id": 1, ts: -1 }, { name: "ix_station_ts" });

// --------------------------------------------------------------- centre_geo
//   centre_geo — the NEA "Hawker Centres (GEOJSON)" features stored whole, one per centre, with a
//   unique index on centre_id (the cross-store key) and a 2dsphere index on geometry.
db.createCollection("centre_geo", {
  validator: {
    $jsonSchema: {
      bsonType: "object",
      required: ["centre_id", "type", "geometry", "properties", "ingested_at"],
      properties: {
        centre_id:  { bsonType: "int" },                              // = SQL hawker_centre.centre_id
        type:       { enum: ["Feature"] },
        geometry:   { bsonType: "object", required: ["type", "coordinates"] },
        properties: { bsonType: "object" },
        ingested_at:{ bsonType: "date" },
      },
    },
  },
});
db.centre_geo.createIndex({ centre_id: 1 }, { name: "uq_centre", unique: true });
db.centre_geo.createIndex({ geometry: "2dsphere" }, { name: "ix_geo" });
