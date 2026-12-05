# CyberShield AI — Document Chunks Model

**Phase:** Database models, step 4 of 7  
**Status:** Implementation guide; local execution and migration verification pending.  
**Prerequisites:** KnowledgeSource, Document, DocumentVersion, PostgreSQL 16, pgvector, SQLModel, and configured embedding dimension (768).

## 1. Purpose and architecture

Store searchable text, semantic embeddings, lexical search representations and citation metadata for each exact document edition. The hierarchy is `knowledge_sources → documents → document_versions → document_chunks`, with one-to-many relationships at each step. Retrieval must eventually restrict results to active sources and documents, current published versions and compatible embeddings. Historical chunks preserve citation provenance; published content should not be overwritten in place.

Chunking reduces the amount of context sent to the LLM and supports targeted retrieval. Actual chunking algorithms and embedding generation are later ingestion tasks.

## 2. Schema

| Column | PostgreSQL type | Rules / purpose |
|---|---|---|
| id | UUID | Primary key; application-generated UUID v4 |
| version_id | UUID | Required FK to document_versions.id; RESTRICT deletion |
| chunk_index | INTEGER | Nonnegative; unique within version |
| content | TEXT | Required; nonempty after SQL trim |
| section_title | TEXT | Optional heading |
| page_start, page_end | INTEGER | Both null or both present; 1-based inclusive range |
| token_count | INTEGER | Positive; tokenizer-dependent |
| embedding | VECTOR(768) | Nullable until embedding generation |
| embedding_model | VARCHAR(100) | Null exactly when embedding is null |
| pipeline_version | VARCHAR(50) | Required processing configuration identifier |
| search_vector | TSVECTOR | Stored generated weighted lexical representation |
| metadata | JSONB | Required; default empty object; Python attribute chunk_metadata |
| created_at | TIMESTAMPTZ | Required; database default now() |

## 3. Implementation

Create `app/models/document_chunk.py`:

```python
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    CheckConstraint, Column, Computed, DateTime, Index,
    Text, UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlmodel import Field, Relationship, SQLModel
from app.core.config import settings

if TYPE_CHECKING:
    from app.models.document_version import DocumentVersion


class DocumentChunk(SQLModel, table=True):
    __tablename__ = "document_chunks"
    __table_args__ = (
        UniqueConstraint("version_id", "chunk_index", name="uq_version_chunk_index"),
        CheckConstraint("chunk_index >= 0", name="ck_chunk_index_non_negative"),
        CheckConstraint("length(trim(content)) > 0", name="ck_chunk_content_not_empty"),
        CheckConstraint("token_count > 0", name="ck_chunk_token_count_positive"),
        CheckConstraint(
            """(page_start IS NULL AND page_end IS NULL) OR
            (page_start IS NOT NULL AND page_end IS NOT NULL
             AND page_start >= 1 AND page_end >= page_start)""",
            name="ck_chunk_page_range",
        ),
        CheckConstraint(
            """(embedding IS NULL AND embedding_model IS NULL) OR
            (embedding IS NOT NULL AND embedding_model IS NOT NULL)""",
            name="ck_chunk_embedding_model",
        ),
        Index("ix_document_chunks_search_vector", "search_vector", postgresql_using="gin"),
    )
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    version_id: UUID = Field(foreign_key="document_versions.id", nullable=False, ondelete="RESTRICT")
    chunk_index: int = Field(nullable=False)
    content: str = Field(sa_column=Column(Text, nullable=False))
    section_title: str | None = Field(default=None, sa_column=Column(Text, nullable=True))
    page_start: int | None = Field(default=None)
    page_end: int | None = Field(default=None)
    token_count: int = Field(nullable=False)
    embedding: list[float] | None = Field(
        default=None, sa_column=Column(Vector(settings.EMBEDDING_DIMENSION), nullable=True)
    )
    embedding_model: str | None = Field(default=None, max_length=100)
    pipeline_version: str = Field(max_length=50, nullable=False)
    search_vector: str | None = Field(
        default=None,
        sa_column=Column(
            TSVECTOR,
            Computed("""setweight(to_tsvector('simple', coalesce(section_title, '')), 'A')
                || setweight(to_tsvector('simple', content), 'B')""", persisted=True),
            nullable=False,
        ),
    )
    chunk_metadata: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column("metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    )
    created_at: datetime | None = Field(
        default=None, sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    )
    version: "DocumentVersion" = Relationship(back_populates="chunks")
```

