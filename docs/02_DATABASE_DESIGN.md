# CyberShield AI — Database Design

**Status:** Proposed, not implemented or verified  
**Version:** 0.1 — MVP design

## 1. Purpose
CyberShield AI provides source-grounded cyber fraud awareness and consumer protection guidance. PostgreSQL 16 with pgvector is the persistent store; Redis is a disposable cache and temporary coordination layer. Public informational queries do not require login. JWT, users and refresh-session tables are excluded from the MVP. Private server-side conversation history and remote admin access are deferred until access controls exist.

## 2. Design conventions
- UUID primary keys, timezone-aware timestamps (TIMESTAMPTZ), foreign keys and explicit constraints.
- Original documents in local file storage initially, object storage later; store immutable storage keys and SHA-256 hashes in PostgreSQL.
- SQLModel and Alembic manage schema changes. Do not use create_all as the migration mechanism.
- Use a separate database and non-superuser application role. Local shared Docker infrastructure is acceptable; production isolation is a separate decision.
- Embedding dimension 768 is provisional; verify the chosen model and configuration. Do not mix incompatible embedding spaces.

## 3. Relationships
```mermaid
erDiagram
 KNOWLEDGE_SOURCES ||--o{ DOCUMENTS : publishes
 DOCUMENTS ||--o{ DOCUMENT_VERSIONS : has
 DOCUMENT_VERSIONS ||--o{ DOCUMENT_CHUNKS : contains
 DOCUMENT_CHUNKS ||--o{ CHUNK_CATEGORIES : classified_by
 FRAUD_CATEGORIES ||--o{ CHUNK_CATEGORIES : categorizes
 FRAUD_CATEGORIES o|--o{ FRAUD_CATEGORIES : parent
```

## 4. Initial schema (proposed)
PK = primary key; FK = foreign key; UQ = unique. Required unless explicitly nullable. Timestamp defaults are UTC-aware database timestamps. UUID generation will be defined in the model/migration implementation.

### knowledge_sources
One row per publisher, e.g. RBI or CERT-In.

| Column | Type | Constraint / purpose |
|---|---|---|
| id | UUID | PK |
| name | VARCHAR(150) | UQ; publisher name |
| website_url | TEXT | Official homepage |
| description | TEXT | Nullable |
| is_active | BOOLEAN | Default true |
| created_at | TIMESTAMPTZ | Creation |
| updated_at | TIMESTAMPTZ | Updated on modification |

### documents
Stable logical document identity; revisions are separate.

| Column | Type | Constraint / purpose |
|---|---|---|
| id | UUID | PK |
| source_id | UUID | FK knowledge_sources.id |
| title | VARCHAR(500) | Document title |
| source_url | TEXT | Canonical source URL |
| document_type | VARCHAR(30) | pdf/html/json |
| language | VARCHAR(10) | Language code |
| jurisdiction | VARCHAR(50) | Applicable region |
| is_active | BOOLEAN | Default true |
| created_at | TIMESTAMPTZ | Creation |
| updated_at | TIMESTAMPTZ | Updated on modification |

Unique (source_id, source_url, language); confirm identity rules against collected documents.

### document_versions
Immutable source snapshots; keep previous published content available while processing replacements.

| Column | Type | Constraint / purpose |
|---|---|---|
| id | UUID | PK |
| document_id | UUID | FK documents.id |
| version_number | INTEGER | Positive |
| content_hash | CHAR(64) | SHA-256 of source bytes |
| storage_key | TEXT | Immutable file reference |
| file_size_bytes | BIGINT | Nonnegative |
| publication_date | DATE | Nullable if unknown |
| fetched_at | TIMESTAMPTZ | Acquisition time |
| verified_at | TIMESTAMPTZ | Nullable until reviewed |
| page_count | INTEGER | Nullable for non-PDF sources |
| status | VARCHAR(30) | pending/processing/ready/published/superseded/failed |
| is_current | BOOLEAN | Default false |
| created_at | TIMESTAMPTZ | Creation |

Unique (document_id, version_number), unique (document_id, content_hash). Partial unique index on document_id WHERE is_current ensures at most one current revision. Current implies published and verified. Publication atomically supersedes the old version, activates the new version and increments the knowledge-base revision after validating all chunks and embeddings.

### document_chunks
Retrieval units with provenance.

