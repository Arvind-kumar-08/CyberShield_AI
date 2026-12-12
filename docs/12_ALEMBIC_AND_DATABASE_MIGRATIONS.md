# CyberShield AI — Alembic and Database Migrations

**Phase 3 | Consolidated implementation and technical study guide | 6 December 2026**

## 1. Scope and evidence

Goal: manage the seven knowledge-base tables through reproducible PostgreSQL migrations rather than runtime `create_all()`. Stack: SQLModel, SQLAlchemy, psycopg, PostgreSQL 16 with pgvector, Alembic, Pydantic Settings, uv and requirements.txt. No JWT or user authentication is introduced.

| Stage | Status |
|---|---|
| Alembic initialization | Confirmed by user terminal output |
| Environment configuration | User moved forward; local file not inspected |
| Initial revision generation | Confirmed: acb42c6acc37 |
| Migration review and offline SQL | Confirmed by uploaded migration and pasted SQL |
| Live upgrade and schema verification | Assumed completed; no execution output supplied |
| Fraud taxonomy seeding | Assumed completed; no execution output supplied |
| Migration round-trip testing | Deferred by user; test connection failed authentication |
| Database integration testing | Deferred until dedicated testing phase |

This document records the implementation supplied during the lessons, not a certification that the local repository or database passed tests. The corrected migration included below was inspected and Python syntax parsed. The actual PostgreSQL database was not accessed. The test database is optional at this stage; do not run destructive tests on development data.

## 2. Architecture and file layout

```text
CyberShield_AI/
  alembic.ini
  alembic/
    env.py
    script.py.mako
    versions/acb42c6acc37_initial_knowledge_base_schema.py
  app/core/config.py
  app/core/fraud_taxonomy.py
  app/db/database.py
  app/models/                 # seven registered SQLModel tables
  app/services/knowledge_base_state_service.py
  scripts/test_model_metadata.py
  scripts/seed_fraud_categories.py
  scripts/test_migration_roundtrip.py  # proposed, deferred
  docs/12_ALEMBIC_AND_DATABASE_MIGRATIONS.md
```

Flow: model imports → SQLModel.metadata → Alembic env.py → database reflection → candidate revision → manual review → offline SQL → live upgrade → verification → reference data seeding.

## 3. Initialization and configuration

From Windows CMD in the project root (initialize only once):

```cmd
.venv\Scripts\activate
uv pip check
uv run --no-project alembic init alembic
```

Keep generated logging configuration in alembic.ini. Use `script_location = %(here)s/alembic`, `prepend_sys_path = .`; do not store a real sqlalchemy.url in the tracked file. Load settings directly to avoid ConfigParser interpolation of percent-encoded credentials.

### app migration environment: alembic/env.py

```python
from logging.config import fileConfig
from alembic import context
from sqlalchemy import create_engine, pool
from sqlmodel import SQLModel
from app.core.config import settings
import app.models

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)
target_metadata = SQLModel.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=settings.DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(
        settings.DATABASE_URL, poolclass=pool.NullPool, echo=False
    )
    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
                compare_server_default=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
```

NullPool closes connections instead of retaining them for reuse; suitable for a short-lived migration runner. The application engine uses its own connection pool. Offline mode renders existing revision operations, not a live schema diff. Online mode connects to the database. Server-default comparison can produce false positives and may evaluate expressions on PostgreSQL. Review all generated changes.

### scripts/test_model_metadata.py

```python
from sqlalchemy.orm import configure_mappers
from sqlmodel import SQLModel
import app.models

EXPECTED = {"knowledge_sources", "documents", "document_versions",
            "document_chunks", "fraud_categories", "chunk_categories",
            "knowledge_base_state"}

if __name__ == "__main__":
    configure_mappers()
    actual = set(SQLModel.metadata.tables)
    assert actual == EXPECTED, (EXPECTED - actual, actual - EXPECTED)
    print(sorted(actual))
```

This checks registration and ORM relationships, not actual database constraints. Missing imports can lead autogenerate to suggest dropping tables.

## 4. Generate and review the revision

```cmd
uv run --no-project python -m scripts.test_model_metadata
docker compose ps
uv run --no-project alembic current
uv run --no-project alembic heads
```

For a fresh schema only, the historical command was:

```cmd
uv run --no-project alembic revision --autogenerate -m "initial knowledge base schema"
```

