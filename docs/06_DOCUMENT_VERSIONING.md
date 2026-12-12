# CyberShield AI — Document versioning

Status: proposed implementation; local execution not independently verified. This step follows KnowledgeSource and Document. No tables are created until Alembic migrations.

## Design
A logical document has many versions. Keep historical published versions for citations; only the current published version is eligible for retrieval, subject to active document/source filters. New ingestion must not replace working content until validated.

| Field | PostgreSQL type / rule |
|---|---|
| id | UUID primary key, application uuid4 |
| document_id | UUID FK documents.id, ON DELETE RESTRICT |
| version_number | integer, positive |
| content_hash | CHAR(64), lowercase SHA-256 hex |
| storage_key | TEXT, required |
| source_url | TEXT, required, version-specific |
| file_size_bytes | BIGINT, positive |
| publication_date | DATE, nullable |
| fetched_at | TIMESTAMPTZ, required |
| verified_at | TIMESTAMPTZ, nullable |
| page_count | integer, nullable or positive |
| status | VARCHAR(30), pending/processing/ready/published/failed |
| is_current | boolean, default false |
| created_at | TIMESTAMPTZ, server now() |

## Model: app/models/document_version.py

```python
from datetime import date, datetime
from typing import TYPE_CHECKING
from uuid import UUID, uuid4
from sqlalchemy import (BigInteger, CHAR, CheckConstraint, Column, DateTime,
                        Index, Text, UniqueConstraint, false, func, text)
from sqlmodel import Field, Relationship, SQLModel

if TYPE_CHECKING:
    from app.models.document import Document

class DocumentVersion(SQLModel, table=True):
    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "version_number", name="uq_document_version_number"),
        UniqueConstraint("document_id", "content_hash", name="uq_document_content_hash"),
        CheckConstraint("version_number > 0", name="ck_version_number_positive"),
        CheckConstraint("content_hash ~ '^[0-9a-f]{64}$'", name="ck_version_content_hash"),
        CheckConstraint("file_size_bytes > 0", name="ck_version_file_size"),
        CheckConstraint("page_count IS NULL OR page_count > 0", name="ck_version_page_count"),
        CheckConstraint("status IN ('pending', 'processing', 'ready', 'published', 'failed')", name="ck_version_status"),
        CheckConstraint("NOT is_current OR status = 'published'", name="ck_version_current_published"),
        Index("uq_document_current_version", "document_id", unique=True,
              postgresql_where=text("is_current = true")),
    )
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    document_id: UUID = Field(foreign_key="documents.id", nullable=False, ondelete="RESTRICT")
    version_number: int = Field(nullable=False)
    content_hash: str = Field(sa_column=Column(CHAR(64), nullable=False))
    storage_key: str = Field(sa_column=Column(Text, nullable=False))
    source_url: str = Field(sa_column=Column(Text, nullable=False))
    file_size_bytes: int = Field(sa_column=Column(BigInteger, nullable=False))
    publication_date: date | None = Field(default=None)
    fetched_at: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    verified_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    page_count: int | None = Field(default=None)
    status: str = Field(default="pending", max_length=30, nullable=False,
                        sa_column_kwargs={"server_default": "pending"})
    is_current: bool = Field(default=False, nullable=False, sa_column_kwargs={"server_default": false()})
    created_at: datetime | None = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=False, server_default=func.now()))
    document: "Document" = Relationship(back_populates="versions")
```

Add inside the existing TYPE_CHECKING block in document.py: `from app.models.document_version import DocumentVersion`. Add to Document class:

```python
versions: list["DocumentVersion"] = Relationship(back_populates="document", passive_deletes="all")
```

Import DocumentVersion in app/models/__init__.py and append to __all__, preserving previous models.

## Hashing utility: app/utils/hashing.py

```python
import hashlib
from pathlib import Path

def calculate_file_hash(file_path: str | Path) -> str:
    sha256 = hashlib.sha256()
    with open(file_path, "rb") as file:
        while chunk := file.read(1024 * 1024):
            sha256.update(chunk)
    return sha256.hexdigest()
```

SHA-256 produces 256 bits, represented as 64 hex characters. Chunked reading limits memory usage. Identical bytes are deduplicated within a logical document; metadata changes can alter hashes, and hashing does not prove authenticity. Resume failed versions instead of skipping them. A repeated historical file can reuse its existing version; tracking repeated publication events would need a separate design.

## Constraints and indexes
Composite uniqueness permits D1/v1 and D2/v1 but rejects a second D1/v1. The content hash constraint rejects duplicate bytes within one document. Both indexes lead with document_id, so no redundant single-column index initially. The partial unique index enforces at most one current version per document, not exactly one. Check constraints enforce valid states, not state transitions. SQLModel table construction alone is not a substitute for input validation or database enforcement.

## Publication and concurrency (future service)
1. Download and validate source, hash and store file outside long-running DB transactions.
2. Allocate version under parent row lock; handle uniqueness conflicts and retries.
3. Process pending -> processing -> ready, or failed. Keep current version untouched.
4. In a short transaction lock parent, revalidate readiness and active source/document policy, clear previous current flag and flush, publish new version, increment knowledge_base_state revision, commit. Roll back on failure. Historical published versions remain non-current. Do not hold a transaction during embedding API calls.
5. Cache keys include committed KB revision. File/object storage is not part of the DB transaction; reconcile orphan objects and missing files. Use immutable storage keys.

## Verification: scripts/test_document_version_model.py

```python
from datetime import datetime, timezone
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateTable, CreateIndex
from app.models import KnowledgeSource, Document, DocumentVersion
from app.utils.hashing import calculate_file_hash
from tempfile import TemporaryDirectory
from pathlib import Path
import hashlib

def test_model():
    configure_mappers()
    source = KnowledgeSource(name="Example", website_url="https://example.org")
    doc = Document(source_id=source.id, title="Example", source_url="https://example.org/a.pdf")
    payload = b"example"
    version = DocumentVersion(document_id=doc.id, version_number=1,
        content_hash=hashlib.sha256(payload).hexdigest(), storage_key="example/v1.pdf",
        source_url=doc.source_url, file_size_bytes=len(payload), fetched_at=datetime.now(timezone.utc))
    version.document = doc
    assert version in doc.versions
    assert not version.is_current and version.status == "pending"
    with TemporaryDirectory() as directory:
        path = Path(directory) / "sample.bin"
        path.write_bytes(payload)
        assert calculate_file_hash(path) == version.content_hash
    print(CreateTable(DocumentVersion.__table__).compile(dialect=postgresql.dialect()))
    for index in DocumentVersion.__table__.indexes:
        print(CreateIndex(index).compile(dialect=postgresql.dialect()))
    print("Model and hashing checks passed")

if __name__ == "__main__":
    test_model()
```

Run `uv run --no-project python -m scripts.test_document_version_model` from project root. This compiles DDL and checks Python relationships and hashing; it does not execute SQL or verify database constraints. After migrations test duplicate versions, duplicate hashes, invalid states, concurrent publication, rollback and retrieval filtering.

## Next step
DocumentChunk: version FK, chunk order, text, page ranges, token counts, JSONB metadata, VECTOR(768), embedding model identity, PostgreSQL full-text search and later GIN/HNSW indexes. No migrations yet. Authentication remains excluded. Filename numbering follows the existing foundation documents; adjust if your local docs already use 06.
