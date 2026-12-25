"""Direct document deletion, with existing snapshot and ingestion safeguards."""
from uuid import UUID
from app.services.knowledge_base.source_repository import INGESTION_LOCK

ERRORS = {
    "document_not_found": (404, "Document not found."),
    "source_not_found": (404, "Knowledge source not found."),
    "delete_snapshot_protected": (409, "This resource contains a version in the serving evaluation snapshot."),
    "delete_published_protected": (409, "This resource contains a published or current version."),
    "delete_legacy_protected": (409, "This resource contains a legacy version without a managed ingestion job."),
    "delete_ingestion_in_progress": (409, "Finish queued, running or awaiting-review ingestion jobs before deletion."),
    "delete_inconsistent_state": (409, "Document ingestion state is not eligible for deletion."),
    "source_has_documents": (409, "Delete the documents belonging to this source before deleting the source."),
    "delete_dependency_conflict": (409, "Other records still reference this resource."),
    "delete_scope_unavailable": (503, "The serving corpus could not be identified; deletion is disabled."),
    "delete_unavailable": (503, "Knowledge base deletion is temporarily unavailable."),
}

class DeleteFailure(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code

def sql(query):
    from sqlalchemy import text
    return text(query)

def snapshot_ids(scope):
    """Fail closed if startup scope is missing or unusable."""
    if not isinstance(scope, dict) or not scope:
        raise DeleteFailure("delete_scope_unavailable")
    try:
        return frozenset(UUID(str(key)) for key in scope)
    except (TypeError, ValueError, AttributeError):
        raise DeleteFailure("delete_scope_unavailable") from None

def begin_delete(conn):
    conn.execute(sql("SET LOCAL lock_timeout = '5s'"))
    conn.execute(sql("SET LOCAL statement_timeout = '15s'"))
    conn.execute(sql("SELECT pg_advisory_xact_lock(:key)"), {"key": INGESTION_LOCK})

# Static predicates only; no user-controlled SQL identifiers.
TARGETS = {"document": "d.id=:id", "source": "d.source_id=:id"}

def versions_for_target(conn, kind, resource_id):
    where = TARGETS[kind]
    params = {"id":resource_id}
    # Lock all existing target jobs first. Upload and retry/approve are serialized
    # by the advisory lock. Existing workers lock the job before version or parent.
    conn.execute(sql("""
        SELECT j.id FROM ingestion_jobs j
        JOIN document_versions v ON v.id=j.version_id
        JOIN documents d ON d.id=v.document_id
        WHERE """ + where + " ORDER BY j.id FOR UPDATE OF j"), params).all()
    # Read state in a separate statement after waiting for locks.
    return conn.execute(sql("""
        SELECT v.id AS version_id, v.status AS version_status, v.is_current, v.storage_key,
               j.id AS job_id, j.status AS job_status, j.lease_token, j.lease_expires_at
        FROM document_versions v JOIN documents d ON d.id=v.document_id
        LEFT JOIN ingestion_jobs j ON j.version_id=v.id
        WHERE """ + where + " ORDER BY v.id"), params).mappings().all()

def ensure_deletable(rows, protected):
    if any(UUID(str(r["version_id"])) in protected for r in rows):
        raise DeleteFailure("delete_snapshot_protected")
    for r in rows:
        if r["is_current"] or r["version_status"] == "published":
            raise DeleteFailure("delete_published_protected")
        if r["job_id"] is None:
            raise DeleteFailure("delete_legacy_protected")
        if r["job_status"] in ("queued", "running", "awaiting_review") or r["lease_token"] is not None or r["lease_expires_at"] is not None:
            raise DeleteFailure("delete_ingestion_in_progress")
        if (r["job_status"],r["version_status"]) not in (("succeeded","ready"),("failed","failed")):
            raise DeleteFailure("delete_inconsistent_state")

def delete(conn, kind, resource_id, protected):
    if kind not in TARGETS:
        raise ValueError("Invalid resource type")
    if not protected:
        raise DeleteFailure("delete_scope_unavailable")
    begin_delete(conn)
    params={"id":resource_id}
    if kind=="source":
        # A source is a publisher/organization, not a document. Do not implicitly
        # erase every document belonging to it.
        source=conn.execute(sql("SELECT id FROM knowledge_sources WHERE id=:id FOR UPDATE"),params).scalar_one_or_none()
        if source is None:
            raise DeleteFailure("source_not_found")
        if conn.execute(sql("SELECT EXISTS(SELECT 1 FROM documents WHERE source_id=:id)"),params).scalar_one():
            raise DeleteFailure("source_has_documents")
        conn.execute(sql("DELETE FROM knowledge_sources WHERE id=:id"),params)
        return []
    if conn.execute(sql("SELECT id FROM documents WHERE id=:id"),params).scalar_one_or_none() is None:
        raise DeleteFailure("document_not_found")
    rows=versions_for_target(conn,kind,resource_id)
    ensure_deletable(rows,protected)
    conn.execute(sql("SELECT id FROM documents WHERE id=:id FOR UPDATE"),params).scalar_one()
    # Storage keys are generated by the upload service. Reject any shared key
    # from the cleanup list; its file might belong to a different document.
    cleanup=[]
    for r in rows:
        shared=conn.execute(sql("""SELECT EXISTS(SELECT 1 FROM document_versions
            WHERE storage_key=:key AND document_id<>:doc)"""),
            {"key":r["storage_key"],"doc":resource_id}).scalar_one()
        cleanup.append((r["version_id"],None if shared else r["storage_key"]))
    # Delete leaf rows before their FK parents. All changes commit together.
    conn.execute(sql("""DELETE FROM chunk_categories WHERE chunk_id IN (
        SELECT c.id FROM document_chunks c JOIN document_versions v ON v.id=c.version_id
        WHERE v.document_id=:id)"""),params)
    conn.execute(sql("""DELETE FROM document_chunks WHERE version_id IN (
        SELECT id FROM document_versions WHERE document_id=:id)"""),params)
    conn.execute(sql("""DELETE FROM ingestion_jobs WHERE version_id IN (
        SELECT id FROM document_versions WHERE document_id=:id)"""),params)
    conn.execute(sql("DELETE FROM document_versions WHERE document_id=:id"),params)
    conn.execute(sql("DELETE FROM documents WHERE id=:id"),params)
    return cleanup