Do not regenerate this revision now. Inspect with `alembic history --verbose`, `alembic show head`, or open `code alembic\versions\acb42c6acc37_initial_knowledge_base_schema.py`. The generated revision had two missing type imports and no singleton seed. Replaced AutoString with sa.String, imported Vector and fixed dimension to 768, and added the seed INSERT. These changes were reflected in the user's offline SQL. Historical migrations should not depend on changing application settings or models. Once applied/shared, create a new revision for changes rather than rewriting history.

### Schema summary

| Table | Key design |
|---|---|
| knowledge_sources | UUID PK; unique name; active flag and timestamps |
| documents | UUID PK; source FK RESTRICT; allowed document types; nonblank title |
| document_versions | UUID PK; document FK RESTRICT; per-document version/hash uniqueness; status and size checks; at most one current published version |
| document_chunks | UUID PK; version FK RESTRICT; unique chunk index per version; page and token checks; vector(768); embedding/model pairing; JSONB; stored TSVECTOR |
| fraud_categories | UUID PK; unique slug; nullable self FK RESTRICT; no self-parent |
| chunk_categories | Composite PK; both FKs CASCADE; reverse category index |
| knowledge_base_state | Integer PK restricted to 1; positive BIGINT revision; seeded at 1 |

There are 18 explicit CHECK constraints and five explicitly created indexes, plus indexes backing primary/unique constraints. The partial unique index enforces at most one current version, not exactly one. Category self-parent prevention does not prevent longer cycles. UUID defaults are application-side. `onupdate=func.now()` is not a database trigger. The generated TSVECTOR uses simple tokenization, title weight A and content weight B. GIN accelerates matching; it is not BM25 or a vector ANN index. HNSW is deferred until retrieval benchmarks.

### Complete corrected revision (actual artifact)

