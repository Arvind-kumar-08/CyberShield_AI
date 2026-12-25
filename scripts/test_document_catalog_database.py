"""Read-only checks against the installed local PostgreSQL schema."""
from pathlib import Path
from uuid import uuid4

from app.schemas.admin_document_catalog import DocumentPage, DocumentSummary, VersionPage, VersionDetail
from app.services.knowledge_base import document_catalog_repository as repo


def check(condition, label):
    if not condition:
        raise RuntimeError(label)
    print("[PASS]", label)


def main():
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)
    from app.db.database import engine
    from sqlalchemy import text

    try:
        with engine.begin() as conn:
            conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            conn.execute(text("SET LOCAL statement_timeout = '10000ms'"))
            total = conn.execute(text("SELECT count(*) FROM documents")).scalar_one()
            page = DocumentPage.model_validate(repo.list_documents(conn, limit=10))
            check(page.total == total and len(page.items) == min(total, 10), "Catalog total and page size")
            if total > 1:
                second = DocumentPage.model_validate(repo.list_documents(conn, limit=1, offset=1))
                check(second.items[0].id == page.items[1].id, "Deterministic pagination")
            else:
                print("[SKIP] Not enough documents for pagination comparison")

            for doc in page.items:
                detail = DocumentSummary.model_validate(repo.get_document(conn, doc.id))
                check(detail == doc, f"Consistent document detail: {doc.id}")
                versions = VersionPage.model_validate(repo.list_versions(conn, doc.id, limit=5))
                check(versions.total == doc.version_count, "Version count")
                if not versions.items:
                    check(doc.latest_version is None, "Versionless document")
                    continue
                latest = versions.items[0]
                check(doc.latest_version.id == latest.id, "Latest version matches history")
                current = conn.execute(text("SELECT id FROM document_versions WHERE document_id=:id AND is_current"),
                                       {"id": doc.id}).scalar_one_or_none()
                check(doc.current_version_id == current, "Current publication tracked separately")
                full = VersionDetail.model_validate(repo.get_version(conn, doc.id, latest.id))
                check(full == latest, "Version detail matches history")
                counts = conn.execute(text("""
                    SELECT count(*) AS chunks, count(*) FILTER (WHERE embedding IS NOT NULL) AS embedded
                    FROM document_chunks WHERE version_id=:id
                """), {"id": latest.id}).mappings().one()
                check(full.chunk_count == counts["chunks"] and full.embedded_chunk_count == counts["embedded"],
                      "Chunk and embedding counts match database")
                job = conn.execute(text("SELECT id,status FROM ingestion_jobs WHERE version_id=:id"),
                                   {"id": latest.id}).mappings().one_or_none()
                check((full.job_id, full.job_status) == ((job["id"],job["status"]) if job else (None,None)),
                      "Job summary matches database (including legacy documents)")
                filtered = DocumentPage.model_validate(repo.list_documents(conn, source_id=doc.source_id,
                                                       is_active=doc.is_active, status=latest.status,
                                                       search=doc.title, limit=100))
                check(any(item.id == doc.id for item in filtered.items) or filtered.total > 100,
                      "Source, title, status and active filters")

            try:
                repo.get_document(conn, uuid4())
            except repo.CatalogFailure as exc:
                check(exc.code == "document_not_found", "Missing document returns stable error")
            else:
                raise RuntimeError("Unknown document returned")
            if page.items:
                try:
                    repo.get_version(conn, page.items[0].id, uuid4())
                except repo.CatalogFailure as exc:
                    check(exc.code == "document_version_not_found", "Unknown version returns stable error")
                else:
                    raise RuntimeError("Unknown version returned")
            else:
                print("[SKIP] No existing documents; document-specific checks not exercised.")
        print("DOCUMENT CATALOG DB CHECK PASSED — no writes.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
