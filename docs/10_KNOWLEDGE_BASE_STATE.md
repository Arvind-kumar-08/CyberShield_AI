# CyberShield AI — Knowledge Base State Model

Phase 2 · Step 7 · Technical reference and concept study guide

## 1. Objective
Maintain a PostgreSQL-backed knowledge revision so Redis answer caches cannot be reused across committed changes to published knowledge. PostgreSQL is authoritative; Redis is derived, temporary storage. This document records the proposed implementation from Step 7, not independently verified local execution.

## 2. Schema

| Column | Type | Constraints |
|---|---|---|
| id | INTEGER | Primary key, fixed at 1, no auto-increment |
| revision | BIGINT | NOT NULL, default 1, >= 1 |
| updated_at | TIMESTAMPTZ | NOT NULL, server default now() |

The primary key and check constraint enforce at most one row, not exactly one. Seed the row in the initial Alembic migration. Restrict deletion through application logic and production permissions. A positive check does not enforce monotonicity; controlled updates do.

### app/models/knowledge_base_state.py

```python
from datetime import datetime
from sqlalchemy import BigInteger, CheckConstraint, Column, DateTime, func, text
from sqlmodel import Field, SQLModel

class KnowledgeBaseState(SQLModel, table=True):
    __tablename__ = "knowledge_base_state"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_kb_state_singleton"),
        CheckConstraint("revision >= 1", name="ck_kb_state_revision_positive"),
    )
    id: int = Field(default=1, primary_key=True,
                    sa_column_kwargs={"autoincrement": False})
    revision: int = Field(default=1, sa_column=Column(
        BigInteger, nullable=False, server_default=text("1")))
    updated_at: datetime | None = Field(default=None, sa_column=Column(
        DateTime(timezone=True), nullable=False,
        server_default=func.now(), onupdate=func.now()))
```

`onupdate` is a SQLAlchemy-side update default, not a database trigger. PostgreSQL `now()` represents transaction start time, not necessarily commit time. Use revision, not timestamp, for ordering.

### app/services/knowledge_base_state_service.py

```python
from sqlalchemy import func, update
from sqlmodel import Session, select
from app.models.knowledge_base_state import KnowledgeBaseState


def get_knowledge_base_revision(session: Session) -> int:
    statement = select(KnowledgeBaseState.revision).where(
        KnowledgeBaseState.id == 1)
    revision = session.exec(statement).one_or_none()
    if revision is None:
        raise RuntimeError("Knowledge base state is not initialized")
    return revision


def increment_knowledge_base_revision(session: Session) -> int:
    statement = (update(KnowledgeBaseState)
        .where(KnowledgeBaseState.id == 1)
        .values(revision=KnowledgeBaseState.revision + 1,
                updated_at=func.now())
        .returning(KnowledgeBaseState.revision))
    revision = session.execute(statement).scalar_one_or_none()
    if revision is None:
        raise RuntimeError("Knowledge base state is not initialized")
    return revision
```

Neither function commits. The caller owns the transaction.

### Register models — app/models/__init__.py

```python
from app.models.chunk_category import ChunkCategory
from app.models.knowledge_source import KnowledgeSource
from app.models.document import Document
from app.models.document_version import DocumentVersion
from app.models.document_chunk import DocumentChunk
from app.models.fraud_category import FraudCategory
from app.models.knowledge_base_state import KnowledgeBaseState

__all__ = ["KnowledgeSource", "Document", "DocumentVersion", "DocumentChunk",
           "FraudCategory", "ChunkCategory", "KnowledgeBaseState"]
```

## 3. Concurrency and publication

Unsafe: two workers read revision 10, each computes 11, each writes 11. One update is lost. Instead use:

```sql
UPDATE knowledge_base_state
SET revision = revision + 1, updated_at = now()
WHERE id = 1 RETURNING revision;
```

Under PostgreSQL Read Committed, concurrent updates serialize on the row and successful increments produce 11 then 12. At stronger isolation levels retry the entire transaction on serialization failure. Keep transactions short and lock resources in a consistent order.

Publication transaction (planned): lock parent document; validate complete new version; clear old current flag and flush; mark new version published/current; increment revision; commit together. On failure roll back all changes. Never call external embedding or LLM APIs while holding these locks. The partial unique index requires clearing the previous current version before setting the new one.

