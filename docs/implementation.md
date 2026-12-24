# Implementation

How HawkerHub is built, from the tables up. Written from the source code. [design-notes.md](design-notes.md) covers how the design changed from the original brief, and [consistency.md](consistency.md) covers the two-database protocol in depth.

**Contents:** [The problem](#the-problem) · [Relational schema](#relational-schema) · [Stored procedures](#stored-procedures) · [Views and queries](#views-and-queries) · [Document model](#document-model) · [Aggregations](#aggregation-pipelines) · [Two databases, one review](#two-databases-one-review) · [Worker](#the-worker) · [API](#the-api) · [Front end](#the-front-end) · [Data loading](#data-loading) · [Results](#measured-results) · [Testing](#how-it-was-tested) · [Limitations](#limitations)

## The problem

Three kinds of data need three kinds of care:

| Data | What matters |
| --- | --- |
| Stalls, menus, votes, bookings | Rules that must hold however the data is changed |
| Reviews with replies | A flexible shape, read in one piece |
| Rankings and stall pages | Speed |

The project answers with a normalised relational schema, a document store, and prepared copies that can always be rebuilt from the other two. The analytical question is whether community ratings follow hygiene grades.

## Relational schema

Source: [sql/01_schema.sql](../sql/01_schema.sql). There are 16 tables. The diagram leaves out most plain columns.

```mermaid
erDiagram
    hawker_centre ||--o{ centre_closure : "closes for"
    hawker_centre ||--o{ stall : contains
    cuisine |o--o{ cuisine : "parent of"
    cuisine |o--o{ stall : describes
    stall ||--o{ stall_grade_history : "was graded"
    stall ||--o{ stall_dish : sells
    dish ||--o{ stall_dish : "sold as"
    stall ||--o{ stall_tag : has
    tag ||--o{ stall_tag : labels
    app_user |o--o{ stall_tag : "added by"
    app_user ||--o{ rating : gives
    stall ||--o{ rating : receives
    app_user ||--o{ favourite : saves
    stall ||--o{ favourite : "saved as"
    stall ||--o{ collection_slot : offers
    app_user ||--o{ preorder : places
    collection_slot ||--o{ preorder : fills
    preorder ||--o{ preorder_item : contains
    stall_dish ||--o{ preorder_item : "ordered as"
    stall ||--o| mv_stall_scores : "summarised in"

    stall {
        int stall_id PK
        int centre_id FK
        char hygiene_grade "copy of the newest grade"
        bool is_active
    }
    stall_dish {
        int stall_id PK
        int dish_id PK
        decimal price
    }
    rating {
        bigint rating_id PK
        char user_id FK
        int stall_id FK
        tinyint score "1 to 5"
        char review_doc_id "MongoDB ObjectId"
    }
    collection_slot {
        bigint slot_id PK
        int stall_id FK
        int capacity
        int booked "0 to capacity"
    }
    preorder {
        bigint preorder_id PK
        bigint slot_id FK
        int stall_id FK
        decimal total_amount
    }
    preorder_item {
        bigint preorder_item_id PK
        bigint preorder_id FK
        int stall_id FK
        int dish_id FK
        decimal unit_price "frozen at booking"
    }
```

`mv_stall_scores` has no foreign key: it is a disposable summary.

### Rules held by the database

| Rule | How |
| --- | --- |
| One vote per person per stall | `UNIQUE (user_id, stall_id)` on `rating` |
| An order's slot belongs to the same stall | Composite key `preorder(slot_id, stall_id)` → `collection_slot` |
| An ordered dish is on that stall's menu | Composite key `preorder_item(stall_id, dish_id)` → `stall_dish` |
| A slot is never oversold | `CHECK (booked BETWEEN 0 AND capacity)` |
| Centres are inside Singapore | Range checks on latitude and longitude, which also catch swapped values |
| No plain-text passwords | The hash must start like bcrypt or argon2 |
| "Collected" and its time agree | A check that both are set, or neither |
| A dish that has been ordered can't leave the menu | `ON DELETE RESTRICT` |

The composite keys deserve a second look. `preorder_item` repeats `stall_id` although the order already implies it. The repetition lets a foreign key compare the order's stall with the menu's stall, so a mix-up can't be stored even by hand-written SQL.

### Normalisation

The schema aims for Boyce–Codd normal form, with two kinds of deliberate exception. The first is the repeated `stall_id` in `preorder` and `preorder_item` described above: it can be worked out from the slot or the order, and the composite foreign keys stop it from ever disagreeing. The second is four stored copies, each with an owner that keeps it right:

| Copy | Of | Kept right by |
| --- | --- | --- |
| Grade columns on `stall` | Newest row of `stall_grade_history` | `sp_record_grade` |
| `collection_slot.booked` | Number of live orders | `sp_book_preorder`, `sp_cancel_preorder` |
| `preorder.total_amount` | Sum of its items | `sp_book_preorder`, `sp_recalc_preorder_total` |
| `mv_stall_scores` | `v_stall_scores` | `sp_refresh_stall_scores` |

`preorder_item.unit_price` looks like a copy of the menu price but isn't one: it records the price agreed at booking.

### Time windows

Closures and slots are half-open: they include the start and exclude the end. Two windows overlap exactly when `a.start < b.end AND a.end > b.start`, and a slot that ends at 12:00 doesn't clash with one that starts at 12:00.

## Stored procedures

| Procedure | Purpose |
| --- | --- |
| `sp_add_closure`, `sp_add_slot` | Add a window and refuse overlaps |
| `sp_book_preorder`, `sp_cancel_preorder` | Take and release a seat |
| `sp_recalc_preorder_total` | Recalculate a total after a manual edit |
| `sp_record_grade` | Update a stall and its history together |
| `sp_upsert_rating` | Add or change a vote |
| `sp_refresh_stall_scores` | Rebuild the summary table |
| `sp_cuisine_descendants` | A cuisine and everything below it |
| `sp_stalls_near` | Stalls within a radius |

Procedures that open a transaction also declare a handler that rolls back and raises the original error again.

### Booking a slot

```
sp_book_preorder(user, slot, items):
    refuse if items is not a non-empty JSON array
    BEGIN
    1. read stall, capacity and booked for the slot  FOR UPDATE   (lock)
       refuse if the slot is missing or booked ≥ capacity
    2. insert the order
    3. for each item:
           read the price from the menu if the dish is available
           refuse if there is none
           insert the item with that price
    4. set the order's total to the sum of its items
    5. booked = booked + 1
    COMMIT
```

The lock is the key step. A second buyer stops at step 1 until the first commits, and then reads the new count. Without it, both could read "one seat left". The `CHECK` on `booked` stays as a second line of defence.

Prices come from the menu, never from the client. If any step fails, everything is undone.

### Refusing overlaps

MariaDB has no exclusion constraint. `sp_add_slot` locks the **stall** row first, then counts overlapping slots, then inserts. Two staff adding slots to the same stall therefore take turns. Without the parent lock, each could count zero and insert.

### Rating upsert

`INSERT ... ON DUPLICATE KEY UPDATE` creates or changes a vote in one atomic statement. `rating_id = LAST_INSERT_ID(rating_id)` makes the procedure return the right ID in both cases.

### Refreshing the summary

`DELETE` and `INSERT` run in one transaction. Other sessions keep reading the old rows until it commits, so nobody sees an empty leaderboard.

## Views and queries

| View | Technique |
| --- | --- |
| `v_cuisine_tree` | Recursive query that builds a breadcrumb such as "Chinese > Hainanese" |
| `v_stall_scores` | Bayesian score and a JSON histogram |
| `v_stall_directory` | Joins everything a stall card needs |
| `v_stall_rank_in_centre` | `RANK`, `DENSE_RANK`, `PERCENT_RANK` and `AVG` over partitions |
| `v_centre_status_today` | Open or closed today, and the next closure |
| `v_slot_availability` | Seats left, and whether the slot is still ahead |
| `v_hygiene_vs_sentiment` | Mean, median and standard deviation for each grade |

### Bayesian score

One five-star vote shouldn't beat 200 votes that average 4.6. Each stall is treated as if it also had m = 5 votes at the site-wide mean C:

```
score = (n × mean + 5 × C) / (n + 5)
```

If C is 3.6, one vote of 5 scores 3.83, while 200 votes averaging 4.6 score 4.58. A stall with no votes scores C.

### Search

Each request builds its statement from named fragments in [03_app_queries.sql](../sql/03_app_queries.sql). The request chooses which fragments to use, and its values are always bound as parameters. Sort orders come from a fixed list.

Words typed by the user become a full-text query in which every word must appear, with prefixes allowed: `chicken rice!` becomes `+chicken* +rice*`. Everything except word characters is removed, so search operators can't be injected. A cuisine filter includes its sub-cuisines through `sp_cuisine_descendants`.

### Near me

An address goes to OneMap, Singapore's public geocoder. If that fails, the app looks for a matching centre name or postal code. `sp_stalls_near` then ranks active stalls by `ST_Distance_Sphere`. MariaDB can't use a spatial index for that function, so it calculates every distance. With 123 centres this takes 1.3 ms.

## Document model

Source: [mongo/schema.py](../mongo/schema.py)

| Collection | One document is | Notable features |
| --- | --- | --- |
| `reviews` | A review with replies and edits | Validator, partial unique index, weighted text index |
| `stall_profiles` | Everything a stall page needs first | Validator, `source_version`, `_id` equal to the stall ID |
| `weather_readings` | One reading from one station | Time-series collection, expires after a year |
| `centre_geo` | One NEA GeoJSON feature | Geospatial index |

A review, shortened:

```json
{
  "_id": "ObjectId", "stall_id": 94, "user_id": "UUID", "rating_ref": 4187,
  "score": 5, "title": "...", "body": "...", "dish_tags": ["Laksa"],
  "location": {"type": "Point", "coordinates": [103.84, 1.28]},
  "replies": [{"reply_id": "ObjectId", "user_id": "UUID", "body": "...", "replies": []}],
  "edit_history": [{"edited_at": "date", "previous_body": "...", "previous_score": 4}],
  "source": "user", "created_at": "date"
}
```

Replies sit inside replies, so a whole thread is one read. To add one, the app reads the tree, finds the path of the parent (for example `replies.0.replies.2.replies`) and appends with `$push`. Replies are only ever appended, so a path stays valid if someone else replies in between.

The unique index on `(user_id, stall_id)` applies only where `source` is `user`. The text index gives title words a weight of 5, dish tags 3 and body text 1.

## Aggregation pipelines

Source: [hawkerhub/pipelines.py](../hawkerhub/pipelines.py), with runnable copies in [02_pipelines.js](../mongo/02_pipelines.js)

| Pipeline | Stages that matter | SQL equivalent |
| --- | --- | --- |
| `bayesian_scores` | `$group`, then `$setWindowFields` for the global mean | `v_stall_scores` |
| `hygiene_vs_sentiment` | `$group` over profiles, weighted by review count | `v_hygiene_vs_sentiment` |
| `stalls_near` | `$geoNear` | `sp_stalls_near` (benchmark only) |
| `text_search` | `$text`, sorted by relevance | None |
| `rainfall_by_hour` | `$dateTrunc`, distinct stations per hour | None |

In `bayesian_scores`, the filter for particular stalls comes *after* the window stage. Filtering first would be cheaper, but C would become the mean of only those stalls, and scores would change with the request.

## Two databases, one review

A review is a row in `rating` (the vote) and a document in `reviews` (the text). Each points at the other. No transaction covers both, so the order of writes decides what a crash can leave behind.

| Action | Order | If the second step fails |
| --- | --- | --- |
| Create | Commit the row, then insert the document | A row pointing at a missing document |
| Delete | Remove the document, then the row | The same |

Both failures leave the same harmless state: a valid vote without text. The document's ID is chosen before either write, so the row can point at it from the start.

An hourly sweep looks for two kinds of mismatch:

| Mismatch | Repair |
| --- | --- |
| A row pointing at a missing document | Clear the pointer and keep the vote |
| A document with no matching row, by ID or by person and stall | Delete the document |

The API never causes the second kind. It can come from restoring one database without the other, or from deleting an account, which cascades inside MariaDB only.

### Version guard

A stall profile can be rebuilt by the API, the worker or the loader, and these can overlap. Each rebuild takes a version **before** it reads any data. It then writes only over an older one:

```
update where _id = stall and (source_version < version or source_version is missing)
insert if nothing exists
```

If a newer profile is there, the filter matches nothing, the insert hits the existing `_id`, and that duplicate-key error is ignored. A slow, old rebuild can't undo a newer one. The API uses milliseconds from its clock and the worker uses the change event's cluster time in the same scale, so the guard assumes the two clocks roughly agree.

## The worker

Source: [worker/profile_rebuilder.py](../worker/profile_rebuilder.py)

```mermaid
stateDiagram-v2
    [*] --> Opening
    Opening --> Quiet: stream open, from the saved position if there is one
    Quiet --> Collecting: event arrives, start a 0.5 s timer
    Collecting --> Collecting: more events
    Collecting --> Rebuilding: timer ends or stream goes quiet
    Rebuilding --> Quiet: save position
    Quiet --> Sweeping: an hour has passed
    Sweeping --> Quiet
    Rebuilding --> Opening: MongoDB error, wait 2 s
    Quiet --> Opening: position expired, start from now
    Quiet --> [*]: stop requested
```

- **Batching.** Events are collected for up to half a second, so a burst costs one rebuild per stall.
- **Position.** The resume token is saved only after a rebuild succeeds. A crash replays the batch, which is safe because rebuilds are versioned.
- **Deletes.** A delete event carries only an ID. The worker looks for the stall in the events it has seen, then in `rating`. If both fail, it rebuilds every profile.

## The API

Source: [app/](../app). All endpoints are in [api.md](api.md).

- **One set-up function.** `create_app` registers the routes, the error handlers and a hook that runs before each request.
- **Errors.** The database is the final judge of the rules, so the app translates its answers. Known constraint names map to sentences, such as "You have already reviewed this stall." Rule violations give 400. A database that is down or a deadlock gives 503. Anything else is logged and gives a generic 500.
- **Demo guard.** One hook refuses every write from the demo accounts, so no single route can forget to.
- **Connections.** Each use opens a new MariaDB connection, set to Singapore time and strict mode.
- **Staff edits.** The change is committed in MariaDB, then the stall's profile is rebuilt. If the rebuild fails, the edit stays and the failure is logged.

## The front end

Source: [web/src/](../web/src)

Every call goes through [api.ts](../web/src/api.ts), which adds the session cookie and turns failures into an error with a readable message.

**Demo mode** ([demo.ts](../web/src/demo.ts)) lets visitors try writes without changing shared data. In a demo session, a write goes to an in-memory store that checks it and answers in the server's format. Reads still come from the server, and recorded changes are laid over the result. Reloading the page clears them.

## Data loading

Source: [etl/load.py](../etl/load.py)

| Data | Source | Amount |
| --- | --- | --- |
| Centres and 2026 closures | NEA | 123 and 513 |
| Weather, 21 September 2026 | NEA | 76,740 readings |
| Stalls | Generated from NEA's stall count for each centre | 6,681 |
| Menu entries | Generated | 20,367 |
| Users, ratings and reviews | Generated | 800, 51,408 and 51,408 |
| Grade history | Generated | 16,677 |

The random seed is fixed at 42. A rating is drawn from:

```
3.6 + 0.6 × hidden stall quality + grade effect + noise (sd 0.9)
grade effect: A +0.35, B 0, C −0.6, D −1.2
```

So better grades lead to better ratings **by design**. The hygiene insight shows that the queries can recover an effect that is known to be there. It isn't evidence about real stalls.

Slots and orders go through the same procedures as live bookings, so the generated data obeys the same rules.

## Measured results

From [bench/results/latest.md](../bench/results/latest.md), run on 26 September 2026 with MariaDB 11.8.9, MongoDB 8.0.32 and 30 timed runs after three warm-ups. Times are medians.

| Task | MariaDB | MongoDB |
| --- | --- | --- |
| Top 20, calculated live | 41.5 ms | 123.1 ms |
| Top 20, prepared | 0.18 ms | 0.31 ms |
| Stall page | 24.0 ms, four queries | 0.22 ms, one document |
| Stalls within 1.5 km | 1.29 ms | 0.92 ms |
| Text search | 2.89 ms, stall names | 83.1 ms, review text |
| Hygiene against ratings | 60.2 ms, from ratings | 14.1 ms, from profiles |
| One write | 0.90 ms | 2.15 ms |

What they show:

- **Preparing data matters more than the choice of database.** Prepared rankings were over 200 times faster than live ones on both.
- **Some rows are not like for like.** The text searches cover different data, and the MongoDB hygiene query starts from per-stall averages.
- **The price is paid on writes.** Every review also triggers a profile rebuild.

### The race for one seat

| Eight clients, one seat | With the lock | Without it |
| --- | --- | --- |
| Confirmed | 1 | 1 |
| Told the slot is full | 7 | 0 |
| Orders left without a seat | 0 | 7 |

Without the lock, the `CHECK` still stopped overselling. It couldn't stop the seven orders that had already been inserted.

## How it was tested

Five scripts run against real databases, followed by a backup drill. CI runs them all on every push, once with separate databases and once inside Docker Compose.

| Script | Proves |
| --- | --- |
| [test_constraints.py](../tests/test_constraints.py) | Each rule refuses a bad row, with the expected error |
| [test_concurrency.py](../tests/test_concurrency.py) | The race above |
| [test_change_stream.py](../tests/test_change_stream.py) | A review written behind the API's back reaches the profile, and the sweep repairs both mismatches |
| [test_app.py](../tests/test_app.py) | The API from sign-in to staff pages |
| [test_demo.py](../tests/test_demo.py) | Demo accounts can read and can't write |
| [backup.py](../scripts/backup.py) `verify` | A backup restores with the same counts, indexes, procedures and views |

The front end is type-checked and built in CI, but has no automated tests. [Sample output](testing.md)

## Limitations

- **Booking rules in the API only.** The API refuses a slot that has already started. `sp_book_preorder` doesn't check that, or whether the stall is active or suspended.
- **A sweep can race a review.** If it runs between the two writes of a new review, it clears the pointer. The review still shows, and its next edit restores the link.
- **Votes without text.** Profiles count review documents, so a vote whose text was lost counts in the SQL rankings but not on the profile.
- **Staff edits during a MongoDB outage.** The profile isn't rebuilt, and the worker doesn't notice because it follows only `reviews`. The next review or edit of that stall corrects it.
- **Leaderboard age.** `mv_stall_scores` changes only when it is refreshed.
- **Simultaneous staff edits.** If two people edit the same stall, the last save wins.
- **Fixed weather day.** The rain insight always shows 21 September 2026.
- **Paging.** Reviews use skip and limit, which slows down on very deep pages.
- **Worker memory.** Its record of seen reviews grows until it restarts.
- **Expiring slots.** Generated slots run out three days after loading.