In `app/models/document_version.py`, add `from app.models.document_chunk import DocumentChunk` inside the existing TYPE_CHECKING block, and add to the class:

```python
chunks: list["DocumentChunk"] = Relationship(back_populates="version", passive_deletes="all")
```

Register all models in `app/models/__init__.py`:

```python
from app.models.knowledge_source import KnowledgeSource
from app.models.document import Document
from app.models.document_version import DocumentVersion
from app.models.document_chunk import DocumentChunk

__all__ = ["KnowledgeSource", "Document", "DocumentVersion", "DocumentChunk"]
```

## 4. Concept inventory and revision notes

Status: **Defined** means present in the proposed model, not independently tested. **Planned** means not yet implemented. **Foundation** means reused from earlier project steps.

| Concept | Status | Meaning and project use |
|---|---|---|
| RAG | Planned | Retrieve evidence and pass it to an LLM for grounded answers. |
| Chunking | Planned | Divide documents into useful searchable units; this table stores them. |
| Citation provenance | Defined | Version FK and page range identify the exact source edition. |
| Dense embeddings | Defined storage | Numerical semantic representations; generation is pending. |
| Embedding dimensions | Defined | 768 components per vector; dimensions alone do not establish compatibility. |
| pgvector | Foundation | PostgreSQL extension providing vector storage and distance operators. |
| Cosine similarity | Planned retrieval | Dot product divided by vector norms; measures directional alignment. |
| Cosine distance | Planned retrieval | 1 minus cosine similarity; lower is closer. |
| Euclidean distance | Alternative | Straight-line distance, operator `<->`. |
| Inner product | Alternative | Dot product; pgvector `<#>` returns negative inner product. |
| Manhattan distance | Alternative | Sum of absolute component differences; `<+>` on supported pgvector versions. |
| Exact nearest neighbours | Planned | Search eligible vectors without ANN approximation; establish baseline. |
| ANN | Planned | Approximate nearest-neighbour search trades some recall for speed. |
| HNSW | Planned | Multi-layer graph index; tune m, ef_construction and ef_search. |
| IVFFlat | Alternative | Partition vectors into lists; tune lists and probes. |
| Recall/latency trade-off | Planned | Measure ANN overlap with exact top-k and query latency. |
| JSONB | Defined | Parsed binary JSON supporting flexible metadata and indexing. |
| JSON vs JSONB | Learning | JSON preserves original text; JSONB normalizes representation and supports GIN. |
| TSVECTOR | Defined | Lexemes, positions and optional weights for lexical search. |
| TSQUERY | Planned retrieval | Search expression matched against TSVECTOR with @@. |
| Tokenization and lexemes | Defined via FTS | PostgreSQL parses text into searchable normalized terms. |
| Text-search configuration | Defined | `simple` lowercases terms without language-specific stemming; evaluate multilingual quality. |
| Weighted full-text search | Defined | Heading weight A, body weight B; ranking functions use weights. |
| Generated columns | Defined | PostgreSQL computes and stores search_vector from source columns. |
| Lexical ranking | Planned | Rank matching terms using functions such as ts_rank or ts_rank_cd. |
| BM25 | Planned learning | Distinct lexical scoring algorithm; built-in PostgreSQL ranking is not BM25. |
| Hybrid retrieval | Planned | Combine dense and lexical results, e.g. reciprocal rank fusion. |
| GIN | Defined | Generalized Inverted Index on search_vector for lexical matching. |
| Inverted index | Defined concept | Maps terms to matching records. |
| JSONB GIN | Deferred | Add only if metadata query workload warrants it. |
| B-tree | Defined | Primary key and composite uniqueness indexes. |
| Composite uniqueness | Defined | Prevent duplicate chunk indexes within a version. |
| Foreign key | Defined | Ensure each chunk belongs to an existing version. |
| Referential integrity | Defined | Database prevents orphan references. |
| RESTRICT deletion | Defined | Prevent deletion of a version while chunks reference it. |
| Normalization | Defined | Separate publisher, logical document, version and chunk entities. |
| Check constraints | Defined | Enforce page ranges, content, token count and embedding/model pairing. |
| NULL semantics | Defined | Both page endpoints null for non-paginated content; both embedding fields null before generation. |
| SQLModel / SQLAlchemy | Foundation | Map Python classes to relational tables. |
| sa_column | Defined | Configure PostgreSQL-specific types and generated columns. |
| Relationship / back_populates | Defined | Bidirectional ORM navigation; not an extra SQL column. |
| passive_deletes | Defined | Leave parent deletion enforcement to database. |
| TYPE_CHECKING / forward references | Defined | Avoid runtime circular imports; register all model classes. |
| UUID v4 / default_factory | Defined | Generate a new ID per object; separate mutable dictionaries per chunk. |
| Type hints / Any | Defined | Describe optional values and flexible metadata. |
| TIMESTAMPTZ / server default | Defined | Database-generated creation timestamp; use UTC conventions. |
| Pipeline versioning | Defined identifier | Track extraction/chunking configuration; parallel runs not supported yet. |
| Embedding model tracking | Defined identifier | Prevent mixing incompatible vector spaces. |
| Chunk ordering | Defined | Zero-based sequence for neighbouring retrieval. |
| Page references | Defined | One-based inclusive page range; validate against actual document length later. |
| Staged ingestion | Planned | Extract, store chunks, embed, validate, publish. |
| Retry/idempotency | Planned | Resume failed work without duplicating chunk rows. |
| Atomic publication | Planned | Switch current version and increment KB revision in one transaction. |
| N+1 query prevention | Planned | Use explicit joins or eager loading instead of per-chunk parent queries. |
| Alembic migrations | Planned | Apply schema and indexes through reviewed migrations. |
| DDL compilation | Defined test | Inspect generated PostgreSQL SQL without executing it. |
| Integration testing | Planned | Test real database constraints, generated columns and vector round trips. |