```python
"""initial knowledge base schema

Revision ID: acb42c6acc37
Revises: 
Create Date: 2026-12-06 01:27:12.670057

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from pgvector.sqlalchemy import Vector

# revision identifiers, used by Alembic.
revision: str = 'acb42c6acc37'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # ### commands auto generated by Alembic - please adjust! ###
    op.create_table('fraud_categories',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=100), nullable=False),
    sa.Column('slug', sa.String(length=100), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('parent_id', sa.Uuid(), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name='ck_category_slug_format'),
    sa.CheckConstraint('length(trim(name)) > 0', name='ck_category_name_not_empty'),
    sa.CheckConstraint('parent_id IS NULL OR parent_id <> id', name='ck_category_not_own_parent'),
    sa.ForeignKeyConstraint(['parent_id'], ['fraud_categories.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('slug')
    )
    op.create_index(op.f('ix_fraud_categories_parent_id'), 'fraud_categories', ['parent_id'], unique=False)
    op.create_table('knowledge_base_state',
    sa.Column('id', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('revision', sa.BigInteger(), server_default=sa.text('1'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('id = 1', name='ck_kb_state_singleton'),
    sa.CheckConstraint('revision >= 1', name='ck_kb_state_revision_positive'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('knowledge_sources',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('name', sa.String(length=150), nullable=False),
    sa.Column('website_url', sa.Text(), nullable=False),
    sa.Column('description', sa.Text(), nullable=True),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name')
    )
    op.create_table('documents',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('source_id', sa.Uuid(), nullable=False),
    sa.Column('title', sa.String(length=500), nullable=False),
    sa.Column('source_url', sa.Text(), nullable=False),
    sa.Column('document_type', sa.String(length=30), nullable=False),
    sa.Column('language', sa.String(length=10), nullable=False),
    sa.Column('jurisdiction', sa.String(length=50), nullable=False),
    sa.Column('is_active', sa.Boolean(), server_default=sa.text('true'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("document_type IN ('pdf', 'html', 'json')", name='ck_documents_document_type'),
    sa.CheckConstraint('length(trim(title)) > 0', name='ck_documents_title_not_empty'),
    sa.ForeignKeyConstraint(['source_id'], ['knowledge_sources.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_documents_source_id'), 'documents', ['source_id'], unique=False)
    op.create_table('document_versions',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('document_id', sa.Uuid(), nullable=False),
    sa.Column('version_number', sa.Integer(), nullable=False),
    sa.Column('content_hash', sa.CHAR(length=64), nullable=False),
    sa.Column('storage_key', sa.Text(), nullable=False),
    sa.Column('source_url', sa.Text(), nullable=False),
    sa.Column('file_size_bytes', sa.BigInteger(), nullable=False),
    sa.Column('publication_date', sa.Date(), nullable=True),
    sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('verified_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('page_count', sa.Integer(), nullable=True),
    sa.Column('status', sa.String(length=30), server_default='pending', nullable=False),
    sa.Column('is_current', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("NOT is_current OR status = 'published'", name='ck_version_current_published'),
    sa.CheckConstraint("content_hash ~ '^[0-9a-f]{64}$'", name='ck_version_content_hash'),
    sa.CheckConstraint("status IN ('pending', 'processing', 'ready', 'published', 'failed')", name='ck_version_status'),
    sa.CheckConstraint('file_size_bytes > 0', name='ck_version_file_size'),
    sa.CheckConstraint('page_count IS NULL OR page_count > 0', name='ck_version_page_count'),
    sa.CheckConstraint('version_number > 0', name='ck_version_number_positive'),
    sa.ForeignKeyConstraint(['document_id'], ['documents.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('document_id', 'content_hash', name='uq_document_content_hash'),
    sa.UniqueConstraint('document_id', 'version_number', name='uq_document_version_number')
    )
    op.create_index('uq_document_current_version', 'document_versions', ['document_id'], unique=True, postgresql_where=sa.text('is_current = true'))
    op.create_table('document_chunks',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('version_id', sa.Uuid(), nullable=False),
    sa.Column('chunk_index', sa.Integer(), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('section_title', sa.Text(), nullable=True),
    sa.Column('page_start', sa.Integer(), nullable=True),
    sa.Column('page_end', sa.Integer(), nullable=True),
    sa.Column('token_count', sa.Integer(), nullable=False),
    sa.Column('embedding', Vector(768), nullable=True),
    sa.Column('embedding_model', sa.String(length=100), nullable=True),
    sa.Column('pipeline_version', sa.String(length=50), nullable=False),
    sa.Column('search_vector', postgresql.TSVECTOR(), sa.Computed("\n                setweight(\n                    to_tsvector(\n                        'simple',\n                        coalesce(section_title, '')\n                    ),\n                    'A'\n                )\n                ||\n                setweight(\n                    to_tsvector(\n                        'simple',\n                        content\n                    ),\n                    'B'\n                )\n                ", persisted=True), nullable=False),
    sa.Column('metadata', postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('\n            (embedding IS NULL AND embedding_model IS NULL)\n            OR\n            (embedding IS NOT NULL AND embedding_model IS NOT NULL)\n            ', name='ck_chunk_embedding_model'),
    sa.CheckConstraint('\n            (page_start IS NULL AND page_end IS NULL)\n            OR\n            (\n                page_start IS NOT NULL\n                AND page_end IS NOT NULL\n                AND page_start >= 1\n                AND page_end >= page_start\n            )\n            ', name='ck_chunk_page_range'),
    sa.CheckConstraint('chunk_index >= 0', name='ck_chunk_index_non_negative'),
    sa.CheckConstraint('length(trim(content)) > 0', name='ck_chunk_content_not_empty'),
    sa.CheckConstraint('token_count > 0', name='ck_chunk_token_count_positive'),
    sa.ForeignKeyConstraint(['version_id'], ['document_versions.id'], ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('version_id', 'chunk_index', name='uq_version_chunk_index')
    )
    op.create_index('ix_document_chunks_search_vector', 'document_chunks', ['search_vector'], unique=False, postgresql_using='gin')
    op.create_table('chunk_categories',
    sa.Column('chunk_id', sa.Uuid(), nullable=False),
    sa.Column('category_id', sa.Uuid(), nullable=False),
    sa.ForeignKeyConstraint(['category_id'], ['fraud_categories.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['chunk_id'], ['document_chunks.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('chunk_id', 'category_id')
    )
    op.create_index(op.f('ix_chunk_categories_category_id'), 'chunk_categories', ['category_id'], unique=False)
    op.execute(sa.text("INSERT INTO knowledge_base_state (id, revision) VALUES (1, 1)"))
    # ### end Alembic commands ###


def downgrade() -> None:
    """Downgrade schema."""
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index(op.f('ix_chunk_categories_category_id'), table_name='chunk_categories')
    op.drop_table('chunk_categories')
    op.drop_index('ix_document_chunks_search_vector', table_name='document_chunks', postgresql_using='gin')
    op.drop_table('document_chunks')
    op.drop_index('uq_document_current_version', table_name='document_versions', postgresql_where=sa.text('is_current = true'))
    op.drop_table('document_versions')
    op.drop_index(op.f('ix_documents_source_id'), table_name='documents')
    op.drop_table('documents')
    op.drop_table('knowledge_sources')
    op.drop_table('knowledge_base_state')
    op.drop_index(op.f('ix_fraud_categories_parent_id'), table_name='fraud_categories')
    op.drop_table('fraud_categories')
    # ### end Alembic commands ###
```

