"""HawkerHub shared package: configuration and database connections.

Code used by more than one part of the project lives here, so the web API (app/), the data loader
(etl/), the background worker (worker/) and the tests all talk to the databases the same way:
  db.py           connection settings and the MariaDB / MongoDB connections
  pipelines.py    MongoDB aggregation pipelines (the document-store twins of the SQL views)
  profiles.py     rebuilds the denormalised stall_profiles documents in MongoDB
  consistency.py  finds and repairs ratings and reviews that lost their partner in the other store
  images.py       fetches and applies the centre photos shown on stall and centre pages
"""
