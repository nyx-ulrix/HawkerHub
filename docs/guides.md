# Guides and tutorials

Step-by-step walkthroughs for the common jobs. The [README](../README.md#quickstart) has the quick
start, [development.md](development.md) covers running without Docker, and [api.md](api.md) lists every
endpoint.

## Tutorial 1: first run and a tour (10 minutes)

1. Start the site: Docker on any OS (`docker compose up --build`, then http://localhost:8000), or on
   Windows without Docker `python run.py setup` once, then `python run.py` (http://127.0.0.1:5000).
2. **Home.** Type `laksa` in *Name / dish*, pick grade `A`, tick *centre open today*, press
   **search**. The results come from the `stall_search` block in `sql/03_app_queries.sql`.
3. **Near me.** Type `Tanjong Pagar MRT` under *Near me*, keep 1000 m and press **find nearby**.
   The address is geocoded, then `ST_Distance_Sphere` ranks stalls within the radius.
4. **A centre.** Click any centre card: status today, the next NEA closure and every stall ranked
   inside the centre (window functions in `v_stall_rank_in_centre`).
5. **A stall.** Click a stall: hygiene grade and history, Bayesian rating, menu, opening hours with
   "open now", tags, most-talked-about dishes and the review thread.
6. **Insights.** *Hygiene vs taste* shows the rating gap between grade A and D stalls;
   *Rain, hour by hour* rolls 76,740 NEA weather readings up by hour with `$dateTrunc`.

## Tutorial 2: review, then watch the profile rebuild

1. Register an account (writes from the demo accounts are only kept in your tab; that works too, but
   the change stream below only fires for a real write).
2. Open a stall, give it a score, a body and a dish tag, and submit.
3. `app/reviews.py` picks the document's ID, writes the rating row in MariaDB with that ID in
   `rating.review_doc_id`, inserts the review document in MongoDB, then rebuilds the stall's profile.
   The order and the failure cases are in [consistency.md](consistency.md).
4. The worker (`worker/profile_rebuilder.py`, started by `run.py`) sees the insert on the `reviews`
   change stream too, and checks that stall's `stall_profiles` document. It logs
   `rebuilt 1 profile(s) at version ...`, and skips the write if the API's version is newer. Reload the stall page: the rating and the
   most-talked-about dishes now include your review.
5. Reply to your own review to see a nested reply; replies can nest to any depth.

## Tutorial 3: book a pre-order

1. Logged in (any account, or *try the demo as member*), open a stall and click **pre-order for collection**.
2. Pick a slot (only the next 3 days are bookable), set quantities and press **book it**.
3. `sp_book_preorder` locks the slot row with `SELECT ... FOR UPDATE`, checks seats, inserts the
   pre-order and its items, and bumps `booked`, all in one transaction. A full slot returns
   "Slot is full".
4. **Pre-orders** in the top bar lists your orders; **cancel** calls `sp_cancel_preorder`, which
   frees the seat.

To see why the lock matters, run `python tests/test_concurrency.py`: eight threads race for one
seat with and without the procedure (see [testing.md](testing.md)).

## How-to: staff tasks

Press *try the demo as admin* on the log-in page and open **Admin** in the top bar. Demo changes stay
in your tab; for real writes, give an account the admin role in `app_user`
(`UPDATE app_user SET role = 'admin' WHERE email = ...`).

- **Add or edit a stall:** *Stalls* → *new stall* or a stall's name. The API
  rebuilds the stall's MongoDB profile straight after saving.
- **Record a hygiene grade:** on the stall form. `sp_record_grade` writes the stall and its grade
  history together and refuses a grade dated before the newest one.
- **Change a menu:** *Stalls* → *menu*. Prices must be positive; a dish is linked once per stall.
- **Add collection slots:** *Stalls* → *slots*. Overlapping slots are refused (`sp_add_slot`).
  Stall owners can do this for their own stalls.
- **Add a centre closure:** *Centres* → *closures*. Overlapping closures are refused.
- **Check cross-store consistency:** *Consistency* lists ratings whose review document is missing
  and review documents with no rating; **repair** fixes both. The worker also does this hourly.
- **Refresh the leaderboard:** the *Top stalls* insight reads the materialised `mv_stall_scores`;
  as admin, its refresh button runs `sp_refresh_stall_scores`.

## How-to: reload or resize the demo data

```bash
python run.py load               # drop and rebuild both databases (a minute or two)
python run.py load --scale 0.25  # a quarter of the stalls and ratings, for faster runs
docker compose down -v           # Docker: delete the volumes; the next start reloads
```

Collection slots are generated around the load time, so reload before a demo if pre-ordering
shows no slots.

## How-to: add a query the app runs

1. Add a `-- name: x` block to `sql/03_app_queries.sql` (the format is at the top of that file);
   `app/queries.py` loads it as `queries.x`.
2. Call it from a route in `app/routes.py` (or `app/admin.py`) through the query object, always
   with parameters, never string formatting.
3. If it touches MongoDB, add the pipeline to `hawkerhub/pipelines.py` and its mongosh twin to
   `mongo/02_pipelines.js`, so the reference files stay in step with the code.
4. Add the endpoint to [api.md](api.md) and a check to `tests/test_app.py`.

## How-to: Google Maps photos instead of NEA photos

NEA's own photo URLs now return 404, so by default the site shows no photos. With a Google Cloud
key for Places API (New) in `.env` as `GOOGLE_MAPS_API_KEY`:

```bash
python -m hawkerhub.images fetch
python -m hawkerhub.images apply
```

## How-to: back up and prove the restore

```bash
python run.py backup   # backups/<timestamp>/: gzipped MariaDB dump + MongoDB archive
python run.py verify   # restore into scratch databases and compare with the live ones
```

[backup-restore-drill.md](backup-restore-drill.md) covers point-in-time recovery from the binlog.