## 4. Cache architecture (planned)

Cache-aside: read authoritative revision, look up revision-specific key, return valid cached public answer on hit; on miss retrieve, generate and cache with TTL.

Example key: `cybershield:rag:kb12:pipeline-v1:model-v1:prompt-v2:en:question_hash`.

Include all answer-affecting configuration (embedding and generation model, retrieval parameters, prompt, language, filters, response schema). Hash a deterministic representation of the question; do not blindly lowercase or alter meaningful text. Cache only eligible public knowledge answers, never raw suspicious messages, OTPs, banking details or private conversation history. A hash is not anonymization.

Revision 12 keys become inaccessible to new revision 13 lookups without scanning Redis. Old entries expire via TTL. TTL is a memory/freshness backstop, not the primary invalidation guarantee. Avoid FLUSHALL or global key deletion.

### Invalidation triggers

Increment within the same transaction for publication, deactivation of visible sources/documents, searchable content changes, category mapping or taxonomy changes affecting retrieval, and citation metadata changes. Do not increment for reads, unchanged downloads, unpublished processing or failed ingestion. Model/prompt configuration changes can use distinct cache namespaces instead.

### Snapshot consistency and stale repopulation

A request reads revision 10 and retrieves chunks; a worker publishes revision 11 while the LLM generates. The old answer must never be written under revision 11. Capture revision and retrieved chunks in one consistent snapshot (short REPEATABLE READ transaction or equivalent single statement), materialize needed data, then close the transaction before generation. Multiple SELECTs under Read Committed can see different snapshots. On completion write only the captured revision key, optionally skip if current revision changed. A check before writing is not atomic with Redis, but an old-revision key remains isolated. In-flight responses may still reflect an earlier snapshot; strict latest-at-response semantics would require additional revalidation/retry policy. After database restore or revision reset, rotate a cache namespace or invalidate affected keys to prevent revision reuse.

### Failure policy

| Failure | Behaviour |
|---|---|
| Redis read unavailable | Bypass answer cache, run RAG |
| Redis write unavailable | Return valid generated answer |
| PostgreSQL/revision unavailable | Do not serve unverified cached revision |
| Missing singleton | Initialization error; investigate migration |
| Publication fails | Roll back publication and revision |

Rate limiting has a separate failure policy. Global revision is intentionally coarse-grained and can cause cache churn or row contention at high publication rates; measure before introducing scoped revisions.

## 5. Exact concept names and study notes

| Concept | Definition and practical application | Status |
|---|---|---|
| Singleton Table Pattern | One global state row identified by fixed ID | Model provided |
| Primary Key Constraint | Uniquely identifies row; prevents second ID 1 | Model provided |
| Check Constraint | Enforces id=1 and positive revision | Model provided |
| BIGINT / Integer Overflow | Signed 64-bit integer, maximum 9,223,372,036,854,775,807; larger counter capacity | Model provided |
| Monotonic Counter | Revision increases without moving backwards in normal operation | Service design |
| Race Condition | Result depends on concurrent operation ordering | Studied |
| Lost Update Problem | Two writers overwrite one increment | Studied |
| Read-Modify-Write Race Condition | Separate read, compute and write allows stale writes | Studied |
| Atomic Counter | Increment in one SQL statement rather than Python | Service provided |
| Row-Level Locking | PostgreSQL coordinates competing writes to one row | Service relies on it |
| Transaction Isolation | Controls visibility of concurrent changes; Read Committed versus Repeatable Read and Serializable | Studied |
| MVCC (Multi-Version Concurrency Control) | PostgreSQL maintains row versions to support snapshots and concurrent readers/writers | Additional study |
| ACID | Atomicity, Consistency, Isolation, Durability | Studied |
| Atomicity | Publication and revision both succeed or both roll back | Planned integration |
| Transaction Boundaries | Define which operations commit together | Service design |
| Rollback | Undo uncommitted changes after failure | Planned integration test |
| UPDATE RETURNING | Return updated revision from the same SQL statement | Service provided |
| Database Round Trips | Client/server exchanges; RETURNING avoids a separate read | Service design |
| Snapshot Consistency | Revision and retrieved chunks represent the same database view | Planned |
| Cache-Aside Pattern | Application reads cache and populates on miss | Planned |
| Stale Cache | Cached answer no longer reflects authoritative knowledge | Studied |
| Cache Invalidation | Make obsolete cache entries inaccessible | Planned |
| TTL-Based Expiration | Redis removes entries after configured lifetime | Planned |
| Version-Based Cache Invalidation | New revision selects a new cache namespace | Planned |
| Cache Key Namespacing | Separate entries by app, feature, revision and configuration | Planned |
| Versioned Cache Keys | Include version identifiers in cache key | Planned |
| Stale Cache Repopulation | Slow old request writes obsolete answer after update | Planned prevention |
| Distributed Cache Consistency | Multiple backend instances use authoritative revision | Planned |
| Fail-Open | Continue without optional answer cache | Planned |
| Fail-Closed | Refuse unverified cache when revision unavailable | Planned |
| Graceful Degradation | Maintain useful service when optional Redis cache fails | Planned integration |
| Single Source of Truth | PostgreSQL owns revision and knowledge state | Architecture decision |
| Service Layer Pattern | Encapsulate revision operations in reusable service | Service provided |
| Caller-Owned Transactions | Service does not independently commit | Service provided |
| Knowledge Freshness | Answers reflect a known published knowledge snapshot | Planned |
| Cache-Aware RAG | Reuse eligible grounded answers with correct version keys | Planned |
| Atomic Document Publication | Publish version and increment revision together | Planned |
| Lock Contention | Workers wait for shared revision row | Additional study |
| Serialization Failure / Transaction Retry | Retry whole transaction when isolation detects conflict | Additional study |
| Concurrent Workers | Multiple ingestion processes publishing simultaneously | Planned testing |