| Column | Type | Constraint / purpose |
|---|---|---|
| id | UUID | PK |
| version_id | UUID | FK document_versions.id |
| chunk_index | INTEGER | Nonnegative |
| content | TEXT | Nonblank |
| section_title | TEXT | Nullable |
| page_start | INTEGER | Nullable, positive if present |
| page_end | INTEGER | Nullable, >= page_start when present |
| token_count | INTEGER | Nonnegative; tokenizer recorded in metadata |
| embedding | VECTOR(768) | Nullable during processing |
| embedding_model | VARCHAR(100) | Nullable until embedded; exact model/config identity |
| search_vector | TSVECTOR | Generated or maintained lexical index input |
| metadata | JSONB | Default empty object; parser/chunker details |
| created_at | TIMESTAMPTZ | Creation |

Unique (version_id, chunk_index). Use a consistent embedding configuration for all searchable chunks. Re-embedding and chunking changes require a controlled rebuild; exact revision strategy to be finalized before implementation. SQLModel attribute for metadata may need a different Python name (e.g. chunk_metadata) because metadata is reserved by SQLAlchemy.

### fraud_categories
| Column | Type | Constraint / purpose |
|---|---|---|
| id | UUID | PK |
| name | VARCHAR(100) | Display name |
| slug | VARCHAR(100) | UQ |
| description | TEXT | Nullable |
| parent_id | UUID | Nullable FK fraud_categories.id |
| is_active | BOOLEAN | Default true |
| created_at | TIMESTAMPTZ | Creation |

Prevent self-parenting and category cycles in validated writes.

### chunk_categories
| Column | Type | Constraint / purpose |
|---|---|---|
| chunk_id | UUID | FK document_chunks.id; composite PK |
| category_id | UUID | FK fraud_categories.id; composite PK |

### knowledge_base_state
| Column | Type | Constraint / purpose |
|---|---|---|
| id | SMALLINT | PK, CHECK id = 1 |
| revision | BIGINT | Nonnegative, default 0 |
| updated_at | TIMESTAMPTZ | Last publication change |

Singleton row seeded by migration. Increment transactionally for any change affecting published retrieval, including deactivation and category changes. Cache keys include revision and pipeline configuration; bypass cache if revision cannot be read.

## 5. Indexes and integrity
B-tree indexes for FK lookups not already covered by unique indexes; reverse category lookup index on chunk_categories.category_id. GIN on search_vector for lexical retrieval. Benchmark exact vector retrieval first, then HNSW cosine index and recall under current-version filters. PostgreSQL full-text search is not native BM25. Multilingual lexical configuration must be evaluated. Prefer restricted deletion for source/version history; explicit maintenance jobs for purging. Cascading junction cleanup is acceptable. Validate page ranges, status values, and required embedding metadata in migrations.

## 6. Future modules (not yet finalized schemas)
| Table | Intended fields / purpose |
|---|---|
| ingestion_jobs | id, version_id, status, attempts, sanitized_error, timestamps |
| fraud_indicators | id, category_id, evidence_chunk_id, description |
| fraud_analyses | id, analysis_type, sanitized_result, created_at, expires_at; optional persistence only |
| analysis_indicators | analysis_id, indicator_id |
| rag_query_logs | id, request_id, cache_hit, retrieval_ms, generation_ms, token counts, status, created_at; no raw sensitive query |
| retrieval_traces | query_log_id, chunk_id, rank, scores |
| evaluation_cases | id, question, expected behavior, relevant evidence |
| evaluation_results | case_id, run_id, pipeline_version, metrics |

Conversation/message/citation/feedback tables are deferred; local conversation history first. Do not treat anonymous identifiers as authentication. Define full columns, constraints, retention and access controls before introducing each future table.

## 7. Privacy and safety
Do not persist raw suspicious SMS, OTPs, banking credentials or screenshots by default. Cache only public, non-personalized knowledge answers. Redact logs; limit request size and rate. Admin endpoints remain local/private until protected. Responses describe evidence and warning signs rather than guarantee fraud detection. Verify source rights and freshness before publication.

## 8. Migration and verification plan
1. Create dedicated database and role; enable vector extension with administrator privileges.
2. Verify application-role connection and database ownership.
3. Configure SQLModel and Alembic; create initial migration for the seven knowledge-base tables.
4. Review generated SQL and run upgrade on the development database.
5. Test constraints, duplicate detection, current-version publication, and rollback on a disposable database.
6. Record migration revision and actual schema changes here after verification.

## 9. Decision log
- 2026-12-05: No JWT or account registration in MVP (user decision).
- Proposed: PostgreSQL/pgvector, Redis, versioned documents, UUIDs, Alembic, local filesystem first. These are design choices, not deployed functionality.
- Pending: actual database credentials/container status, source reuse terms, embedding compatibility, parser/chunker configuration and operational retention limits.