## 5. Offline and live validation

```cmd
uv run --no-project alembic upgrade head --sql
uv run --no-project alembic upgrade head --sql > initial_migration.sql
```

The user supplied SQL containing BEGIN, seven application tables, alembic_version, all five indexes, VECTOR(768), generated TSVECTOR, JSONB, singleton INSERT, revision INSERT and COMMIT. Offline rendering does not validate server privileges or execute SQL.

Before live upgrade verify correct database, extension, permissions and absence of unexpected tables:

```cmd
docker compose exec postgres psql -h 127.0.0.1 -U cybershield_user -d cybershield_db -W
```

```sql
SELECT current_database(), current_user;
SELECT extname, extversion FROM pg_extension WHERE extname='vector';
SELECT has_schema_privilege(current_user,'public','CREATE');
\dt
\q
```

```cmd
uv run --no-project alembic upgrade head
uv run --no-project alembic current
uv run --no-project alembic check
```

Expected current: acb42c6acc37 (head). Expected check: No new upgrade operations detected. Check detects supported metadata differences only, not all drift. Never use stamp to conceal an unapplied migration.

Inspect actual schema in psql:

```sql
\dt
\d+ document_chunks
\d+ document_versions
\d+ fraud_categories
\d+ chunk_categories
\d+ knowledge_base_state
SELECT tablename,indexname,indexdef FROM pg_indexes
WHERE schemaname='public' ORDER BY tablename,indexname;
SELECT conrelid::regclass AS table_name, conname,
       pg_get_constraintdef(oid) AS definition
FROM pg_constraint WHERE connamespace='public'::regnamespace
ORDER BY table_name,conname;
SELECT * FROM knowledge_base_state;
SELECT * FROM alembic_version;
```

Expected eight tables including Alembic internal table; singleton revision 1 before taxonomy seeding. PostgreSQL transactional DDL makes the initial migration atomic, including seed and revision recording. Not all DDL can run in a transaction (e.g. CREATE INDEX CONCURRENTLY).

## 6. Fraud taxonomy and idempotent seeding

Application-defined taxonomy, not an official government classification. Four parents and 17 children. The following is the lesson implementation.

### app/core/fraud_taxonomy.py

```python
FRAUD_TAXONOMY = {
    "financial-fraud": {"name": "Financial Fraud", "children": {
        "upi-fraud": "UPI Fraud", "qr-code-fraud": "QR Code Fraud",
        "banking-fraud": "Banking Fraud", "investment-fraud": "Investment Fraud",
        "loan-fraud": "Loan Fraud", "card-fraud": "Credit and Debit Card Fraud"}},
    "social-engineering": {"name": "Social Engineering", "children": {
        "phishing": "Phishing", "smishing": "Smishing", "vishing": "Vishing",
        "digital-arrest-fraud": "Digital Arrest Fraud", "remote-access-fraud": "Remote Access Fraud"}},
    "identity-fraud": {"name": "Identity Fraud", "children": {
        "identity-theft": "Identity Theft", "account-takeover": "Account Takeover",
        "social-media-impersonation": "Social Media Impersonation"}},
    "employment-shopping-fraud": {"name": "Employment and Shopping Fraud", "children": {
        "fake-job-fraud": "Fake Job Fraud", "online-shopping-fraud": "Online Shopping Fraud",
        "lottery-prize-fraud": "Lottery and Prize Fraud"}},
}
```

### scripts/seed_fraud_categories.py

