# CyberShield AI — Database Foundation

**Document:** 04_DATABASE_FOUNDATION.md  
**Stack:** FastAPI, SQLModel, SQLAlchemy, Psycopg 3, PostgreSQL 16.15, pgvector  
**Status:** Implementation guide; database infrastructure and earlier engine setup confirmed by developer, session implementation and tests not independently verified.

## 1. Architecture

```text
FastAPI endpoint → request-scoped SQLModel Session
                         ↓
                 SQLAlchemy Engine
                         ↓
                   Connection Pool
                         ↓
                    Psycopg driver
                         ↓
                PostgreSQL + pgvector
```

The application uses `cybershield_user`, not the PostgreSQL superuser. The database is `cybershield_db`, exposed locally on port 55433. Redis uses port 6380 but is outside this document's scope. Database credentials are stored in `.env`, never committed. Package management uses UV and requirements.txt.

## 2. Connection pooling

A physical database connection involves network communication, authentication and server resources. Reusing connections avoids repeating that setup for every query. An engine manages SQL execution and a pool; a connection is a communication channel; a session manages ORM state and transactions. Create one engine per worker process, not per request. Connections are created lazily as needed.

### Configuration

Append to `.env` and `.env.example`:

```env
DB_POOL_SIZE=5
DB_MAX_OVERFLOW=10
DB_POOL_TIMEOUT=30
DB_POOL_RECYCLE=1800
DB_POOL_PRE_PING=true
```

Add to the existing `Settings` class in `app/core/config.py` (retain all existing fields):

```python
DB_POOL_SIZE: int = Field(default=5, gt=0)
DB_MAX_OVERFLOW: int = Field(default=10, ge=0)
DB_POOL_TIMEOUT: int = Field(default=30, gt=0)
DB_POOL_RECYCLE: int = Field(default=1800, gt=0)
DB_POOL_PRE_PING: bool = True
```

| Parameter | Meaning |
|---|---|
| pool_size | Up to five connections retained in the regular pool; not five eagerly opened connections |
| max_overflow | Up to ten additional simultaneous connections; excess connections are discarded when returned |
| pool_timeout | Wait up to 30 seconds for pool capacity; not a SQL execution timeout |
| pool_recycle | Replace connections older than 1800 seconds on checkout, not during active use |
| pool_pre_ping | Check liveness on checkout; does not rescue a transaction interrupted by disconnection |
| echo=False | Disable verbose SQL logging; does not guarantee all secrets are hidden |

### Capacity planning

Maximum simultaneous connections per engine = pool_size + max_overflow = 15. If 20 operations simultaneously require connections and none finishes, 15 can acquire one and five wait. Waiting operations may time out if capacity is not released.

| Workers | Maximum connections |
|---:|---:|
| 1 | 15 |
| 2 | 30 |
| 4 | 60 |
| 8 | 120 |

The initialization logs showed PostgreSQL max_connections=100. Verify the current value using `SHOW max_connections;`. Reserve capacity for administrators, migrations, ingestion workers and other clients. Across replicas, sum all worker pools. Pool size is not a measure of total supported users. Tune with load tests and checkout latency, transaction duration, timeout rate and database utilization. PgBouncer may be useful later; it is not implemented.

## 3. Session management

A session is a unit-of-work interface for ORM objects, SQL queries and transactions. It is not itself a physical connection. It typically acquires a connection on first database use. Never share a session across concurrent requests or threads. Closing a session releases its resources and rolls back remaining uncommitted transactional work.

### Complete `app/db/database.py`

```python
from collections.abc import Generator
from sqlmodel import Session, create_engine
from app.core.config import settings

engine = create_engine(
    settings.DATABASE_URL,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
    pool_timeout=settings.DB_POOL_TIMEOUT,
    pool_recycle=settings.DB_POOL_RECYCLE,
    pool_pre_ping=settings.DB_POOL_PRE_PING,
    echo=False,
)


def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        try:
            yield session
        except Exception:
            session.rollback()
            raise
```

