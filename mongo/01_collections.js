// HawkerHub MongoDB 8.0 collections, validators and indexes.
// Run: .localdb\mongosh\bin\mongosh "mongodb://127.0.0.1:27018/hawkerhub?directConnection=true" mongo/01_collections.js
//   or python etl/load.py --schema-only (same definitions via mongo/schema.py).

// Drops nothing: on a rebuild drop the collections first (db.reviews.drop() etc.).
// Why validators: MongoDB accepts any document by default. A $jsonSchema validator brings back the type and
// range rules MariaDB gets from column types and CHECKs, so a bad write is refused by the database itself.
// Why indexes: each one below matches a real read path; an index nobody queries only slows every write.

// ---------------------------------------------------------------- reviews
// One document per review; replies nest to any depth inside it.
// The score and the (user, stall) vote live in MariaDB `rating`; this document holds the text side.
// stall_id is int and user_id a 36-char UUID so they compare equal to the SQL keys; score 1..5 mirrors
// ck_rating_score; location must be a two-number GeoJSON Point for the 2dsphere index.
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
// ix_stall_recent: a stall's reviews newest first (equality on stall_id, then the sort key).
// uq_user_stall_user_source: the MongoDB twin of uq_rating_user_stall; partial, so bulk "import" documents are exempt.
// ix_text: weighted full-text search over title, dish tags and body.
// ix_rating_ref: the reverse link to rating.rating_id; sparse leaves out documents without the field.
db.reviews.createIndex({ stall_id: 1, created_at: -1 }, { name: "ix_stall_recent" });
db.reviews.createIndex({ user_id: 1, stall_id: 1 },
  { name: "uq_user_stall_user_source", unique: true, partialFilterExpression: { source: "user" } });  // one review per user per stall
db.reviews.createIndex({ title: "text", body: "text", dish_tags: "text" },
  { name: "ix_text", weights: { title: 5, dish_tags: 3, body: 1 }, default_language: "english",
    language_override: "text_language" });   // `language` is the UI locale (en/zh/ms), not a stemmer name
db.reviews.createIndex({ location: "2dsphere" }, { name: "ix_geo" });
db.reviews.createIndex({ rating_ref: 1 }, { name: "ix_rating_ref", sparse: true });

// ---------------------------------------------------------- stall_profiles
// Pre-aggregated read model per stall (_id = stall_id): everything the stall page needs.
// One read answers the stall page instead of joins across MariaDB plus a reviews aggregation.
// Rebuilt by hawkerhub/profiles.py after review and admin writes, with worker/profile_rebuilder.py as the backstop.
// recent_reviews maxItems 5 keeps the document small; source_version is the version guard against stale rebuilds.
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
// ix_geo serves $geoNear in the benchmark only; the live near-me search uses MariaDB sp_stalls_near.
// ix_centre_rank: equality on centre then the score, so a centre's stalls come back already ranked.
db.stall_profiles.createIndex({ location: "2dsphere" }, { name: "ix_geo" });
db.stall_profiles.createIndex({ "scores.bayesian": -1 }, { name: "ix_bayesian" });
db.stall_profiles.createIndex({ "centre.centre_id": 1, "scores.bayesian": -1 }, { name: "ix_centre_rank" });
db.stall_profiles.createIndex({ "hygiene.grade": 1 }, { name: "ix_grade" });
db.stall_profiles.createIndex({ name: "text", "top_dishes.name": "text" }, { name: "ix_text", weights: { name: 5, "top_dishes.name": 2 } });

// --------------------------------------------------------- weather_readings
// Time-series collection of NEA weather readings, kept for a year.
// Time-series storage packs readings into compressed buckets per station (metaField) and time span
// (granularity); expireAfterSeconds is the built-in TTL that drops readings older than a year.
db.createCollection("weather_readings", {
  timeseries: { timeField: "ts", metaField: "station", granularity: "minutes" },
  expireAfterSeconds: 60 * 60 * 24 * 365,
});
db.weather_readings.createIndex({ "station.id": 1, ts: -1 }, { name: "ix_station_ts" });

// --------------------------------------------------------------- centre_geo
// NEA hawker centre GeoJSON features, one per centre.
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
// uq_centre: one Feature per MariaDB centre, so hawker_centre -> centre_geo is one-to-one.
db.centre_geo.createIndex({ centre_id: 1 }, { name: "uq_centre", unique: true });
db.centre_geo.createIndex({ geometry: "2dsphere" }, { name: "ix_geo" });