```python
import logging
from uuid import UUID, uuid4
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, select
import app.models
from app.core.fraud_taxonomy import FRAUD_TAXONOMY
from app.db.database import engine
from app.models.fraud_category import FraudCategory
from app.services.knowledge_base_state_service import increment_knowledge_base_revision

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def ensure_category(session: Session, *, name: str, slug: str,
                    parent_id: UUID | None = None) -> tuple[UUID, bool]:
    statement = (insert(FraudCategory)
        .values(id=uuid4(), name=name, slug=slug, parent_id=parent_id)
        .on_conflict_do_nothing(index_elements=["slug"])
        .returning(FraudCategory.id))
    inserted_id = session.execute(statement).scalar_one_or_none()
    if inserted_id is not None:
        logger.info("Created category: %s", slug)
        return inserted_id, True
    existing = session.exec(select(FraudCategory).where(FraudCategory.slug == slug)).one()
    if existing.parent_id != parent_id:
        raise RuntimeError(f"Category hierarchy conflict: {slug}")
    logger.info("Category already exists: %s", slug)
    return existing.id, False


def seed_fraud_categories() -> None:
    inserted_count = skipped_count = 0
    with Session(engine) as session:
        with session.begin():
            for parent_slug, parent_data in FRAUD_TAXONOMY.items():
                parent_id, created = ensure_category(session, name=parent_data["name"], slug=parent_slug)
                inserted_count += int(created)
                skipped_count += int(not created)
                for child_slug, child_name in parent_data["children"].items():
                    _, created = ensure_category(session, name=child_name, slug=child_slug, parent_id=parent_id)
                    inserted_count += int(created)
                    skipped_count += int(not created)
            if inserted_count > 0:
                revision = increment_knowledge_base_revision(session)
                logger.info("Knowledge base revision updated to %s", revision)
    logger.info("Seeding completed: inserted=%s, skipped=%s", inserted_count, skipped_count)


if __name__ == "__main__":
    seed_fraud_categories()
```

The revision service performs UPDATE revision = revision + 1, updated_at = now() WHERE id = 1 RETURNING revision; caller owns commit. If singleton is missing, raise and rollback. Parent-first insertion satisfies FK dependencies. Unique slug conflict handling prevents duplicate inserts; existing names and active flags are preserved. Parent mismatch aborts the transaction. Under default READ COMMITTED, the subsequent SELECT can see a committed conflicting row. Concurrent administrative deletes/reparenting need additional coordination; run seeding as controlled initialization. Logs inside the transaction describe attempted changes, not guaranteed committed changes. Logging here is basic parameterized logging, not structured JSON logging.

```cmd
uv run --no-project python -m scripts.seed_fraud_categories
uv run --no-project python -m scripts.seed_fraud_categories
```

Expected first run: 21 inserted, revision 2. Second: 0 inserted, 21 skipped, revision 2 (assuming empty initial taxonomy and no other mutations).

```sql
SELECT COUNT(*) FROM fraud_categories;
SELECT COUNT(*) FILTER (WHERE parent_id IS NULL) AS parents,
       COUNT(*) FILTER (WHERE parent_id IS NOT NULL) AS children
FROM fraud_categories;
SELECT child.name, parent.name AS parent_category
FROM fraud_categories child LEFT JOIN fraud_categories parent ON child.parent_id=parent.id;
SELECT id, revision FROM knowledge_base_state;
```

Expected 21 total, 4 parents, 17 children. Future RAG uses taxonomy as classification/metadata boosting; hard filters may reduce recall. No classifier or retrieval implementation exists in this module.

## 7. Deferred testing and troubleshooting

User chose to postpone separate test database work until the testing phase. A test database is not required to run the MVP. Clear the temporary override in Windows CMD:

```cmd
set "DATABASE_URL="
uv run --no-project python -c "from app.db.database import engine; from sqlalchemy import text; c=engine.connect(); print(c.execute(text('SELECT current_database()')).scalar_one()); c.close()"
```

Expected cybershield_db. The actual test connection error was password authentication failed; an extra space before @ was visible in the supplied URL. Password correctness was not verified. Do not copy credentials from logs; rotate exposed credentials. A separate database on the same server shares roles and infrastructure, but extensions are installed per database. Environment variables override .env. URL-encode special characters. Do not reset the database to fix authentication.

Future round-trip plan (disposable test DB only): create cybershield_test_db, enable vector, grant privileges, override DATABASE_URL, verify actual connected database and server identity before any destructive command. Prefer a dedicated test-only role without development privileges and bind Alembic to the same verified connection. Never run downgrade on development/production data. Use a fresh database for each test or explicitly reset only the disposable target.

| Test stage | App tables | Categories | KB revision |
|---|---:|---:|---:|
| Fresh | 0 | — | — |
| Upgrade head | 7 | 0 | 1 |
| Seed | 7 | 21 | 2 |
| Seed again | 7 | 21 | 2 |
| Downgrade base | 0 | — | — |
| Re-upgrade | 7 | 0 | 1 |
| Repeat upgrade | 7 | 0 | 1 |

