import json
import re

from uuid import UUID

from sqlalchemy import text, bindparam
from sqlmodel import Session

from app.services.embeddings.gemini_embedder import (
    MODEL,
    DIMENSION,
    FORMAT_VERSION,
    validate_vector,
)

from app.services.retrieval.rank_fusion import (
    reciprocal_rank_fusion,
)


STOP_WORDS = {
    "a", "an", "the", "is", "are",
    "was", "were", "be", "been",
    "of", "to", "for", "and", "or",
    "in", "on", "at", "with", "by",
    "what", "why", "how", "when",
    "which", "who", "can", "could",
    "should", "would", "do", "does",
    "did", "i", "me", "my", "you",
    "your", "it", "this", "that",
}


COMMON_COLUMNS = """
    dc.id AS chunk_id,
    dc.chunk_index,
    dc.content,
    dc.section_title,
    dc.page_start,
    dc.page_end,
    dc.metadata AS chunk_metadata,
    d.title AS document_title,
    dv.source_url,
    dv.content_hash AS source_sha256
"""


COMMON_FROM = """
    FROM document_chunks dc
    JOIN document_versions dv
        ON dc.version_id = dv.id
    JOIN documents d
        ON dv.document_id = d.id
    JOIN knowledge_sources ks
        ON d.source_id = ks.id
"""


COMMON_FILTER = """
    dv.id IN :version_ids
    AND d.is_active = true
    AND ks.is_active = true
    AND dc.embedding IS NOT NULL
    AND dc.embedding_model = :model
    AND dc.metadata #>> '{embedding,input_format}'
        = :input_format
"""


PUBLISHED_FILTER = """
    AND dv.status = 'published'
    AND dv.is_current = true
"""


SNAPSHOT_FILTER = """
    AND dv.status IN ('ready', 'published')
"""


def lexical_query(query: str) -> str:

    tokens = re.findall(
        r"[a-z0-9]+",
        query.casefold(),
    )

    keywords = list(dict.fromkeys(
        token for token in tokens
        if token not in STOP_WORDS
    ))

    return " | ".join(keywords[:20])


class Retriever:

    def __init__(
        self,
        session: Session,
        version_ids: list[UUID],
        *,
        published_only: bool = False,
    ):

        if not version_ids:
            raise ValueError(
                "At least one document version is required"
            )

        self.session = session
        self.version_ids = version_ids

        self.version_filter = (
            PUBLISHED_FILTER
            if published_only
            else SNAPSHOT_FILTER
        )

    def _execute(
        self,
        sql: str,
        **params,
    ) -> list[dict]:

        statement = text(sql).bindparams(
            bindparam(
                "version_ids",
                expanding=True,
            )
        )

        result = self.session.execute(
            statement,
            {
                "version_ids": self.version_ids,
                "model": MODEL,
                "input_format": FORMAT_VERSION,
                **params,
            },
        )

        rows = [
            dict(row)
            for row in result.mappings().all()
        ]

        for row in rows:

            row["chunk_id"] = str(
                row["chunk_id"]
            )

        return rows

    def dense_search(
        self,
        query_embedding: list[float],
        top_k: int = 20,
    ) -> list[dict]:

        if not 1 <= top_k <= 100:
            raise ValueError("Invalid top_k")

        vector = validate_vector(
            query_embedding
        )

        sql = f"""
            SELECT
                {COMMON_COLUMNS},
                1 - (
                    dc.embedding <=>
                    CAST(:query_vector AS vector({DIMENSION}))
                ) AS dense_score
            {COMMON_FROM}
            WHERE {COMMON_FILTER}
                  {self.version_filter}
            ORDER BY
                dense_score DESC,
                dc.id
            LIMIT :top_k
        """

        results = self._execute(
            sql,
            query_vector=json.dumps(
                vector,
                allow_nan=False,
            ),
            top_k=top_k,
        )

        for rank, result in enumerate(
            results,
            start=1,
        ):

            result["dense_rank"] = rank

        return results

    def sparse_search(
        self,
        query: str,
        top_k: int = 20,
    ) -> list[dict]:

        if not 1 <= top_k <= 100:
            raise ValueError("Invalid top_k")

        keywords = lexical_query(query)

        if not keywords:
            return []

        sql = f"""
            SELECT
                {COMMON_COLUMNS},
                ts_rank_cd(
                    dc.search_vector,
                    to_tsquery('simple', :keywords)
                ) AS sparse_score
            {COMMON_FROM}
            WHERE {COMMON_FILTER}
                  {self.version_filter}
              AND dc.search_vector @@
                  to_tsquery('simple', :keywords)
            ORDER BY
                sparse_score DESC,
                dc.id
            LIMIT :top_k
        """

        results = self._execute(
            sql,
            keywords=keywords,
            top_k=top_k,
        )

        for rank, result in enumerate(
            results,
            start=1,
        ):

            result["sparse_rank"] = rank

        return results

    def hybrid_search(
        self,
        query: str,
        query_embedding: list[float],
        top_k: int = 5,
        candidate_k: int = 20,
    ) -> list[dict]:

        if not 1 <= top_k <= candidate_k <= 100:

            raise ValueError(
                "Invalid retrieval limits"
            )

        dense_results = self.dense_search(
            query_embedding,
            top_k=candidate_k,
        )

        sparse_results = self.sparse_search(
            query,
            top_k=candidate_k,
        )

        return reciprocal_rank_fusion(
            [dense_results, sparse_results],
            k=60,
            top_k=top_k,
        )