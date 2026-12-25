# Phase 42.4 — Local unified Docker Compose

The existing four infrastructure services, project name and volumes are preserved.
A single API container joins both default and observability networks. PostgreSQL
and Redis remain on default; Alloy and Loki remain on observability. Docker DNS
uses postgres:5432, redis:6379 and loki:3100. The host ports are unchanged.
API defaults to loopback port 8001 to avoid conflicts with the old host server.
Stop the original Windows API and workers before starting containers; do not
have two API processes rotate the same log files.

All three application containers bind mount the existing data directory. The API
also mounts the existing log directory for Alloy. The ingestion worker uses a
named cache volume for downloaded Docling assets. No data is baked into images.
Single API writer only until later replica-safe logging changes.

A small entrypoint validates and translates the existing host-local DATABASE_URL
and REDIS_URL in the process environment (known local ports only); it retains
auth, database and safe URL options, does not write credentials, and execs the
real process. Compose env_file reads .env; no new secret file. If the check fails,
inspect the host URL settings locally. Never print the rendered Compose config
or environment to chat. The Loki client is restricted to two fixed internal
destinations. APP_ENV must be explicitly local/dev/development; the fixed
evaluation snapshot is not a production corpus.

## Local rollout

    docker compose config --quiet
    docker compose build api
    docker compose up -d postgres redis loki alloy
    docker compose run --rm --no-deps api python -m scripts.verify_compose_runtime
    docker compose up -d api
    docker compose ps
    curl.exe -fsS http://127.0.0.1:8001/health/ready

The preflight checks DB connectivity, extension and Alembic heads without applying
migrations, corpus integrity, Redis, Loki and temporary file writes on mounted
directories. If schema heads differ, stop and investigate (do not auto-upgrade
the live database). If Loki is starting, wait briefly and repeat. If bind mount
write permissions fail, fix host sharing/permissions; do not run as root.

Workers are opt-in because existing queued jobs may make paid calls. After
explicit approval/checks, run:

    docker compose --profile workers up -d
    docker compose ps
    docker compose logs --tail 40 ingestion-worker evaluation-worker

Or start just one named worker. Both use the existing PostgreSQL job leases.
Grace periods provide time to drain but do not guarantee completion; recovery
uses existing lease code. Worker HTTP health probes disabled; worker CLI and
live processing are separate. Use docker compose stop to stop gracefully.
Never use docker compose down -v on the existing database. This configuration
is local-only, not public Internet production or multi-replica ready.
