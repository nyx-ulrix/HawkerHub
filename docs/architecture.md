# Architecture

How the parts of HawkerHub fit together, and what happens when one fails. For the detail inside each part, see [implementation.md](implementation.md).

## Processes

```mermaid
flowchart TB
    B["Browser<br/>React app"] -- "HTTP, JSON, session cookie" --> F["Flask<br/>API and built front end"]
    F -- "parameterised SQL, procedures" --> SQL[("MariaDB")]
    F -- "documents, aggregations" --> M[("MongoDB, replica set rs0")]
    M -- "change stream" --> W["Worker"]
    W -- "read facts, clear bad links" --> SQL
    W -- "write profiles, delete orphans" --> M
    R["run.py"] -. "starts and stops" .-> F
    R -. "starts and stops" .-> W
```

`run.py` starts things in an order that matters: databases, then data if the tables are empty, then the worker, then Flask. Stopping it stops the worker too.

| Way to run | Databases | Site |
| --- | --- | --- |
| Docker Compose | Two containers | One container, port 8000 |
| Local on Windows | Programs in `.localdb/`, ports 3307 and 27018 | Port 5000, or 5173 with hot reload |
| Single container | Inside the app's container | One published port |

## Modules

| Module | Responsibility |
| --- | --- |
| [app/\_\_init\_\_.py](../app/__init__.py) | Creates the app, loads the signed-in user, blocks demo writes, turns database errors into messages, serves the front end |
| [app/routes.py](../app/routes.py) | Public and member endpoints |
| [app/admin.py](../app/admin.py) | Staff endpoints |
| [app/reviews.py](../app/reviews.py) | Review writes that span both databases |
| [app/queries.py](../app/queries.py) | Loads named statements from [03_app_queries.sql](../sql/03_app_queries.sql) |
| [hawkerhub/](../hawkerhub) | Code shared by the API, worker, loader and tests: connections, pipelines, profiles, consistency |
| [worker/profile_rebuilder.py](../worker/profile_rebuilder.py) | Follows the change stream and runs the sweeper |
| [web/src/api.ts](../web/src/api.ts) | The front end's single way to call the API |

## Which database holds what

| Data | Home | Reason |
| --- | --- | --- |
| Centres, stalls, menus, users, grades | MariaDB | Fixed shape, many relationships |
| Score of a review | MariaDB | One per person per stall, and rankings depend on it |
| Text, tags, replies and edits of a review | MongoDB | Varying shape, nested to any depth, read whole |
| Slots and pre-orders | MariaDB | Need locking and all-or-nothing writes |
| Prepared stall profile | MongoDB | A copy built for fast reading |
| Weather readings | MongoDB | Time series |
| Centre GeoJSON | MongoDB | Kept as published |

## Request flows

### Writing a review

```mermaid
sequenceDiagram
    actor U as Member
    participant A as Flask
    participant S as MariaDB
    participant M as MongoDB
    participant W as Worker
    U->>A: POST review
    A->>A: choose the document ID
    A->>S: sp_upsert_rating(score, document ID)
    S-->>A: rating ID, committed
    A->>M: insert or update the review, majority write
    A->>S: read stall facts
    A->>M: rebuild the stall profile
    A-->>U: review saved
    M-->>W: change event
    W->>M: rebuild if its version is newer
```

### Booking a slot

```mermaid
sequenceDiagram
    actor A as Buyer A
    actor B as Buyer B
    participant S as MariaDB
    A->>S: sp_book_preorder(last seat)
    S->>S: lock the slot row
    B->>S: sp_book_preorder(same slot)
    Note over B,S: waits for the lock
    S->>S: insert order and items, booked + 1
    S-->>A: confirmed
    S->>S: B gets the lock and reads booked = capacity
    S-->>B: Slot is full
```

## Security

| Concern | Measure |
| --- | --- |
| Passwords | bcrypt. A database constraint refuses anything that doesn't look like a bcrypt or argon2 hash. |
| Sessions | Signed cookie, HttpOnly and SameSite=Lax. The user is looked up on each request, so a deleted account is signed out. |
| Permissions | Role checks on the server: 401 if signed out, 403 for the wrong role |
| SQL injection | Values are always parameters. Sort orders come from a fixed list. |
| Script injection | React escapes all user text |
| Database rights | The app's MariaDB account can use only its own database |
| Public demo | One guard refuses every write from the demo accounts |
| Error messages | Plain sentences, without SQL or constraint names |

There is no rate limiting on sign-in, and sessions are not marked `Secure` in the code, so public hosting needs HTTPS and a proxy that covers both.

## When something fails

| Failure | Result |
| --- | --- |
| MariaDB is down | 503 with a plain message |
| MongoDB fails after a rating is committed | The score is kept. The sweeper clears its link to the missing text. |
| Profile rebuild fails | The review is saved, and the worker rebuilds the profile from the change event |
| Worker is down | The API still rebuilds profiles after its own writes. The worker catches up from its saved position. |
| Worker's saved position has expired | It starts from now and logs that it did |
| Deadlock or lock timeout | 503 asking the user to try again |

## Limits

- One MongoDB node is enough for change streams but gives no failover.
- The site is served by Flask's development server.
- The sweeper reads both sets of reviews in full, which suits tens of thousands of rows rather than millions.
