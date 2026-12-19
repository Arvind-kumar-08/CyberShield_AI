from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlmodel import Session

from app.services.embeddings.gemini_embedder import (
    MODEL,
    DIMENSION,
    FORMAT_VERSION,
)

from app.services.retrieval.retriever import (
    Retriever,
)


CorpusScope = dict[
    UUID,
    tuple[str, int],
]


class PublishedCorpusError(RuntimeError):

    pass


@dataclass
class PublishedCorpus:

    revision: int

    versions: CorpusScope

    @property
    def total_chunks(self) -> int:

        return sum(
            count
            for _, count in self.versions.values()
        )


@dataclass
class PublishedSearchResult:

    corpus: PublishedCorpus

    chunks: list[dict]


def load_published_corpus(
    session: Session,
) -> PublishedCorpus:

    """
    Load the active published knowledge base.

    Must be called inside the same repeatable-read
    transaction used for subsequent retrieval.
    """

    # -----------------------------------------------------
    # Stage 1: Resolve knowledge base revision
    # -----------------------------------------------------

    revision = session.execute(
        text("""
            SELECT revision
            FROM knowledge_base_state
            WHERE id = 1
        """)
    ).scalar_one_or_none()

    if revision is None:

        raise PublishedCorpusError(
            "Knowledge base state is missing"
        )

    # -----------------------------------------------------
    # Stage 2: Discover published document versions
    # -----------------------------------------------------

    statement = text("""
        SELECT
            dv.id AS version_id,
            dv.content_hash,

            COUNT(dc.id) AS total_chunks,

            COUNT(dc.id) FILTER (
                WHERE dc.embedding IS NOT NULL
                  AND dc.embedding_model = :model
                  AND vector_dims(dc.embedding)
                      = :dimension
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

        WHERE dv.status = 'published'
          AND dv.is_current = true
          AND d.is_active = true
          AND ks.is_active = true

        GROUP BY
            dv.id,
            dv.content_hash

        ORDER BY dv.id
    """)

    rows = session.execute(
        statement,
        {
            "model": MODEL,
            "dimension": DIMENSION,
            "input_format": FORMAT_VERSION,
        },
    ).mappings().all()

    if not rows:

        raise PublishedCorpusError(
            "No active published document versions"
        )

    # -----------------------------------------------------
    # Stage 3: Validate published corpus
    # -----------------------------------------------------

    versions: CorpusScope = {}

    for row in rows:

        version_id = UUID(
            str(row["version_id"])
        )

        total_chunks = int(
            row["total_chunks"]
        )

        compatible_chunks = int(
            row["compatible_chunks"]
        )

        if total_chunks == 0:

            raise PublishedCorpusError(
                f"Published version {version_id} "
                "has no chunks"
            )

        if compatible_chunks != total_chunks:

            raise PublishedCorpusError(
                f"Published version {version_id} "
                "contains incompatible embeddings"
            )

        versions[version_id] = (
            str(row["content_hash"]),
            total_chunks,
        )

    return PublishedCorpus(
        revision=int(revision),
        versions=versions,
    )


def search_published(
    session: Session,
    query_embedding: list[float],
    top_k: int = 10,
) -> PublishedSearchResult:

    # Both corpus discovery and retrieval execute
    # in the same caller-owned database transaction.

    corpus = load_published_corpus(
        session
    )

    retriever = Retriever(
        session=session,
        version_ids=list(corpus.versions),
        published_only=True,
    )

    chunks = retriever.dense_search(
        query_embedding,
        top_k=top_k,
    )

    return PublishedSearchResult(
        corpus=corpus,
        chunks=chunks,
    )