Use Alembic programmatic API `command.upgrade`, `command.downgrade`, `command.check` with `Config('alembic.ini')`; SQLAlchemy Inspector for table/column/index/constraint assertions. The previously proposed script uses a database-name guard, hardcoded initial revision and category count; strengthen target isolation before automating. Downgrade removes data, re-upgrade does not restore it. `alembic_version` may remain empty. pgvector remains separately provisioned. No round-trip success claimed.

Future integration cases: invalid FK, duplicate slug, invalid status/hash/page range, second current version, RESTRICT parent deletion, CASCADE link deletion, wrong vector dimension, generated search vector, atomic rollback, concurrent revision increments, missing singleton, seed hierarchy conflict. Use real PostgreSQL rather than SQLite for dialect-specific behavior. Add CI migration checks and backup/restore tests later.

## 8. Technical concept reference

The following index combines the initialization study guide with the later implementation lessons. Status is conceptual coverage, not local execution evidence.


Use the exact names below as search terms for independent study.

| Technical concept | Definition and project application | Status |
|---|---|---|
| Database Schema | Blueprint of tables, columns, types, constraints and indexes. Our seven models describe the intended schema. | Previously designed |
| Schema Evolution | Changing a schema over the application's lifetime while managing existing data. | Studied |
| Database Migration | A controlled change to schema or data, recorded as a migration script. | Studied |
| Schema Version Control | Tracking database changes as ordered revisions in source control. | Initialization |
| Data Definition Language (DDL) | SQL operations such as CREATE, ALTER and DROP that change schema. | Studied |
| Data Manipulation Language (DML) | Operations such as INSERT, UPDATE and DELETE that change records. | Studied; seeding later |
| Object-Relational Mapping (ORM) | Mapping Python objects to relational tables through SQLModel and SQLAlchemy. | Existing foundation |
| SQLAlchemy MetaData | Collection of table definitions that Alembic can compare with the database. | Configured in lesson |
| Model Registration | Importing all model modules so their table definitions populate metadata. | Configured in lesson |
| Database Introspection | Reading existing database definitions through SQLAlchemy inspection/reflection. | Covered in module |
| Schema Diffing | Comparing desired metadata with reflected database schema. | Covered in module |
| Migration Autogeneration | Generating candidate migration operations from schema differences. | Covered in module |
| Migration Environment | env.py configures connections, metadata and migration execution. | Scaffold |
| Migration Context | Alembic configuration controlling migration operations, dialect and comparison behaviour. | Configured in lesson |
| Migration Script Template | Mako template used to render new revision files. | Scaffold |
| Revision ID | Unique identifier for a migration script. | Studied |
| Down Revision | Parent revision identifier or identifiers. | Studied |
| Migration Base | Starting point before migrations are applied. | Studied |
| Migration Head | Tip of a migration branch. | Studied |
| Current Revision | Revision or heads currently recorded in the target database. | Studied |
| Directed Acyclic Graph (DAG) | Dependency graph of migration revisions without cycles. | Studied |
| Multiple Heads | Independent migration branch tips, often arising from parallel development. | Studied |
| Merge Revision | Revision joining multiple migration branches. | Studied |
| Upgrade | Applying forward migration operations. | Covered in module |
| Downgrade | Executing explicitly defined reverse migration operations; may lose data. | Covered in module |
| Transaction Rollback | Aborting uncommitted database changes, distinct from downgrading a committed migration. | Studied |
| Migration Version Table | alembic_version records applied revision heads, not a full audit log. | Covered in module |
| Schema Drift | Divergence between expected schema and actual database structure. | Studied |
| Environment-Based Configuration | Loading connection configuration from existing settings and environment variables. | Configured in lesson |
| Secret Management | Keeping database passwords out of committed migration configuration and logs. | Required |
| Migration Lifecycle | Author, review, test, deploy and verify schema changes. | Studied |
| Backward-Compatible Migrations | Changes compatible with application versions during deployment. | Further study / production practice |
| Expand and Contract Pattern | Add compatible schema, migrate consumers/data, then remove obsolete schema. | Further study / production practice |
| Data Backfilling | Populating existing records with values required by a new schema. | Further study / production practice |
| Zero-Downtime Migrations | Coordinating compatible changes and minimizing blocking during live deployment. | Further study / production practice |
| Transactional DDL | Executing supported schema changes within a transaction. PostgreSQL supports much, but not all, DDL in transaction blocks. | Further study / production practice |
| Migration Locking | Coordinating migration runners and understanding database locks acquired by DDL. | Further study / production practice |
| Database Seeding | Inserting required initial records, such as knowledge_base_state ID 1. | Covered in module |
| Offline Migration Mode | Rendering SQL without applying it to a live database. | Further study / production practice |
| Online Migration Mode | Executing migration operations through a database connection. | Configured in lesson |


