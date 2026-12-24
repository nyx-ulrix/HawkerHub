# Architecture decision records

The main decisions behind HawkerHub, with what each one costs. They were written up in December 2026 from the code, its comments, the existing notes and the commit history. [design-notes.md](design-notes.md) lists every smaller departure from the original brief.

| # | Decision | Status |
| --- | --- | --- |
| [1](#adr-1-split-the-data-between-mariadb-and-mongodb) | Split the data between MariaDB and MongoDB | Accepted |
| [2](#adr-2-use-ordered-writes-and-a-sweeper-instead-of-two-phase-commit) | Use ordered writes and a sweeper instead of two-phase commit | Accepted |
| [3](#adr-3-lock-the-slot-row-when-booking) | Lock the slot row when booking | Accepted |
| [4](#adr-4-keep-a-prepared-profile-for-each-stall) | Keep a prepared profile for each stall | Accepted |
| [5](#adr-5-use-stored-procedures-and-no-triggers) | Use stored procedures and no triggers | Accepted |
| [6](#adr-6-use-mariadb-instead-of-postgresql-and-postgis) | Use MariaDB instead of PostgreSQL and PostGIS | Accepted |
| [7](#adr-7-make-demo-accounts-read-only-on-the-server) | Make demo accounts read-only on the server | Accepted |

## ADR 1: Split the data between MariaDB and MongoDB

- **Context.** Votes and bookings need strict rules. Reviews vary in shape and hold replies to any depth. Weather is a time series.
- **Decision.** MariaDB holds the facts and rules. MongoDB holds review text, prepared profiles, weather and GeoJSON.
- **Consequences.** Each kind of data gets fitting tools, and a review thread is one read. In return, there are two servers to run and back up, and a review is split across both without a shared transaction.

## ADR 2: Use ordered writes and a sweeper instead of two-phase commit

- **Context.** A crash between the two writes of a review leaves the databases disagreeing. A coordinator would prevent that but adds a lot of machinery.
- **Decision.** Write the row first when creating and the document first when deleting. An hourly sweep repairs whatever is left. [Full protocol](consistency.md)
- **Consequences.** Both failures leave the same state, and the vote is never lost. In return, a mismatch can last up to an hour, and a sweep that runs in the middle of a new review can clear a valid link.

## ADR 3: Lock the slot row when booking

- **Context.** Two buyers can read "one seat left" at the same moment.
- **Decision.** `sp_book_preorder` reads the slot with `SELECT ... FOR UPDATE`. A `CHECK` on the counter is the second line of defence.
- **Consequences.** In a race of eight clients for one seat, one is confirmed and seven are told it is full. In return, bookings for the same slot wait for each other. Different slots aren't affected.

## ADR 4: Keep a prepared profile for each stall

- **Context.** A stall page built from SQL takes four queries and about 24 ms. The worker and the API can both rebuild a profile, and a slow one could overwrite newer data.
- **Decision.** Store one document per stall. Rebuild it after each change, and let a rebuild replace only an older version.
- **Consequences.** The read takes about 0.2 ms, and replaying events is safe. In return, every review costs a rebuild, and the profile is a copy that can briefly be out of date.

## ADR 5: Use stored procedures and no triggers

- **Context.** With its binary log on, MariaDB refuses to let an ordinary user create triggers or functions. The binary log is needed for point-in-time recovery.
- **Decision.** Put multi-step rules in procedures, and keep the app's account limited to its own database.
- **Consequences.** The schema installs without administrator rights, including on managed hosting. In return, someone who edits a table directly skips the procedures. Constraints still apply.

## ADR 6: Use MariaDB instead of PostgreSQL and PostGIS

- **Context.** The original brief was planned for PostgreSQL 16 with PostGIS. It relied on range types, exclusion constraints and spatial indexes that MariaDB handles differently.
- **Decision.** Use MariaDB 11, and replace each PostgreSQL feature with an equivalent.
- **Consequences.** Overlap rules became a lock and a check inside procedures, and the materialised view became a table with a refresh procedure. Distance searches can't use the spatial index, which is not noticeable with 123 centres. [Every substitution](design-notes.md#1-relational-store-mariadb-11-instead-of-postgresql--postgis)

## ADR 7: Make demo accounts read-only on the server

**19 December 2026**

- **Context.** Visitors should be able to try every page, including the staff ones, without spoiling the data for others.
- **Decision.** One hook refuses all writes from the demo accounts. The front end records a visitor's changes in memory and shows them on top of the server's answers.
- **Consequences.** The shared data stays as loaded, and a new route is protected automatically. In return, the front end repeats some of the server's rules, and demo changes disappear on reload.