## 6. Verification script

Create `scripts/test_knowledge_base_state_model.py`:

```python
from sqlalchemy import update
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateTable
from app.models import KnowledgeBaseState


def test_model():
    configure_mappers()
    state = KnowledgeBaseState()
    assert state.id == 1
    assert state.revision == 1
    print("Knowledge base state model verified")
    print(CreateTable(KnowledgeBaseState.__table__).compile(
        dialect=postgresql.dialect()))
    statement = (update(KnowledgeBaseState)
        .where(KnowledgeBaseState.id == 1)
        .values(revision=KnowledgeBaseState.revision + 1)
        .returning(KnowledgeBaseState.revision))
    print(statement.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))

if __name__ == "__main__":
    test_model()
```

Run `uv run --no-project python -m scripts.test_knowledge_base_state_model` from project root. Expected: verification message, singleton table DDL, atomic UPDATE RETURNING. This only checks ORM and compilation, not database execution.

After migrations, test in a dedicated test database: singleton seed; duplicate/invalid ID rejection; invalid revision rejection; missing-row error; successful increment; rollback; two concurrent sessions each incrementing once; publication rollback; cache miss after revision change; stale request isolation; Redis failure and PostgreSQL failure. Do not mutate production revision for testing.

## 7. Learning order and references

1. PostgreSQL constraints and data types: https://www.postgresql.org/docs/16/ddl-constraints.html and https://www.postgresql.org/docs/16/datatype-numeric.html
2. Transactions, MVCC and isolation: https://www.postgresql.org/docs/16/mvcc.html and https://www.postgresql.org/docs/16/transaction-iso.html
3. Row locks and deadlocks: https://www.postgresql.org/docs/16/explicit-locking.html
4. UPDATE RETURNING: https://www.postgresql.org/docs/16/dml-returning.html
5. SQLAlchemy transaction boundaries: https://docs.sqlalchemy.org/en/20/orm/session_transaction.html
6. Redis expiration: https://redis.io/docs/latest/commands/expire/
7. Cache-aside: https://learn.microsoft.com/en-us/azure/architecture/patterns/cache-aside

These are suggested official reference URLs, not live-verified in this turn.

## 8. Phase checkpoint

Seven model implementations have been provided: knowledge_sources, documents, document_versions, document_chunks, fraud_categories, chunk_categories, knowledge_base_state. Local execution is unverified. Next: configure Alembic, review initial migration including pgvector and generated columns, seed singleton, apply migration, test constraints and concurrency. Do not use create_all as a substitute for migrations. Authentication remains outside the current MVP scope.
