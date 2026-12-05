# CyberShield AI — Redis Foundation

**Document:** 05_REDIS_FOUNDATION.md  
**Status:** Implementation completed according to developer confirmation; local execution not independently inspected.  
**Scope:** Connection management, pooling, dependency injection and connectivity verification. RAG caching and rate limiting are future stages.

## 1. Purpose and architecture

Redis is an in-memory data store used alongside PostgreSQL, not as a replacement for the authoritative knowledge base. PostgreSQL and pgvector retain documents, metadata and embeddings. Redis will accelerate repeated public knowledge queries, support rate limiting and hold temporary state.

```text
FastAPI request (synchronous endpoint)
    -> RedisDep -> shared Redis client
    -> BlockingConnectionPool -> Redis server

FastAPI request -> SessionDep -> SQLAlchemy pool -> PostgreSQL
```

One Redis client and pool per application process can serve concurrent ordinary commands. Connections are acquired on demand and returned after commands. Do not share stateful Pipeline or PubSub objects across threads.

## 2. Local infrastructure

| Setting | Value |
|---|---|
| Docker image | redis:7-alpine |
| Container | cybershield-redis |
| Host address | 127.0.0.1:6380 |
| Container port | 6379 |
| Logical database | 0 |
| Compose volume | redis_data |
| Persistence | AOF enabled in Compose |
| Key namespace | cybershield: |

The host port differs from Campus Navigation's Redis port. Within the same Compose network a container would use `redis:6379`, rather than the host loopback address. AOF records writes for recovery; it is not a guarantee against all data loss. Logical databases and key prefixes are not security boundaries.

## 3. Dependency management

The existing `requirements.txt` contains `redis`. Use the existing virtual environment and UV's requirements-based workflow:

```cmd
uv pip install -r requirements.txt
uv pip check
```

No additional package is required. Installed versions should be pinned after compatibility testing for reproducible deployments.

## 4. Configuration

Append the following to `.env` and `.env.example` (do not overwrite existing credentials):

```dotenv
REDIS_URL=redis://127.0.0.1:6380/0
REDIS_KEY_PREFIX=cybershield:
CACHE_TTL=3600
REDIS_MAX_CONNECTIONS=20
REDIS_POOL_TIMEOUT=2
REDIS_SOCKET_TIMEOUT=2
REDIS_CONNECT_TIMEOUT=2
REDIS_HEALTH_CHECK_INTERVAL=30
```

The first three fields already exist in the project. Add only missing fields to `Settings` in `app/core/config.py`:

```python
REDIS_MAX_CONNECTIONS: int = Field(default=20, gt=0)
REDIS_POOL_TIMEOUT: float = Field(default=2.0, gt=0)
REDIS_SOCKET_TIMEOUT: float = Field(default=2.0, gt=0)
REDIS_CONNECT_TIMEOUT: float = Field(default=2.0, gt=0)
REDIS_HEALTH_CHECK_INTERVAL: int = Field(default=30, ge=0)
```

Pydantic validates these values at configuration loading. Restart the application after changing cached settings. Keep `.env` out of Git.

## 5. Connection management implementation

File: `app/db/redis.py`

```python
from redis import Redis, BlockingConnectionPool
from app.core.config import settings

redis_pool = BlockingConnectionPool.from_url(
    settings.REDIS_URL,
    max_connections=settings.REDIS_MAX_CONNECTIONS,
    timeout=settings.REDIS_POOL_TIMEOUT,
    socket_timeout=settings.REDIS_SOCKET_TIMEOUT,
    socket_connect_timeout=settings.REDIS_CONNECT_TIMEOUT,
    health_check_interval=settings.REDIS_HEALTH_CHECK_INTERVAL,
    decode_responses=True,
)

redis_client = Redis(connection_pool=redis_pool)


def get_redis() -> Redis:
    return redis_client


def close_redis() -> None:
    try:
        redis_client.close()
    finally:
        redis_pool.disconnect()
```

The pool is explicitly supplied to the client; explicit pool disconnection ensures its connections are cleaned up at application shutdown. Do not call `close_redis()` after each request. Client construction does not establish successful connectivity; PING verifies that separately.

## 6. Connection pooling concepts

Without pooling, repeatedly establishing TCP connections adds overhead. A pool reuses connections and bounds concurrent connection usage.

| Property | Meaning |
|---|---|
| max_connections | Maximum connections per pool, 20 initially |
| timeout | Wait for an available connection, 2 seconds |
| socket_timeout | Socket operation timeout, 2 seconds |
| socket_connect_timeout | Connection establishment timeout, 2 seconds |
| health_check_interval | On-use health checks after the configured interval, 30 seconds; not a background scheduler |
| decode_responses | Decode string responses into Python strings rather than bytes |

A standard ConnectionPool raises a connection error when exhausted. BlockingConnectionPool waits up to its configured pool timeout for capacity. For example, if 25 operations simultaneously need connections and all 20 slots are occupied, five must wait. They may proceed as commands finish, or fail when the wait expires.

The individual timeout values do not guarantee a two-second end-to-end deadline. Connection acquisition, health checks, network operations and retries can add latency. Redis client retry defaults depend on the installed version; explicit retry policy is deferred. Retrying a non-idempotent operation after an ambiguous timeout can duplicate effects.

### Capacity planning

Maximum configured connections = workers × connections per worker × replicas.

Four workers on one replica with 20 connections per pool can use up to 80 connections. Two such replicas can use up to 160. These are upper bounds for this client only; other clients also consume server capacity. Measure pool waits, command latency, errors and server connected_clients before tuning. Current settings are development defaults, not benchmark results.

