# 21 — PostgreSQL and pgvector ingestion

**Project:** CyberShield AI  
**Date:** 2026-12-12  
**Scope:** Store the validated embedding corpus as unpublished document versions.  
**Status:** Implemented against the existing repository schema; five offline input tests passed.
Live PostgreSQL execution and committed row verification remain to be performed on the
developer machine.

## 1. Baseline from the actual embedding reports

| Document | Candidates | Generated | Invalid | Generation time (s) |
|---|---:|---:|---:|---:|
| Digital Threat Report 2024 (BFSI) | 139 | 139 | 0 | 86.34 |
| CyberSafety | 32 | 32 | 0 | 17.10 |
| Total | 171 | 171 | 0 | 103.44 |

Model: gemini-embedding-2, dimension 768, asymmetric QA format qa-v1.
Reported norms are within roughly 0.00000053 of one. The earlier live generation
recovered from three HTTP 429 failures. These results validate vector structure,
not the quality of semantic retrieval.

## 2. Reuse our existing database

The following GitHub files were inspected on the master branch:
- app/db/database.py — SQLModel engine and pooled connections
- app/core/config.py — settings.DATABASE_URL and EMBEDDING_DIMENSION
- app/models/knowledge_source.py
- app/models/document.py
- app/models/document_version.py
- app/models/document_chunk.py
- app/models/knowledge_base_state.py
- alembic/versions/acb42c6acc37_initial_knowledge_base_schema.py

Repository: https://github.com/Arvind-kumar-08/CyberShield_AI

No additional migration, database, external service, model, or API key is needed
for this stage. The schema already has a VECTOR(768) column and generated TSVECTOR.

### Data mapping

| Table | What it represents | What gets inserted |
|---|---|---|
| knowledge_sources | Publishing organization | CERT-In and Ministry of Home Affairs, if absent |
| documents | Logical source document | Two documents, if absent |
| document_versions | Immutable original PDF version | Local PDF SHA-256, storage key, byte size, physical page count, source URL, date |
| document_chunks | Retrieval passages | 139 + 32 records with content, vector, source pages, model identity and JSONB provenance |
| knowledge_base_state | Published knowledge-base revision | Read and lock existing row; do not increment it |
| fraud_categories / chunk_categories | Topic taxonomy and assignment | No changes in this module |

The current ORM calls the metadata attribute **chunk_metadata**, even though the
PostgreSQL column is **metadata**. The loader uses this exact mapping.
The search_vector column is database-generated from section_title and content
using PostgreSQL's simple text-search configuration with title weighting. We do
not manually insert the generated column or change its existing GIN index.

### Document source catalog

The catalog includes the known local source SHA-256s and expected counts, and
lists the relevant official publication URLs. The CERT-In publication listing
dates the launch on April 7, 2025, despite the title saying 2024. The MHA download
listing dates the handbook December 3, 2018.

- https://www.cert-in.org.in/PDF/Digital_Threat_Report_2024.pdf
- https://www.cert-in.org.in/s2cMainServlet?CACODE=CICA-2025-3388&pageid=PUBADV01
- https://www.mha.gov.in/cyber-information-security-division
- https://www.mha.gov.in/files/downloads_documents/CyberSafety_English_Web_03122018_0.pdf

Both original local PDF hashes and page counts matched the previous extraction
reports. The official remote PDFs were not downloaded and compared byte-for-byte;
in particular, the current MHA listing reports a different file size from the
local handbook. Hence verified_at remains NULL. Before publication, confirm those
source links and that local file content corresponds to the intended documents.
Historical guidance is not automatically current guidance. The required fetched_at
field records first local ingestion time here, not a claimed original download time.
The storage_key is the existing project-relative local PDF path; no files are
copied to object storage.

## 3. Import flow

    original PDF + catalog + full extraction manifest
                          |
       embedding manifest + completed report + vectors
                          |
              Validate all documents on disk
                          |
                  Begin DB transaction
                          |
              Lock cooperating importer + KB state
                          |
           Source -> Document -> Version -> Chunks
                          |
            Flush, expire ORM objects, read back
                          |
      Exact counts, original chunk indices, JSONB, model,
      vector float32 data, and generated lexical vector
                          |
      Commit both documents or rollback the whole import
                          |
              Local ingestion report (unpublished)

Nothing is submitted to Gemini. All candidate and embedding files are read-only.
The JSON reports and SHA checks protect against accidental mismatches; they are
not signatures against a malicious party able to rewrite all the files.

### Idempotency and conflict handling

