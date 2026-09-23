// ============================================================================
//  HawkerHub — MongoDB 5.0 collections, validators and indexes
//  Run with mongosh against the project database (Deployer: Query tab, or
//  `python etl/load.py --schema-only`, which executes the same definitions
//  through PyMongo).
//
//  Four collections, each justified individually (see README):
//    reviews          variable-shape review bodies, replies nested to any depth
//    stall_profiles   denormalised, pre-aggregated read model (_id = stall_id)
//    weather_readings genuine time-series collection (timeField / metaField)
//    centre_geo       NEA GeoJSON features kept whole, 2dsphere indexed
// ============================================================================

// ---------------------------------------------------------------- reviews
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
db.createCollection("weather_readings", {
  timeseries: { timeField: "ts", metaField: "station", granularity: "minutes" },
  expireAfterSeconds: 60 * 60 * 24 * 365,
});
db.weather_readings.createIndex({ "station.id": 1, ts: -1 }, { name: "ix_station_ts" });

// --------------------------------------------------------------- centre_geo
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
