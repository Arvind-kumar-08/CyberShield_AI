"""Load and verify the fixed, staged evaluation corpus."""
import json
from pathlib import Path
from uuid import UUID

from sqlalchemy import text, bindparam
from sqlmodel import Session

from app.services.embeddings.gemini_embedder import MODEL, FORMAT_VERSION

REPORT_PATH = Path(
    "data/evaluation/ingestion/ingestion_report.json"
)


def load_scope() -> dict[UUID, tuple[str, int]]:

    report = json.loads(
        REPORT_PATH.read_text(encoding="utf-8")
    )

    if report["status"] != "complete":
        raise RuntimeError("Ingestion is incomplete")

    documents = report["documents"]

    if not documents:
        raise RuntimeError("Empty ingestion report")

    versions = {}

    for document in documents:
        version_id = UUID(document["version_id"])

        if version_id in versions:
            raise RuntimeError("Duplicate version ID")

        versions[version_id] = (
            document["source_sha256"],
            document["verified_chunks"],
        )

    total = sum(
        count for _, count in versions.values()
    )

    if total != report["total_verified_chunks"]:
        raise RuntimeError(
            "Ingestion report count mismatch"
        )

    return versions


def verify_scope(session: Session, expected: dict[UUID, tuple[str, int]]) -> None:

    if not expected:
        raise RuntimeError("Empty corpus scope")

    statement = text("""
        SELECT
            dv.id AS version_id,
            dv.content_hash,
            COUNT(dc.id) AS total_chunks,
            COUNT(dc.id) FILTER (
                WHERE dc.embedding IS NOT NULL
                  AND dc.embedding_model = :model
                  AND dc.metadata #>>
                      '{embedding,input_format}'
                      = :input_format
            ) AS compatible_chunks
        FROM document_versions dv
        JOIN documents d
            ON dv.document_id = d.id
        JOIN knowledge_sources ks
            ON d.source_id = ks.id
        LEFT JOIN document_chunks dc
            ON dc.version_id = dv.id
        WHERE dv.id IN :version_ids
          AND dv.status = 'ready'
          AND dv.is_current = false
          AND d.is_active = true
          AND ks.is_active = true
        GROUP BY dv.id, dv.content_hash
    """).bindparams(
        bindparam("version_ids", expanding=True)
    )

    rows = session.execute(
        statement,
        {
            "version_ids": list(expected),
            "model": MODEL,
            "input_format": FORMAT_VERSION,
        },
    ).mappings().all()

    if len(rows) != len(expected):
        raise RuntimeError(
            "Some staged versions are unavailable"
        )

    for row in rows:

        expected_hash, expected_count = expected[
            UUID(str(row["version_id"]))
        ]

        if (
            row["content_hash"] != expected_hash
            or row["total_chunks"] != expected_count
            or row["compatible_chunks"] != expected_count
        ):
            raise RuntimeError(
                "Staged corpus does not match "
                "the ingestion report"
            )


def verify_snapshot(engine, scope: dict[UUID, tuple[str, int]]) -> None:
    """Use a short, read-only transaction for startup validation."""
    with Session(engine) as session:
        with session.begin():
            session.execute(text("""
                SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY
            """))
            session.execute(text(
                "SELECT set_config('statement_timeout', :timeout, true)"
            ), {"timeout": "4000ms"})
            verify_scope(session, scope)