- Source identity = existing unique source name; website URL must match.
- Logical document lookup = source plus source_url or title; any conflicting
  metadata or ambiguous duplicate match fails closed.
- Version identity = document_id + exact PDF content SHA-256.
- Chunk identity = version_id + original chunk_index.
- A transaction-scoped advisory lock serializes cooperating import CLI processes.
  The database constraints enforce version/hash and chunk-index uniqueness;
  the logical document identity is not independently database-unique in the
  current schema. Future admin writers must follow the same lock protocol or
  introduce an appropriate unique constraint.
- Existing ready/unpublished versions must match the artifacts exactly. If they
  already match, skip all inserts and verify their contents.
- Existing conflicting versions, inactive sources/documents, already published
  versions or different embeddings are not overwritten. Existing partial data
  must be investigated rather than silently repaired.
- On any exception, rollback both documents' inserts. File report creation is
  after database commit; if writing the local report fails, rerun the same CLI.
- A re-embedding of the same PDF with a different embedding configuration would
  need an explicit migration/re-index strategy, because current version identity
  disallows multiple chunk sets for the same content hash.

### Staging versus publication

Versions are stored as status=ready and is_current=false. This does not make them
available to the future production retrieval service. The existing revision is
unchanged; Redis is untouched. Online retrieval must filter for published,
current versions and active documents and sources. A later explicit publication
transaction will change the status/current flags and increment the revision
atomically, after search quality evaluation. Run this script only in development
or testing configuration; it rejects APP_ENV=production.

## 4. Installation and file placement

Create the following files in the existing repo, preserving prior modules:

    app/services/ingestion/vector_store.py
    scripts/ingest_embeddings.py
    data/evaluation/ingestion/source_catalog.json
    tests/test_ingest_embeddings.py
    docs/21_POSTGRESQL_PGVECTOR_INGESTION.md

Use the main .venv, not .venv-docling. The existing requirements already contain
SQLModel, SQLAlchemy, psycopg[binary], pgvector, Alembic, and Pydantic Settings.
The previous embedding scripts must remain present; the loader reuses their
validation functions. No fresh database-specific dependencies are required.

Make sure data/raw/CyberSafety.pdf and data/raw/digital-threat-report-2024.pdf
still exist with their original bytes. Preserve the full processed Docling and
embedding directories exactly as generated. Do not put database credentials,
API keys, raw copyrighted documents or unnecessarily large generated embedding
artifacts into Git. The small source catalog is configuration.

## 5. Windows CMD commands

From your CyberShield_AI project root:

    .venv\Scripts\activate.bat
    docker compose up -d postgres
    docker compose ps postgres
    .venv\Scripts\python.exe -m alembic current

If the previously created PostgreSQL database has not applied the migration,
check your .env and existing vector extension, then run the existing migration
with `uv run --no-project alembic upgrade head` from the active environment.
Do not reset Docker volumes. A healthy existing database may already be at head.

### Step A — run offline tests

    .venv\Scripts\python.exe -m unittest discover -s tests -p test_ingest_embeddings.py -v

The tests generate small synthetic fixtures and use a fake embedding provider.
They do not inspect or write the real database.

### Step B — preflight (no DB connection)

    .venv\Scripts\python.exe -m scripts.ingest_embeddings --dry-run

Expected:
    digital-threat-report-2024.pdf: 139 validated vectors
    CyberSafety.pdf: 32 validated vectors
    Total: 171
    Dry run complete. No database changes or API calls.

### Step C — apply transaction

    .venv\Scripts\python.exe -m scripts.ingest_embeddings --apply

Expected first-run result: two staged versions, 171 verified chunks,
171 inserted chunks if neither version already exists, status=ready,
is_current=false for both. The knowledge-base revision remains unchanged.
The report prints real database UUIDs and writes:

    data/evaluation/ingestion/ingestion_report.json

### Step D — check idempotency and committed contents

Run the CLI again without modifying data:

    .venv\Scripts\python.exe -m scripts.ingest_embeddings --verify-only

Expected total_verified_chunks=171, total_inserted_chunks=0. This opens its
own database transaction, reads the committed rows, and creates
ingestion_verification_report.json. The verification transaction only reads
and obtains locks; no inserts/updates/deletes occur.

You can also repeat --apply: matching staged versions result in zero inserts.

### Step E — inspect SQL directly (optional)

Open psql with Docker Compose using the environment variables inside the
container, rather than assuming a database user:

    docker compose exec postgres sh -c "psql -U $POSTGRES_USER -d $POSTGRES_DB"