## 7. Dependency injection

File: `app/api/dependencies.py`

```python
from typing import Annotated
from fastapi import Depends
from sqlmodel import Session
from redis import Redis
from app.db.database import get_session
from app.db.redis import get_redis

SessionDep = Annotated[Session, Depends(get_session)]
RedisDep = Annotated[Redis, Depends(get_redis)]
```

Future synchronous endpoint example (illustrative, not implemented):

```python
def chat(session: SessionDep, cache: RedisDep):
    pass
```

| Concept | PostgreSQL session | Redis client |
|---|---|---|
| Scope | Per request | Per process |
| Shared across concurrent requests | No | Yes, ordinary commands |
| Dependency | yield session | return redis_client |
| Cleanup | Session context manager | Client/pool shutdown |
| Transactions | Explicit commit/rollback | Separate pipeline/MULTI/EXEC semantics |

Redis transactions are not equivalent to PostgreSQL transactions: Redis does not roll back previously executed commands on runtime command errors. Synchronous Redis calls must not block an async endpoint's event loop; use synchronous endpoints, thread offloading, or a deliberately designed async client.

## 8. Connectivity verification

File: `scripts/test_redis_connection.py` (implementation discussed during this phase):

```python
from app.db.redis import redis_client, close_redis
from app.core.config import settings


def test_redis():
    assert redis_client.ping() is True
    print("Redis connection successful!")
    key = f"{settings.REDIS_KEY_PREFIX}test:connection"
    try:
        redis_client.set(key, "CyberShield AI", ex=60)
        value = redis_client.get(key)
        ttl = redis_client.ttl(key)
        assert value == "CyberShield AI"
        assert 0 <= ttl <= 60
        print("Stored value:", value)
        print("TTL:", ttl, "seconds")
    finally:
        redis_client.delete(key)
    print("Test key deleted successfully")


if __name__ == "__main__":
    try:
        test_redis()
    finally:
        close_redis()
```

Run from project root:

```cmd
uv run --no-project python -m scripts.test_redis_connection
```

Expected output (not a captured execution log):

```text
Redis connection successful!
Stored value: CyberShield AI
TTL: 60 seconds
Test key deleted successfully
```

This verifies basic connectivity, string encoding, writes, reads, expiry configuration and cleanup. It does not prove concurrent pool behavior, outage recovery or actual expiry after 60 seconds. For concurrent test runs, use a unique key suffix (e.g. UUID) to avoid collisions. The fixed key above is intended for a single local smoke test. A cleanup failure during an outage may mask the original exception; the expiry provides a fallback for keys successfully written with EX.

## 9. Redis commands and troubleshooting

| Command | Purpose |
|---|---|
| PING | Connectivity check |
| SET key value EX 60 | Store a value with 60-second expiry |
| GET key | Read value; missing key maps to None in Python |
| TTL key | Remaining seconds; -1 means no expiry, -2 means absent |
| DEL key | Delete key |
| INFO clients | Inspect server client statistics |
| SCAN | Incrementally inspect keys; not a consistent snapshot |

```cmd
docker compose ps
docker compose exec redis redis-cli PING
docker compose logs --tail=50 redis
docker compose exec redis redis-cli INFO clients
```

- Connection refused: check Docker status, port mapping and REDIS_URL.
- Pool exhaustion: inspect concurrent usage and long-running operations before increasing capacity.
- Timeout: inspect server latency, network and retry configuration.
- Missing settings: run from the project root and verify `.env` placement without printing secrets.
- Unexpected missing key: inspect database index, prefix and TTL.

Avoid FLUSHALL/FLUSHDB as troubleshooting commands; they destroy data. Avoid KEYS on large production keyspaces.

## 10. Future caching and security policy

These are design intentions, not implemented features:

- Cache only eligible public knowledge answers. Never put raw suspicious messages, OTPs, banking details or personal information in a shared response cache.
- Include knowledge-base revision, model and pipeline version in cache identity; use TTL and invalidation to prevent stale guidance.
- Cache failures may degrade gracefully to the authoritative retrieval pipeline, subject to resource and abuse limits. Rate limiting requires a separate outage policy; do not silently bypass protection.
- Keep Redis local-only in development. Production requires private networking, appropriate ACLs/authentication, TLS where applicable, resource limits and secret management.
- Set an explicit memory budget and eviction policy before production. Rate-limit state and disposable caches may need separate instances or policies.
- Monitor cache hit rate, latency, errors, memory, evictions and pool usage without recording sensitive inputs.

## 11. Revision and interview questions

1. Why reuse a Redis client rather than create one per request? To reuse connections and bound resource usage.
2. What happens when BlockingConnectionPool is exhausted? Operations wait for capacity until the pool timeout, then raise an error.
3. Is socket timeout an end-to-end request deadline? No; multiple stages and retries may extend latency.
4. Why return a Redis client but yield a SQLModel session? The client is process-scoped; sessions carry request-specific transactional state and require cleanup.
5. Does AOF guarantee zero data loss? No; durability depends on persistence and failure conditions.
6. Why avoid caching personal fraud-analysis inputs? Shared caching can expose sensitive data and create inappropriate cross-user reuse.

## 12. Implementation status and next step

Developer confirmed completion of Redis foundation. The actual repository, installed package versions and smoke-test output have not been independently inspected. No load or outage tests have been run by the assistant.

Next: FastAPI lifespan using `asynccontextmanager`, startup connectivity checks, thread offloading for synchronous checks, shutdown cleanup of Redis and SQLAlchemy resources, and explicit readiness/liveness policies. Do not add caching logic until its correctness and privacy rules are implemented.