The context manager closes the session even when an exception occurs. The explicit rollback makes failure handling clear; re-raising preserves the original failure. No automatic commit is performed. Engine disposal belongs at process shutdown, not after each request.

### Session methods

| Method | Purpose |
|---|---|
| add(obj) | Register an object for persistence |
| exec(statement) | Execute a SQLModel statement |
| get(Model, id) | Retrieve by primary key |
| delete(obj) | Mark object for deletion |
| flush() | Send pending SQL within the transaction |
| commit() | Flush and commit transaction |
| rollback() | Discard uncommitted transactional changes |
| refresh(obj) | Reload object attributes |
| close() | Release session resources |

### Context managers and generators

`with Session(engine)` invokes context-manager entry and exit. `yield` suspends the dependency while the endpoint uses the session. Returning from inside the with block instead exits the context too early (SQLAlchemy may permit a closed session to be reused, but this is not proper request lifecycle management).

`Generator[Session, None, None]` describes yielded type, sent type and return type. FastAPI manages generator cleanup and passes endpoint exceptions back into the dependency. Cleanup timing depends on dependency scope and framework version; do not rely on cleanup to commit writes after sending a response.

## 4. Transactions

A transaction groups database operations into one logical unit. SQLAlchemy sessions normally begin transactions automatically when database work requires them.

### ACID

- Atomicity: all operations in a transaction commit together or are rolled back.
- Consistency: database constraints and application invariants must be maintained.
- Isolation: concurrent transactions have controlled visibility; PostgreSQL defaults to Read Committed unless configured otherwise.
- Durability: committed changes survive failures subject to database durability settings.

### Flush versus commit versus rollback

```python
# Illustrative future ORM code; Document is not implemented here.
session.add(document)
session.flush()   # SQL executed, still uncommitted
session.commit()  # transaction committed
```

A rollback before commit discards transactional changes; it cannot undo earlier commits. Some effects, such as sequence increments and external file/API operations, are not rolled back. A failed flush requires rollback before the session can be reused. Commit can itself fail, so handle failures before reporting success.

### CyberShield ingestion example (planned)

Extract PDF content and generate embeddings outside a long-lived database transaction. Persist staging records in bounded transactions if necessary. Publish a complete version, switch the current version and increment the knowledge-base revision atomically in a short final transaction. Retrieval must exclude incomplete versions. This avoids exposing partially ingested documents and holding connections during remote model calls. Files and remote API calls need separate cleanup/retry logic. These are design intentions, not implemented features.

### Explicit transaction ownership

Business/service code owns commit boundaries. Avoid committing inside every repository function or automatically after dependency yield. A service can use `with session.begin():` when it owns a fresh transaction, or explicit try/commit/except/rollback. Do not blindly nest `begin()` inside an already active transaction. Use savepoints deliberately when needed.

## 5. FastAPI dependency injection

Dependency injection supplies resources to endpoints rather than making each endpoint construct them. FastAPI resolves `Depends`, injects the yielded session, and manages cleanup. Dependencies can be overridden for tests.

### `app/api/dependencies.py`

```python
from typing import Annotated
from fastapi import Depends
from sqlmodel import Session
from app.db.database import get_session

SessionDep = Annotated[Session, Depends(get_session)]
```

Example endpoint signature (illustrative, not registered yet):

```python
def get_documents(session: SessionDep):
    # Query document models once implemented.
    pass
```

Lifecycle: request arrives → dependency creates session → endpoint receives session → query borrows connection → service commits writes if needed → dependency cleanup closes session → connection returned to pool. For streaming or slow LLM operations, release database resources before waiting on external work. Do not hold a transaction throughout a WebSocket conversation. Use synchronous `def` endpoints for blocking database operations, or explicitly offload them; do not block the async event loop with synchronous SQL.

## 6. Verification