Use the SQL below. The filter selects only the two known local PDF hashes, so
other data in the same database is not mistaken for this corpus.

    SELECT d.title,
           dv.status,
           dv.is_current,
           COUNT(dc.id) AS chunks,
           COUNT(dc.embedding) AS vectors,
           MIN(vector_dims(dc.embedding)) AS min_dims,
           MAX(vector_dims(dc.embedding)) AS max_dims,
           COUNT(dc.search_vector) AS lexical_vectors
    FROM document_versions dv
    JOIN documents d ON d.id = dv.document_id
    JOIN document_chunks dc ON dc.version_id = dv.id
    WHERE dv.content_hash IN (
      '8e222744e648b2d694c98b3e4781bbd60de4ca9cea441af986daf28258a5da4e',
      'e9dff11c3d63a03ee5244309ac04233cc9efbbb74d1536edefb6acfb59786bc4'
    )
    GROUP BY d.title, dv.status, dv.is_current
    ORDER BY d.title;

Expected counts of 32 and 139, dimension 768, matching lexical vector counts,
status ready and is_current false.

    SELECT revision FROM knowledge_base_state WHERE id = 1;
    \q

## 6. Technical concepts used

| Concept | How it applies |
|---|---|
| ORM / SQLModel | Existing Python models map to PostgreSQL tables; SQLAlchemy issues parameterized SQL. |
| ETL | Load the already-extracted, transformed and embedded artifacts into the database. |
| SQLAlchemy Session | Unit of work collecting ORM inserts and readback checks. |
| Connection pooling | Reuse the existing engine and settings rather than a separate DB connection configuration. |
| ACID transactions | Both PDF versions and all 171 chunks commit together, or changes rollback. |
| Flush vs commit | Flush sends statements inside the transaction; commit makes the transaction durable and visible. |
| Identity map / expire | Expire objects after flush to ensure verification fetches actual stored data. |
| Referential integrity | FK relationships ensure a chunk has a valid version, version a valid document and document a valid source. |
| Natural and surrogate keys | Source/hash/index identify data logically; UUIDs provide database row identity. |
| Uniqueness constraints | Prevent duplicate version numbering, duplicate content hashes per document and duplicate chunk indices. |
| Transaction-scoped advisory lock | Serialize cooperating importers without inventing a new lock table. |
| Row-level lock | FOR UPDATE protects the KB revision and existing source/version rows during staging. |
| Idempotent import | Re-running with the same artifacts does not duplicate rows or modify their metadata. |
| Fail-closed validation | Refuse conflicting metadata, incomplete outputs, mismatched hashes or vectors. |
| pgvector | PostgreSQL extension defining vector column types, distance operations and optional indexes. |
| Float32 | pgvector vector elements use single precision; normalize expected comparison to IEEE-754 32-bit bytes to verify round-trip data exactly. |
| JSONB | Retains source pages, item references, origin chunk indices and embedding input/version provenance. |
| Generated columns | PostgreSQL derives search_vector from section title and content automatically. |
| TSVECTOR and lexemes | Text-search representation enables keyword matching and ranking. |
| GIN index | Existing inverted index accelerates lexical retrieval; no dense index is added yet. |
| Provenance | SHA-256, source URLs and physical PDF pages retain traceability. |
| Version lifecycle | Ready staging is separate from published/current serving state. |
| Knowledge-base revision | Later increments identify a new published corpus and support cache invalidation. |
| Verification vs evaluation | Database row/vector matching proves persistence, not relevance to questions. |

## 7. Verification and next steps

Offline tests in the assistant workspace passed for complete two-document input,
modified raw PDF rejection, vector tampering rejection, partial extraction rejection,
and incomplete report rejection. The source catalog was checked against the actual
local PDF SHA-256s, 38 and 48 physical pages, and source cover titles. The code was
syntax-checked; no live PostgreSQL instance or installed SQLModel/pgvector stack was
available in that workspace, so ORM execution and database round-trip require the
developer's `--apply` and `--verify-only` runs. No Git changes/pushes were performed.

Next module: implement an offline retrieval playground for the staged version IDs
with exact cosine-distance ranking and PostgreSQL lexical ranking; evaluate dense,
sparse and hybrid methods against independently labeled cybersecurity questions.
For 171 rows, exact nearest-neighbor search is an appropriate baseline. HNSW can be
introduced later if latency and scale justify it. Keep public retrieval restricted
to published current documents; audit/evaluation access is explicitly scoped to
the staged versions. After evaluation and confirmation of source provenance, add
an explicit publication transaction and cache-revision mechanism.