## 5. Practical SQL examples

```sql
-- Inspect lexical representation
SELECT to_tsvector('simple', 'Never share your OTP with anyone');
-- Match exact normalized terms
SELECT content FROM document_chunks
WHERE search_vector @@ plainto_tsquery('simple', 'share OTP');
-- Rank lexical matches
SELECT content, ts_rank(search_vector, plainto_tsquery('simple', 'UPI fraud')) AS score
FROM document_chunks
WHERE search_vector @@ plainto_tsquery('simple', 'UPI fraud')
ORDER BY score DESC;
-- Metadata filtering
SELECT content FROM document_chunks WHERE metadata ->> 'content_type' = 'table';
-- Conceptual parameterized vector query (bind through SQLAlchemy)
SELECT id, content, embedding <=> CAST(:query_embedding AS vector) AS distance
FROM document_chunks WHERE embedding IS NOT NULL
ORDER BY distance LIMIT 5;
```

The vector and lexical examples are teaching queries, not complete production retrieval: add current-version, active-source/document and model filters. Cosine similarity = (A dot B) / (norm(A) × norm(B)); distance = 1 − similarity. Zero vectors are invalid for cosine similarity. The generated GIN index supports matching, not direct ordering by rank.

Future HNSW index (do not execute yet):

```sql
CREATE INDEX ix_chunks_embedding_hnsw ON document_chunks
USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
```

Establish exact-search baseline first; benchmark filtered ANN recall, latency, memory and build cost before adopting it.

