from sqlalchemy import text
from sqlmodel import Session

from app.services.embeddings.gemini_embedder import (
    MODEL,
    DIMENSION,
    FORMAT_VERSION,
)

from app.services.knowledge_base.publication_schemas import (
    PublicationRequest,
    PublicationResult,
    PublicationItem,
    PublicationTarget,
)


class PublicationError(RuntimeError):
    pass


class RevisionConflictError(PublicationError):
    pass


class PublicationService:

    def __init__(self, session: Session):

        self.session = session

    def _lock_knowledge_base(self) -> int:

        revision = self.session.execute(
            text("""
                SELECT revision
                FROM knowledge_base_state
                WHERE id = 1
                FOR UPDATE
            """)
        ).scalar_one_or_none()

        if revision is None:

            raise PublicationError(
                "Knowledge base state does not exist"
            )

        return int(revision)

    def _load_target(
        self,
        target: PublicationTarget,
    ) -> dict:

        row = self.session.execute(
            text("""
                SELECT
                    dv.id AS version_id,
                    dv.document_id,
                    dv.version_number,
                    dv.content_hash,
                    dv.status,
                    dv.is_current,
                    d.title,
                    d.is_active AS document_active,
                    ks.is_active AS source_active
                FROM document_versions dv
                JOIN documents d
                    ON d.id = dv.document_id
                JOIN knowledge_sources ks
                    ON ks.id = d.source_id
                WHERE dv.id = :version_id
                FOR UPDATE OF dv, d, ks
            """),
            {
                "version_id": target.version_id,
            },
        ).mappings().one_or_none()

        if row is None:

            raise PublicationError(
                f"Version not found: {target.version_id}"
            )

        return dict(row)

    def _validate_target(
        self,
        target: PublicationTarget,
        version: dict,
    ) -> None:

        if not version["document_active"]:

            raise PublicationError(
                "Document is inactive"
            )

        if not version["source_active"]:

            raise PublicationError(
                "Knowledge source is inactive"
            )

        if (
            version["content_hash"]
            != target.expected_content_hash
        ):

            raise PublicationError(
                "Document content hash mismatch"
            )

        already_current = (
            version["status"] == "published"
            and version["is_current"]
        )

        if (
            version["status"] != "ready"
            and not already_current
        ):

            raise PublicationError(
                f"Version cannot be published from "
                f"status: {version['status']}"
            )

    def _validate_chunks(
        self,
        target: PublicationTarget,
    ) -> int:

        row = self.session.execute(
            text("""
                SELECT
                    COUNT(*) AS total_chunks,
                    COUNT(*) FILTER (
                        WHERE embedding IS NOT NULL
                          AND embedding_model = :model
                          AND vector_dims(embedding) = :dimension
                          AND metadata #>>
                              '{embedding,input_format}'
                              = :input_format
                    ) AS compatible_chunks
                FROM document_chunks
                WHERE version_id = :version_id
            """),
            {
                "version_id": target.version_id,
                "model": MODEL,
                "dimension": DIMENSION,
                "input_format": FORMAT_VERSION,
            },
        ).mappings().one()

        total_chunks = row["total_chunks"]

        compatible_chunks = row[
            "compatible_chunks"
        ]

        if total_chunks == 0:

            raise PublicationError(
                "Document version contains no chunks"
            )

        if (
            total_chunks
            != target.expected_chunk_count
        ):

            raise PublicationError(
                f"Unexpected chunk count: "
                f"{total_chunks}"
            )

        if compatible_chunks != total_chunks:

            raise PublicationError(
                "Some chunks have missing or "
                "incompatible embeddings"
            )

        return total_chunks

    def _get_current_version(
        self,
        document_id,
    ):

        return self.session.execute(
            text("""
                SELECT id
                FROM document_versions
                WHERE document_id = :document_id
                  AND is_current = true
                FOR UPDATE
            """),
            {
                "document_id": document_id,
            },
        ).scalar_one_or_none()

    def _activate_version(
        self,
        item: PublicationItem,
    ) -> None:

        # Deactivate the previous version first.
        # The partial unique index prevents two
        # current versions of the same document.

        self.session.execute(
            text("""
                UPDATE document_versions
                SET is_current = false
                WHERE document_id = :document_id
                  AND is_current = true
                  AND id <> :version_id
            """),
            {
                "document_id": item.document_id,
                "version_id": item.version_id,
            },
        )

        result = self.session.execute(
            text("""
                UPDATE document_versions
                SET
                    status = 'published',
                    is_current = true
                WHERE id = :version_id
                  AND status = 'ready'
            """),
            {
                "version_id": item.version_id,
            },
        )

        if result.rowcount != 1:

            raise PublicationError(
                "Document version activation failed"
            )

    def _increment_revision(self) -> int:

        revision = self.session.execute(
            text("""
                UPDATE knowledge_base_state
                SET
                    revision = revision + 1,
                    updated_at = now()
                WHERE id = 1
                RETURNING revision
            """)
        ).scalar_one()

        return int(revision)

    def publish(
        self,
        request: PublicationRequest,
    ) -> PublicationResult:

        items = []

        document_ids = set()

        # This service owns the transaction.
        # Pass a fresh session without an active
        # transaction.

        with self.session.begin():

            self.session.execute(
                text(
                    "SET LOCAL lock_timeout = '5s'"
                )
            )

            self.session.execute(
                text(
                    "SET LOCAL statement_timeout = '15s'"
                )
            )

            current_revision = (
                self._lock_knowledge_base()
            )

            if (
                current_revision
                != request.expected_revision
            ):

                raise RevisionConflictError(
                    f"Expected revision "
                    f"{request.expected_revision}, "
                    f"found {current_revision}"
                )

            # Validate all requested documents
            # before performing any updates.

            ordered_targets = sorted(
                request.targets,
                key=lambda item: str(item.version_id),
            )

            for target in ordered_targets:

                version = self._load_target(
                    target
                )

                self._validate_target(
                    target,
                    version,
                )

                document_id = version[
                    "document_id"
                ]

                if document_id in document_ids:

                    raise PublicationError(
                        "Multiple versions of the same "
                        "document were requested"
                    )

                document_ids.add(document_id)

                chunk_count = self._validate_chunks(
                    target
                )

                previous_version_id = (
                    self._get_current_version(
                        document_id
                    )
                )

                action = (
                    "already_current"
                    if version["is_current"]
                    else "activate"
                )

                items.append(
                    PublicationItem(
                        document_id=document_id,
                        document_title=version["title"],
                        version_id=target.version_id,
                        previous_version_id=(
                            previous_version_id
                        ),
                        version_number=version[
                            "version_number"
                        ],
                        chunk_count=chunk_count,
                        action=action,
                    )
                )

            changes = [
                item
                for item in items
                if item.action == "activate"
            ]

            proposed_revision = (
                current_revision + 1
                if changes
                else current_revision
            )

            new_revision = current_revision

            # No writes during dry-run execution.

            if not request.dry_run and changes:

                for item in changes:

                    self._activate_version(item)

                new_revision = (
                    self._increment_revision()
                )

            result = PublicationResult(
                previous_revision=current_revision,
                current_revision=new_revision,
                proposed_revision=proposed_revision,
                dry_run=request.dry_run,
                changed=(
                    not request.dry_run
                    and bool(changes)
                ),
                total_chunks=sum(
                    item.chunk_count
                    for item in items
                ),
                items=items,
            )

        # The transaction has committed successfully
        # before returning the result.

        return result