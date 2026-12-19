"""Persist validated chunks using the existing CyberShield SQLModel schema."""

import struct
from datetime import date, datetime, timezone

from sqlalchemy import func, or_, text
from sqlmodel import Session, select

from app.models import (
    Document, DocumentChunk, DocumentVersion, KnowledgeBaseState, KnowledgeSource,
)
from app.services.embeddings.gemini_embedder import DIMENSION, MODEL

# All callers using this importer serialize on the same transaction-scoped lock.
INGESTION_LOCK = 72415876319001


def float32_vector(values):
    """pgvector's vector stores IEEE-754 single-precision values."""
    if values is None or len(values) != DIMENSION:
        raise ValueError("Missing vector or incorrect stored dimension")
    return struct.pack(f"!{DIMENSION}f", *values)


def find_source(session: Session, source: dict, apply: bool):
    row = session.exec(
        select(KnowledgeSource).where(KnowledgeSource.name == source["source_name"])
        .with_for_update()
    ).one_or_none()
    if row is None:
        if not apply:
            raise ValueError(f"Source not in database: {source['source_name']}")
        row = KnowledgeSource(
            name=source["source_name"],
            website_url=source["source_website_url"],
        )
        session.add(row)
        session.flush()
    elif row.website_url != source["source_website_url"] or not row.is_active:
        raise ValueError(f"Conflicting or inactive source: {source['source_name']}")
    return row


def find_document(session: Session, source_id, source: dict, apply: bool):
    # The current schema has no unique (source_id, source_url) constraint.
    # The advisory lock serializes this importer; refuse ambiguous existing data.
    row = session.exec(
        select(Document).where(
            Document.source_id == source_id,
            or_(Document.source_url == source["source_url"],
                Document.title == source["title"]),
        ).with_for_update()
    ).one_or_none()
    values = {
        "title": source["title"],
        "source_url": source["source_url"],
        "document_type": "pdf",
        "language": source["language"],
        "jurisdiction": source["jurisdiction"],
    }
    if row is None:
        if not apply:
            raise ValueError(f"Document not in database: {source['title']}")
        row = Document(source_id=source_id, **values)
        session.add(row)
        session.flush()
    elif not row.is_active or any(getattr(row, k) != v for k, v in values.items()):
        raise ValueError(f"Conflicting or inactive document: {source['title']}")
    return row


def chunk_values(row: dict) -> dict:
    # SQLModel attribute is chunk_metadata; PostgreSQL column is metadata.
    return {
        "chunk_index": row["chunk_index"],
        "content": row["content"],
        "section_title": row["section_title"],
        "page_start": row["page_start"],
        "page_end": row["page_end"],
        "token_count": row["token_count"],
        "embedding_model": row["embedding_model"],
        "pipeline_version": row["pipeline_version"],
        "chunk_metadata": row["metadata"],
    }


def verify_chunks(session: Session, version_id, rows: list[dict]) -> int:
    stored = session.exec(
        select(DocumentChunk).where(DocumentChunk.version_id == version_id)
        .order_by(DocumentChunk.chunk_index)
    ).all()
    expected = {row["chunk_index"]: row for row in rows}
    if len(stored) != len(expected):
        raise ValueError(f"Stored chunk count mismatch for {version_id}")

    for chunk in stored:
        row = expected.pop(chunk.chunk_index, None)
        if row is None or any(getattr(chunk, key) != value
                              for key, value in chunk_values(row).items()):
            raise ValueError(f"Stored content or metadata mismatch: {chunk.chunk_index}")
        if float32_vector(chunk.embedding) != float32_vector(row["embedding"]):
            raise ValueError(f"Stored vector mismatch: {chunk.chunk_index}")
        if chunk.search_vector is None:
            raise ValueError(f"Generated lexical vector missing: {chunk.chunk_index}")
    if expected:
        raise ValueError("Some expected chunk indices are absent")
    return len(stored)