Run from the outer project root with the existing `.venv` activated. Dependencies are defined in `requirements.txt` and installed using `uv pip install -r requirements.txt`.

### `scripts/test_db_connection.py`

```python
from sqlalchemy import text
from app.db.database import engine

if __name__ == "__main__":
    try:
        with engine.connect() as connection:
            result = connection.execute(
                text("SELECT current_database(), current_user")
            ).one()
            print("Database:", result[0])
            print("User:", result[1])
            print(engine.pool.status())
    finally:
        engine.dispose()
```

### `scripts/test_db_session.py`

```python
from sqlalchemy import text
from sqlmodel import Session
from app.db.database import engine

if __name__ == "__main__":
    try:
        with Session(engine) as session:
            result = session.exec(
                text("SELECT current_database(), current_user")
            ).one()
            print("Database:", result[0])
            print("User:", result[1])
            print("During session:", engine.pool.status())
        print("After cleanup:", engine.pool.status())
    finally:
        engine.dispose()
```

```cmd
uv run --no-project python -m scripts.test_db_connection
uv run --no-project python -m scripts.test_db_session
```

Expected database: `cybershield_db`; expected user: `cybershield_user`. In an isolated test, checked-out connections should be one during the query transaction and zero after cleanup. These are expected results, not captured test output.

### Additional rollback smoke test (optional)

Run against the development database only. Uses a temporary table and leaves no persistent application tables.

```python
from sqlalchemy import text
from sqlmodel import Session
from app.db.database import engine

try:
    with Session(engine) as session:
        session.exec(text("CREATE TEMP TABLE rollback_probe (id integer)"))
        session.exec(text("INSERT INTO rollback_probe VALUES (1)"))
        session.rollback()
        result = session.exec(text("SELECT to_regclass('pg_temp.rollback_probe')")).one()
        assert result[0] is None
        print("Rollback verified")
finally:
    engine.dispose()
```

This checks transactional DDL/DML rollback, not the FastAPI dependency lifecycle. Later integration tests should verify dependency overrides, exception cleanup, successful writes, failed commits and concurrent requests.

## 7. Troubleshooting

| Symptom | Check |
|---|---|
| Missing DATABASE_URL / REDIS_URL | Correct project root and .env location; never print secrets |
| Connection refused | docker compose ps, port mapping, server readiness |
| Password authentication failed | Application role credentials and URL encoding |
| Pool timeout | Long transactions, leaked sessions, worker count and pool limits |
| Transaction aborted | Roll back failed transaction before further queries |
| Stale connection | pre_ping and server logs; retry only safe complete transactions |

## 8. Decisions and limitations

- Synchronous SQLModel/Psycopg is the initial implementation; async database access is not required for this phase.
- Pool defaults are development starting points, not benchmarked production capacity.
- Application role has schema CREATE permission for development migrations. Production should separate migration ownership from runtime DML privileges. Non-superuser does not imply complete database isolation.
- No JWT, user registration or application authentication in the current scope.
- Do not use metadata.create_all as a substitute for planned Alembic migrations.
- No database schema, Redis client, FastAPI lifespan or health endpoints are implemented by this document.
- Local code and test results have not been independently inspected or executed by the document author.

## 9. Interview revision

**Why pool connections?** Reduce repeated setup overhead and bound concurrent database resources.

**Engine vs session?** Engine owns connectivity and pool; session manages ORM state and transaction work.

**Why yield?** Keep a dependency resource available during endpoint execution and enable cleanup afterward.

**Flush vs commit?** Flush sends SQL within a transaction; commit makes transactional changes durable and visible according to isolation rules.

**What happens when the pool is exhausted?** Requests needing a connection wait for capacity and can time out.

**Why explicit commits?** Business logic controls atomic boundaries and handles commit failures before reporting success.

## 10. Next step

Redis connection management, then FastAPI lifespan and health checks, followed by SQLModel schema definitions and Alembic migrations. Keep `03_LOCAL_SETUP.md` for infrastructure and this document for database foundation.
