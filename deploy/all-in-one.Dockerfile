# HawkerHub demo in ONE container: MariaDB 11.8 + MongoDB 8 (one-node replica set rs0) + the site and
# worker, for Deployer (app variables DEPLOYER_DOCKERFILE=deploy/all-in-one.Dockerfile and
# DEPLOYER_MEMORY). The databases only listen on 127.0.0.1 inside the container, start and stop with the
# app, and run with small caches (deploy/all-in-one.sh). Local development uses docker-compose.yml.

FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM mongo:8.0 AS mongo

# mariadb:11.8 and mongo:8.0 are both Ubuntu 24.04, so mongod's libraries come from the same release.
FROM mariadb:11.8
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates \
      libcurl4t64 libgssapi-krb5-2 libldap2 libwrap0 libsasl2-2 libsasl2-modules \
 && rm -rf /var/lib/apt/lists/*
COPY --from=mongo /usr/bin/mongod /usr/bin/mongod
RUN if ldd /usr/bin/mongod | grep 'not found'; then exit 1; fi

ENV VIRTUAL_ENV=/venv PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 \
    HH_HOST=0.0.0.0 HH_SQL_HOST=127.0.0.1 HH_SQL_PORT=3306 HH_SQL_USER=hawkerhub HH_SQL_DATABASE=hawkerhub \
    HH_MONGO_URI=mongodb://127.0.0.1:27017/?directConnection=true HH_MONGO_DATABASE=hawkerhub
RUN python3 -m venv /venv
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
COPY --from=web /web/dist web/dist
RUN useradd --create-home --uid 10001 hh && mkdir -p /data && chown -R hh /data /app
USER hh
EXPOSE 5000
CMD ["bash", "deploy/all-in-one.sh"]
