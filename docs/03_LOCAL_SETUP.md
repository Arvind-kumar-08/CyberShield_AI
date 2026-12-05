# CyberShield AI — Local infrastructure setup

Status: local setup completed on 5 December 2026 (user-reported). PostgreSQL database and administrator confirmed by terminal output; subsequent extension, role and connectivity steps reported complete. Exact extension version and final verification outputs were not supplied.

## Architecture
Dedicated Docker Compose project `cybershield`, PostgreSQL 16 with pgvector and Redis 7 Alpine. Host ports 55433 and 6380 avoid the existing Campus project's configured ports 55432 and 6379. Verify ports are free before startup. FastAPI will initially run on the host. No JWT authentication is planned for the MVP.

## docker-compose.yaml

```yaml
name: cybershield
services:
  postgres:
    image: pgvector/pgvector:pg16
    container_name: cybershield-postgres
    restart: unless-stopped
    environment:
      POSTGRES_USER: ${POSTGRES_USER:?Required}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?Required}
      POSTGRES_DB: ${POSTGRES_DB:?Required}
    ports:
      - "127.0.0.1:55433:5432"
    volumes:
      - postgres_data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U $$POSTGRES_USER -d $$POSTGRES_DB"]
      interval: 10s
      timeout: 5s
      retries: 5
  redis:
    image: redis:7-alpine
    container_name: cybershield-redis
    restart: unless-stopped
    ports:
      - "127.0.0.1:6380:6379"
    volumes:
      - redis_data:/data
    command: ["redis-server", "--appendonly", "yes"]
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 10s
      timeout: 5s
      retries: 5
volumes:
  postgres_data:
  redis_data:
```

## Environment
Create `.env` in the project root, replacing the password placeholder with a strong unique password. Commit only a secret-free `.env.example`.

```dotenv
APP_NAME=CyberShield AI
APP_VERSION=1.0.0
POSTGRES_USER=postgres
POSTGRES_PASSWORD=EXISTING_ADMIN_PASSWORD
POSTGRES_DB=cybershield_db
DATABASE_URL=postgresql+psycopg://cybershield_user:APP_USER_PASSWORD@127.0.0.1:55433/cybershield_db
REDIS_URL=redis://127.0.0.1:6380/0
REDIS_KEY_PREFIX=cybershield:
CACHE_TTL=3600
EMBEDDING_DIMENSION=768
```

Add `.env`, `.venv/`, `__pycache__/`, `*.pyc`, `.pytest_cache/`, `data/raw/` and `data/processed/` to `.gitignore`. Do not commit credentials or sensitive inputs.

## Start and verify (Windows CMD)

```cmd
docker compose config --quiet
docker compose up -d
docker compose ps
docker compose exec redis redis-cli PING
docker compose exec postgres psql -U postgres -d cybershield_db
```

Expected Redis response: `PONG`. Inside psql:

```sql
CREATE EXTENSION IF NOT EXISTS vector;
SELECT current_database(), current_user;
SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';
\q
```

The initial PostgreSQL role is a bootstrap administrator, not the future application role. Create the non-superuser application role using the procedure below. The healthcheck tests readiness, not application credentials. The image supplies pgvector binaries; the extension must be enabled per database. Compose expands `${...}` from environment; `$$` passes a literal dollar sign to the container shell.

## Operations and safety

- `docker compose stop`: stop services, retain containers and volumes.
- `docker compose up -d`: create or start services.
- `docker compose down`: remove containers and network, retain named volumes.
- `docker compose down -v`: deletes project volumes and data; avoid unless deliberately resetting.
- `docker compose logs --tail=100 postgres redis`: inspect service logs.
- `docker compose ps`: inspect readiness.

Named volumes are scoped to the Compose project. Do not attach Campus database volumes. Localhost bindings are for local development, not a complete production security configuration. Redis AOF is optional for disposable caches and does not guarantee zero data loss. Never cache raw sensitive fraud submissions. Initial PostgreSQL environment variables apply only to an empty data directory; changing `.env` does not rotate an existing password. Host applications use localhost ports; future containerized applications use service names `postgres:5432` and `redis:6379`. Image tags are major-version tags; pin tested versions/digests before production. Local startup was reported successful; the actual Compose file and host port bindings were not independently inspected. The YAML above is the agreed reference configuration.


## Actual initialization and troubleshooting

PostgreSQL logs confirmed version 16.15, successful initialization, UTF8 encoding, UTC server default and readiness. The database list confirmed `cybershield_db` owned by `postgres`. The initial role list showed `postgres` with superuser privileges.

The first login attempt using `cybershield_admin` failed with `FATAL: role "cybershield_admin" does not exist`. The configured container username was actually `postgres`. No volume deletion or database recreation was necessary.

```cmd
docker compose exec postgres printenv POSTGRES_USER
docker compose exec postgres printenv POSTGRES_DB
docker compose exec postgres psql -U postgres -d cybershield_db
```

Inside psql, use `\l` to list databases and `\du` to list roles. Press `q` to exit a paginated result. Use `\q` to leave psql. Do not print or share password environment variables.

## Application role and privileges

Run the following once as `postgres`, connected to `cybershield_db`. On an existing installation, inspect the role first rather than recreating it.

```sql
CREATE EXTENSION IF NOT EXISTS vector;
CREATE ROLE cybershield_user WITH LOGIN;
\password cybershield_user
GRANT CONNECT ON DATABASE cybershield_db TO cybershield_user;
GRANT USAGE, CREATE ON SCHEMA public TO cybershield_user;
\du
\q
```

`\password` is a psql command that prompts securely for the password. The application role is not a superuser and cannot create databases or roles by default. `CONNECT` permits database connections; `USAGE` permits schema access; `CREATE` permits creating schema objects. Tables created by this role are owned by it. These grants do not automatically grant access to tables owned by other roles.

Development decision: use the same non-superuser role for Alembic migrations and application queries initially. In production, separate the migration owner from a runtime role with only necessary DML permissions. Default PUBLIC privileges may still permit connections to other databases; this setup is not complete role isolation. Database authentication is infrastructure security, not end-user JWT authentication.

## Verify application credentials and vector operations

```cmd
docker compose exec postgres psql -h 127.0.0.1 -U cybershield_user -d cybershield_db -W
```

```sql
SELECT current_user, current_database();
SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';
SELECT '[1,2,3]'::vector <=> '[1,2,3]'::vector AS cosine_distance;
\q
```

Expected: `cybershield_user`, `cybershield_db`, an installed vector extension version, and cosine distance 0. The TCP connection uses the container port 5432; the host application uses port 55433. `-W` prompts for a password; the server authentication policy determines whether it is validated. A later Python connection test will verify the host-side URL. URL-encode reserved characters in the application password when constructing DATABASE_URL. Never commit the actual URL or passwords.

```cmd
docker compose exec redis redis-cli PING
```

Expected: `PONG`. Redis database 0 is a logical database, not a manually created named PostgreSQL-style database.

## Completion and next steps

- [x] Docker Compose and dedicated infrastructure (user-reported)
- [x] PostgreSQL database and actual administrator (terminal evidence)
- [x] pgvector initialization, application role and connection checks (user-reported completion)
- [ ] Verify host-side Python PostgreSQL and Redis connections
- [ ] Install Python dependencies and configure settings
- [ ] Configure SQLModel engine, session lifecycle and connection pooling
- [ ] Configure Alembic and implement the schema from `02_DATABASE_DESIGN.md`

No application tables or migrations are claimed to have been applied yet.
