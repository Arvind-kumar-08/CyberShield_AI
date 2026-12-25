"""Bound, read-only queries for the admin catalog. No storage keys, vectors or text."""
from uuid import UUID

ERRORS = {
    "document_not_found": (404, "Document not found."),
    "document_version_not_found": (404, "Version not found for this document."),
    "document_catalog_unavailable": (503, "Document catalog is temporarily unavailable."),
}


class CatalogFailure(Exception):
    def __init__(self, code: str):
        if code not in ERRORS:
            raise ValueError("Unknown catalog error")
        self.code = code
        super().__init__(code)


def _text(sql):
    from sqlalchemy import text
    return text(sql)


def _paging(limit, offset):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Invalid limit")
    if type(offset) is not int or not 0 <= offset <= 100000:
        raise ValueError("Invalid offset")


# The latest version is the highest version_number, not the current publication.
# Version uniqueness and the partial current-version index are already in the schema.
DOCUMENT_FROM = """
    FROM documents d
    JOIN knowledge_sources s ON s.id = d.source_id
    LEFT JOIN LATERAL (
        SELECT id, version_number, status, is_current, page_count,
               file_size_bytes, created_at
        FROM document_versions
        WHERE document_id = d.id
        ORDER BY version_number DESC
        LIMIT 1
    ) v ON true
"""

DOCUMENT_FIELDS = """
    d.id, d.source_id, s.name AS source_name, s.is_active AS source_is_active,
    d.title, d.source_url, d.document_type, d.language, d.jurisdiction,
    d.is_active, d.created_at, d.updated_at,
    (SELECT count(*) FROM document_versions WHERE document_id=d.id) AS version_count,
    (SELECT id FROM document_versions WHERE document_id=d.id AND is_current) AS current_version_id,
    v.id AS latest_id, v.version_number AS latest_version_number,
    v.status AS latest_status, v.is_current AS latest_is_current,
    v.page_count AS latest_page_count, v.file_size_bytes AS latest_file_size_bytes,
    v.created_at AS latest_created_at
"""

# Counts and job lookup happen only for the page's selected latest versions.
DOCUMENT_SELECT = """
    SELECT p.*,
        (SELECT count(*) FROM document_chunks c WHERE c.version_id=p.latest_id) AS latest_chunk_count,
        (SELECT count(*) FROM document_chunks c WHERE c.version_id=p.latest_id AND c.embedding IS NOT NULL) AS latest_embedded_chunk_count,
        j.id AS latest_job_id, j.status AS latest_job_status
    FROM page p
    LEFT JOIN ingestion_jobs j ON j.version_id=p.latest_id
"""

VERSION_FIELDS = """
    v.id, v.document_id, v.version_number, v.status, v.is_current,
    v.content_hash, v.source_url, v.file_size_bytes, v.publication_date,
    v.fetched_at, v.verified_at, v.page_count, v.created_at,
    (SELECT count(*) FROM document_chunks c WHERE c.version_id=v.id) AS chunk_count,
    (SELECT count(*) FROM document_chunks c WHERE c.version_id=v.id AND c.embedding IS NOT NULL) AS embedded_chunk_count,
    j.id AS job_id, j.status AS job_status
"""
VERSION_FROM = """
    FROM document_versions v
    LEFT JOIN ingestion_jobs j ON j.version_id=v.id
"""


def _document(row):
    row = dict(row)
    latest = {k[7:]: row.pop(k) for k in list(row) if k.startswith("latest_")}
    row["latest_version"] = latest if latest["id"] is not None else None
    return row


def list_documents(conn, *, search=None, source_id=None, is_active=None,
                   status=None, limit=50, offset=0):
    _paging(limit, offset)
    clauses = []
    params = {"limit": limit, "offset": offset}
    if search:
        clauses.append("strpos(lower(d.title), lower(:search)) > 0")
        params["search"] = search
    if source_id is not None:
        clauses.append("d.source_id = :source_id")
        params["source_id"] = source_id
    if is_active is not None:
        clauses.append("d.is_active = :is_active")
        params["is_active"] = is_active
    if status is not None:
        clauses.append("v.status = :status")
        params["status"] = status
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    total = conn.execute(_text("SELECT count(*) " + DOCUMENT_FROM + where), params).scalar_one()
    sql = ("WITH page AS (SELECT " + DOCUMENT_FIELDS + DOCUMENT_FROM + where
           + " ORDER BY d.created_at DESC, d.id DESC LIMIT :limit OFFSET :offset) "
           + DOCUMENT_SELECT + " ORDER BY p.created_at DESC, p.id DESC")
    rows = conn.execute(_text(sql), params).mappings().all()
    return {"items": [_document(r) for r in rows], "total": total,
            "limit": limit, "offset": offset}


def get_document(conn, document_id: UUID):
    sql = ("WITH page AS (SELECT " + DOCUMENT_FIELDS + DOCUMENT_FROM
           + " WHERE d.id = :document_id) " + DOCUMENT_SELECT)
    row = conn.execute(_text(sql), {"document_id": document_id}).mappings().one_or_none()
    if row is None:
        raise CatalogFailure("document_not_found")
    return _document(row)


def _require_document(conn, document_id):
    row = conn.execute(_text("SELECT id FROM documents WHERE id=:document_id"),
                       {"document_id": document_id}).scalar_one_or_none()
    if row is None:
        raise CatalogFailure("document_not_found")


def list_versions(conn, document_id: UUID, *, limit=50, offset=0):
    _paging(limit, offset)
    _require_document(conn, document_id)
    params = {"document_id": document_id, "limit": limit, "offset": offset}
    total = conn.execute(_text("SELECT count(*) FROM document_versions WHERE document_id=:document_id"),
                         params).scalar_one()
    rows = conn.execute(_text("SELECT " + VERSION_FIELDS + VERSION_FROM
                             + " WHERE v.document_id=:document_id"
                             + " ORDER BY v.version_number DESC LIMIT :limit OFFSET :offset"),
                        params).mappings().all()
    return {"document_id": document_id, "items": [dict(r) for r in rows],
            "total": total, "limit": limit, "offset": offset}


def get_version(conn, document_id: UUID, version_id: UUID):
    _require_document(conn, document_id)
    row = conn.execute(_text("SELECT " + VERSION_FIELDS + VERSION_FROM
                            + " WHERE v.document_id=:document_id AND v.id=:version_id"),
                       {"document_id": document_id, "version_id": version_id}).mappings().one_or_none()
    if row is None:
        raise CatalogFailure("document_version_not_found")
    return dict(row)