def stage_document(session: Session, item: dict, apply: bool) -> dict:
    source = item["source"]
    rows = item["rows"]
    source_row = find_source(session, source, apply)
    document = find_document(session, source_row.id, source, apply)
    doc_id = document.id
    version = session.exec(
        select(DocumentVersion).where(
            DocumentVersion.document_id == doc_id,
            DocumentVersion.content_hash == source["source_sha256"],
        ).with_for_update()
    ).one_or_none()
    values = {
        "storage_key": source["storage_key"],
        "source_url": source["source_url"],
        "file_size_bytes": item["file_size_bytes"],
        "page_count": source["page_count"],
        "publication_date": date.fromisoformat(source["publication_date"])
                            if source.get("publication_date") else None,
    }

    if version is None:
        if not apply:
            raise ValueError(f"Version not staged: {source['source_file']}")
        newest = session.exec(
            select(func.max(DocumentVersion.version_number))
            .where(DocumentVersion.document_id == doc_id)
        ).one()
        version = DocumentVersion(
            document_id=doc_id,
            version_number=(newest or 0) + 1,
            content_hash=source["source_sha256"],
            fetched_at=datetime.now(timezone.utc),  # local ingestion/acquisition time
            verified_at=None,  # exact remote-file identity not established
            status="ready",
            is_current=False,
            **values,
        )
        session.add(version)
        session.flush()
        version_id = version.id
        session.add_all([
            DocumentChunk(
                version_id=version_id,
                embedding=row["embedding"],
                **chunk_values(row),
            )
            for row in rows
        ])
        session.flush()
        inserted = len(rows)
    else:
        if version.status != "ready" or version.is_current:
            raise ValueError(
                f"Existing version is not an unpublished ready version: {source['source_file']}"
            )
        if any(getattr(version, k) != v for k, v in values.items()):
            raise ValueError(f"Existing version metadata differs: {source['source_file']}")
        version_id = version.id
        inserted = 0

    # Force actual database reads, including pgvector float32 round-trip values
    # and the GENERATED ALWAYS search_vector, rather than identity-map values.
    session.expire_all()
    count = verify_chunks(session, version_id, rows)
    return {
        "source_file": source["source_file"],
        "source_sha256": source["source_sha256"],
        "document_id": str(doc_id),
        "version_id": str(version_id),
        "version_number": version.version_number,
        "status": version.status,
        "is_current": version.is_current,
        "inserted_chunks": inserted,
        "verified_chunks": count,
        "embedding_model": MODEL,
        "embedding_dimension": DIMENSION,
        "embeddings_sha256": item["embedding_report"]["embeddings_sha256"],
    }


def ingest_all(engine, items: list[dict], *, apply: bool = False) -> dict:
    """Stage both documents atomically, or verify existing staged rows only."""
    with Session(engine) as session, session.begin():
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"),
                        {"key": INGESTION_LOCK})
        actual_type = session.execute(text("""
            SELECT format_type(atttypid, atttypmod)
            FROM pg_attribute
            WHERE attrelid = to_regclass('document_chunks')
              AND attname = 'embedding' AND NOT attisdropped
        """)).scalar_one_or_none()
        if actual_type != f"vector({DIMENSION})":
            raise RuntimeError(f"Expected vector({DIMENSION}), found {actual_type!r}")

        state = session.exec(
            select(KnowledgeBaseState).where(KnowledgeBaseState.id == 1)
            .with_for_update()
        ).one()
        revision = state.revision
        results = [stage_document(session, item, apply) for item in items]
        expected = sum(len(item["rows"]) for item in items)
        if sum(r["verified_chunks"] for r in results) != expected:
            raise ValueError("Corpus chunk count mismatch")
        if state.revision != revision:
            raise RuntimeError("Knowledge-base revision unexpectedly changed")
        report = {
            "status": "complete",
            "mode": "apply" if apply else "verify_only",
            "documents": results,
            "total_verified_chunks": expected,
            "total_inserted_chunks": sum(r["inserted_chunks"] for r in results),
            "knowledge_base_revision": revision,
            "publication_status": "not_published",
            "retrieval_quality_status": "not_evaluated",
        }
    # Only return success after context-manager commit completes.
    return report