### Additional concepts from configuration, review, execution and seeding

| Exact concept | Meaning and CyberShield application |
|---|---|
| Declarative Model Registration | Import all seven model modules to populate metadata. |
| Mapper Configuration | Resolve ORM relationships before schema generation. |
| Desired vs Actual State | Model metadata compared to reflected database schema. |
| Declarative vs Imperative Schema | Models describe desired state; revisions specify operations. |
| Topological Sorting | Create referenced tables before dependents; reverse order for drops. |
| Alembic Operations API | op.create_table, create_index, execute and drop_table. |
| Database Dialect Abstraction | PostgreSQL-specific types and insert conflict handling. |
| Literal Bind Parameters | Render values into offline SQL; do not use for untrusted runtime SQL. |
| Column Type Comparison | Detect supported differences in types such as VARCHAR lengths. |
| Server Default Comparison | Compare database defaults, distinct from Python defaults. |
| NullPool vs QueuePool | Short-lived migration connections vs reusable runtime pool. |
| Connection Lifecycle | Acquire, use, close and dispose resources. |
| Context Managers | Scope connections and transactions with with blocks. |
| Exception Propagation | Allow failures to reach caller and trigger rollback. |
| Resource Cleanup | Dispose migration engine in finally. |
| Transaction Boundaries | Group schema and bootstrap operations into a transaction. |
| ACID Atomicity | All changes commit together or rollback. |
| Migration Self-Containment | Avoid importing evolving application models in historical revisions. |
| Dependency Management | Explicit Vector import; no missing type references. |
| Type Mapping | AutoString to VARCHAR-compatible sa.String. |
| Deterministic Migrations | Freeze embedding dimension in revision. |
| Migration Reproducibility | Same revision creates intended schema in fresh environments. |
| Migration Immutability | New revisions for changes after sharing/application. |
| Temporal Coupling | Avoid old migrations relying on future settings. |
| Schema vs Data Migration | DDL creates tables; DML initializes singleton. |
| Business Invariants | Database checks enforce valid states. |
| Referential Integrity | FKs enforce parent existence and delete rules. |
| Partial Unique Index | At most one current document version. |
| Generated Stored Column | PostgreSQL computes TSVECTOR on writes. |
| GIN Index | Inverted index for lexical matching. |
| Dense Vector Storage | pgvector stores 768-dimensional embeddings. |
| Exact Vector Search vs ANN | Exact baseline first; HNSW later. |
| JSONB | Flexible metadata with database-native JSON operations. |
| System Catalogs | pg_class, pg_attribute, pg_constraint, pg_index, pg_namespace, pg_type, pg_extension. |
| Information Schema | Standardized metadata views. |
| Object Identifier (OID) | Internal PostgreSQL object identifier. |
| Type Casting and regclass | Convert relation OID to readable relation name. |
| Schema-Level Privileges | USAGE and CREATE on public. |
| Implicit vs Explicit Indexes | PK/unique backing indexes versus five manually defined indexes. |
| Database Seeding and Bootstrap Data | Initialize singleton and taxonomy. |
| Reference Data Management | Maintain stable category slugs and hierarchy. |
| Hierarchical Taxonomy | Four parent categories, 17 child categories. |
| Adjacency List Model | Self-referencing parent_id. |
| Idempotency | Repeated seed produces same intended final state. |
| Insert-or-Ignore | ON CONFLICT DO NOTHING preserves existing records. |
| UPSERT | Related insert-or-update pattern; not used to overwrite categories. |
| Conflict Resolution | Unique slug handles concurrent duplicate insertion. |
| Race Condition Prevention | Database uniqueness rather than check-then-insert alone. |
| SQL RETURNING | Return newly inserted UUID or updated revision. |
| Keyword-Only Arguments | Require explicit name, slug and parent_id. |
| Tuple Unpacking | Receive category ID and created flag. |
| Separation of Concerns | Taxonomy data separate from persistence logic. |
| Data-Driven Programming | Iterate configuration instead of hardcoded insert statements. |
| Change Detection | Increment revision only when records inserted. |
| Atomic Counter | SQL revision=revision+1 avoids lost update. |
| Version-Based Cache Invalidation | Future cache keys include KB revision; no Redis implementation here. |
| Transactional Consistency | Category inserts and revision update commit together. |
| Conditional Aggregation | COUNT FILTER for parent/child counts. |
| Self-Join and Table Aliasing | Join category table to itself to resolve parent names. |
| Parameterized Logging | Use logger.info format arguments; JSON structured logging deferred. |
| Hierarchical Text Classification | Planned categorization by parent and child. |
| Multi-Label Classification | Planned assignment of multiple categories to chunks. |
| Metadata-Aware Retrieval | Planned category-based filtering or boosting. |
| Hybrid Search | Planned lexical plus dense retrieval. |
| Retrieval Boosting | Planned soft preference for matching categories. |
| Environment Isolation | Separate development and test configurations; deferred. |
| Database Isolation | Separate database prevents accidental test data overlap, not full server isolation. |
| Disposable Database | Safe-to-recreate test target; deferred. |
| Test Fixtures | Controlled test resources and data. |
| Destructive Testing | Intentional schema removal in disposable environment only. |
| Configuration Precedence | Process environment overrides .env. |
| Externalized Configuration | Twelve-factor configuration outside source code. |
| Database Extension Scope | pgvector must exist per database. |
| Programmatic API and Test Orchestration | Alembic command functions automate migration tests. |
| Defensive Programming and Guard Clauses | Reject unsafe targets before destructive operations. |
| Fail-Fast and Precondition Validation | Stop when target or initial state is unexpected. |
| Database Reflection and Inspector API | Inspect actual tables, columns and constraints. |
| Set Difference and Set Equality | Exclude alembic_version and compare expected tables. |
| Assertion-Based Testing | Assert expected state; explicit exceptions for safety guards. |
| Schema vs Data Reversibility | Recreated schema does not recover deleted rows. |
| Revision-Aware Execution | Repeated upgrade skips applied revisions. |
| Migration Round-Trip Testing | Upgrade, downgrade and re-upgrade; deferred. |
| Regression Testing | Recheck previous behavior after changes; deferred. |
| Backup and Recovery | Restore data independently of downgrade; deferred. |
| CI/CD Schema Consistency Checks | Automate migration validation later. |
| Database Authentication | Server verifies role credentials. |
| Connection String Parsing and URL Encoding | Correctly represent password and database name. |
| OperationalError and Exception Chaining | SQLAlchemy wraps psycopg connectivity errors. |
| Root Cause Analysis | Identify underlying authentication error rather than reset infrastructure. |