## 6. Verification script

Create `scripts/test_document_chunk_model.py`:

```python
import hashlib
from datetime import datetime, timezone
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateTable, CreateIndex
from app.core.config import settings
from app.models import KnowledgeSource, Document, DocumentVersion, DocumentChunk


def test_model():
    configure_mappers()
    source = KnowledgeSource(name="RBI", website_url="https://www.rbi.org.in")
    document = Document(source_id=source.id, title="Cyber Fraud Awareness",
                        source_url="https://example.org/awareness.pdf")
    content = b"Sample PDF content"
    version = DocumentVersion(document_id=document.id, version_number=1,
        content_hash=hashlib.sha256(content).hexdigest(), storage_key="rbi/awareness/v1.pdf",
        source_url=document.source_url, file_size_bytes=len(content),
        fetched_at=datetime.now(timezone.utc))
    chunk = DocumentChunk(version_id=version.id, chunk_index=0,
        content="Never share your UPI PIN.", section_title="UPI Fraud",
        page_start=1, page_end=1, token_count=7, pipeline_version="v1",
        chunk_metadata={"language": "en", "content_type": "paragraph"})
    chunk.version = version
    assert chunk in version.chunks
    assert chunk.embedding is None and chunk.embedding_model is None
    assert chunk.chunk_metadata["language"] == "en"
    assert DocumentChunk.__table__.c.embedding.type.dim == settings.EMBEDDING_DIMENSION
    print("Document chunk model verified")
    print(CreateTable(DocumentChunk.__table__).compile(dialect=postgresql.dialect()))
    for index in DocumentChunk.__table__.indexes:
        print(CreateIndex(index).compile(dialect=postgresql.dialect()))


if __name__ == "__main__":
    test_model()
```

Run from project root: `uv run --no-project python -m scripts.test_document_chunk_model`.

Expected DDL includes VECTOR(768), JSONB, generated TSVECTOR STORED, composite uniqueness and GIN index. Sample token count is illustrative, not tokenizer output. Do not run metadata.create_all(); use Alembic after all seven models are defined. Compilation does not prove the database accepts the DDL.

## 7. Production caveats and validation backlog

- Validate nonempty text including whitespace beyond SQL trim; validate metadata is a JSON object and model/pipeline identifiers are nonempty. Table model construction alone is not reliable input validation; use explicit schemas and service checks.
- Validate finite, nonzero vectors, correct dimensions and compatible model configuration before publication. pgvector commonly returns NumPy arrays on reads; convert explicitly for API serialization as needed.
- Pin dimension in reviewed migrations. Changing the environment variable does not migrate an existing column. Re-embedding and schema migration may be needed.
- Plain JSONB does not reliably track in-place dictionary mutations; assign a new dictionary or configure mutable tracking.
- Validate page_end against version page_count and token_count using a named tokenizer; current constraints cannot enforce those cross-record facts.
- One chunk set per document version is supported. Separate processing runs or staging are needed for parallel pipeline experiments and safe reprocessing without breaking historical citations.
- Publication must verify all expected chunks and embeddings, serialize competing publishers, and bump knowledge-base revision atomically. No publication service is implemented yet.
- Generated column and GIN index add storage and write overhead. Evaluate multilingual tokenization and lexical ranking before tuning.
- No local Python execution, live PostgreSQL constraint testing, or retrieval benchmark was performed while preparing this document.

## 8. Next steps

1. Verify DocumentChunk model locally.
2. Implement fraud_categories: hierarchy, self-referencing FK, unique slugs and cycle prevention.
3. Implement chunk_categories: many-to-many mapping and composite primary key.
4. Implement knowledge_base_state: singleton revision for cache invalidation.
5. Configure Alembic, review and apply initial migration; test database constraints and vector/FTS behavior.
6. Build ingestion, embedding generation, exact dense and lexical retrieval; evaluate hybrid retrieval and HNSW later.
