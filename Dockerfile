# HawkerHub site, API and change-stream worker. MariaDB and MongoDB run in their own containers
# (docker-compose.yml). Builds on x86_64 and arm64 (Intel and Apple Silicon).

# Stage 1: build the React frontend into web/dist.
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# Stage 2: Python runtime, plus the MariaDB client and MongoDB tools the backup drill uses.
FROM ubuntu:24.04
ARG TARGETARCH
ARG MONGO_TOOLS=100.19.0
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv ca-certificates curl mariadb-client \
 && case "$TARGETARCH" in arm64) arch=arm64 ;; *) arch=x86_64 ;; esac \
 && curl -fsSL -o /tmp/tools.deb "https://fastdl.mongodb.org/tools/db/mongodb-database-tools-ubuntu2404-$arch-$MONGO_TOOLS.deb" \
 && apt-get install -y --no-install-recommends /tmp/tools.deb \
 && rm -rf /tmp/tools.deb /var/lib/apt/lists/*

# Ubuntu's system Python refuses pip installs, so the packages go into a virtual environment.
ENV VIRTUAL_ENV=/venv PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 HH_HOST=0.0.0.0
RUN python3 -m venv /venv
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
COPY --from=web /web/dist web/dist

EXPOSE 5000
# run.py loads the data on first start (about 30 s), then starts the worker and the site.
CMD ["python", "run.py"]