## 9. Production checklist and next module

- Review autogenerated operations; detect renames manually and avoid accidental drops.
- Separate runtime and migration roles in production; coordinate a single migration runner.
- Use expand/contract and backfills for backward-compatible deployments; assess DDL locks and table size.
- Pin dependencies and vector dimension; never silently alter historical revisions.
- Protect secrets; avoid logging database URLs. Back up before destructive changes and test recovery.
- Validate actual schema and singleton state before ingestion; defer destructive testing until isolated infrastructure is ready.
- Preserve cache revision semantics; restoring a database may reuse revision numbers, requiring cache namespace rotation or purge.

Next: document ingestion pipeline — trusted source registry, PDF parsing, SHA-256 hashing, deduplication, storage keys, version lifecycle, page provenance, then chunking and embedding. No new authentication or test infrastructure required to start.

## 10. Official learning references

Reference links are provided for independent study; they were not live-checked during document creation.

- Alembic tutorial: https://alembic.sqlalchemy.org/en/latest/tutorial.html
- Autogenerate: https://alembic.sqlalchemy.org/en/latest/autogenerate.html
- Offline mode: https://alembic.sqlalchemy.org/en/latest/offline.html
- Runtime API: https://alembic.sqlalchemy.org/en/latest/api/runtime.html
- SQLAlchemy reflection: https://docs.sqlalchemy.org/en/20/core/reflection.html
- Connection pooling: https://docs.sqlalchemy.org/en/20/core/pooling.html
- PostgreSQL constraints: https://www.postgresql.org/docs/current/ddl-constraints.html
- PostgreSQL INSERT: https://www.postgresql.org/docs/current/sql-insert.html
- PostgreSQL catalogs: https://www.postgresql.org/docs/current/catalogs.html
- PostgreSQL text search: https://www.postgresql.org/docs/current/textsearch.html
- PostgreSQL transactions: https://www.postgresql.org/docs/current/tutorial-transactions.html
- pgvector: https://github.com/pgvector/pgvector
- Pydantic Settings: https://docs.pydantic.dev/latest/concepts/pydantic_settings/
- Twelve-factor configuration: https://12factor.net/config
