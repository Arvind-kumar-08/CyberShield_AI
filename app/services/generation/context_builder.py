import json
import hashlib

from urllib.parse import urlsplit

from app.services.retrieval.retrieval_schemas import (
    RetrievalResponse,
    RetrievedChunk,
)

from app.services.generation.context_schemas import (
    ContextConfig,
    CitationSource,
    ContextPassage,
    ContextDiagnostics,
    ContextBundle,
)


class ContextBuilder:

    def __init__(
        self,
        config: ContextConfig | None = None,
    ):

        self.config = config or ContextConfig()

    # ========================================================
    # CONTENT DEDUPLICATION
    # ========================================================

    @staticmethod
    def _content_hash(content: str) -> str:

        normalized = " ".join(
            content.split()
        )

        return hashlib.sha256(
            normalized.encode("utf-8")
        ).hexdigest()

    # ========================================================
    # PAGE METADATA EXTRACTION
    # ========================================================

    @staticmethod
    def _extract_pages(
        chunk: RetrievedChunk,
    ) -> list[int]:

        pages = chunk.metadata.get(
            "page_numbers",
            [],
        )

        if isinstance(pages, list):

            valid_pages = sorted({
                page
                for page in pages
                if type(page) is int
                and page > 0
            })

            if valid_pages:

                return valid_pages

        start = chunk.page_start

        end = chunk.page_end

        if (
            start is not None
            and end is not None
            and start > 0
            and end >= start
        ):

            return list(
                range(start, end + 1)
            )

        if start is not None and start > 0:

            return [start]

        return []

    # ========================================================
    # SOURCE URL VALIDATION
    # ========================================================

    @staticmethod
    def _validate_url(
        source_url: str | None,
    ) -> str | None:

        if not source_url:

            return None

        try:

            parsed = urlsplit(
                source_url
            )

        except ValueError:

            return None

        if parsed.scheme not in (
            "http",
            "https",
        ):

            return None

        if not parsed.hostname:

            return None

        if parsed.username or parsed.password:

            return None

        return source_url

    # ========================================================
    # SERIALIZE CONTEXT
    # ========================================================

    @staticmethod
    def _serialize(
        passages: list[ContextPassage],
    ) -> str:

        return json.dumps(
            [
                passage.model_dump(
                    mode="json"
                )
                for passage in passages
            ],
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        )

    # ========================================================
    # BUILD CONTEXT
    # ========================================================

    def build(
        self,
        retrieval: RetrievalResponse,
    ) -> ContextBundle:

        passages: list[ContextPassage] = []

        sources: dict[
            str,
            CitationSource,
        ] = {}

        seen_keys = set()

        seen_content = set()

        diagnostics = ContextDiagnostics(
            input_chunk_count=len(
                retrieval.chunks
            ),
            character_budget=(
                self.config.max_context_characters
            ),
        )

        for rank, chunk in enumerate(
            retrieval.chunks,
            start=1,
        ):

            # ------------------------------------------------
            # Skip invalid or empty content
            # ------------------------------------------------

            content = chunk.content.strip()

            if not content:

                diagnostics.omitted_chunk_count += 1

                continue

            # ------------------------------------------------
            # Remove exact duplicate evidence
            # ------------------------------------------------

            content_hash = (
                self._content_hash(content)
            )

            if (
                chunk.chunk_key in seen_keys
                or content_hash in seen_content
            ):

                diagnostics.duplicate_chunk_count += 1

                continue

            if len(passages) >= self.config.max_chunks:

                diagnostics.omitted_chunk_count += 1

                continue

            # ------------------------------------------------
            # Assign request-local citation ID
            # ------------------------------------------------

            citation_id = (
                f"S{len(passages) + 1}"
            )

            pages = self._extract_pages(
                chunk
            )

            passage = ContextPassage(
                citation_id=citation_id,
                content=content,
                document_title=chunk.document_title,
                section_title=chunk.section_title,
                page_numbers=pages,
            )

            # ------------------------------------------------
            # Verify the complete serialized context budget
            # ------------------------------------------------

            proposed_passages = [
                *passages,
                passage,
            ]

            proposed_context = (
                self._serialize(
                    proposed_passages
                )
            )

            if len(proposed_context) > (
                self.config.max_context_characters
            ):

                # Preserve complete passages instead of
                # arbitrarily cutting the evidence.

                diagnostics.omitted_chunk_count += 1

                continue

            # ------------------------------------------------
            # Preserve original source information
            # ------------------------------------------------

            source = CitationSource(
                citation_id=citation_id,
                chunk_key=chunk.chunk_key,
                document_title=chunk.document_title,
                section_title=chunk.section_title,
                source_url=self._validate_url(
                    chunk.source_url
                ),
                page_numbers=pages,
                retrieval_rank=(
                    chunk.final_rank or rank
                ),
            )

            passages.append(passage)

            sources[citation_id] = source

            seen_keys.add(
                chunk.chunk_key
            )

            seen_content.add(
                content_hash
            )

        # ----------------------------------------------------
        # Prepare final structured evidence
        # ----------------------------------------------------

        context_json = self._serialize(
            passages
        )

        diagnostics.included_chunk_count = len(
            passages
        )

        diagnostics.context_characters = len(
            context_json
        )

        return ContextBundle(
            request_id=retrieval.request_id,
            query=retrieval.query,
            context_json=context_json,
            passages=passages,
            sources=sources,
            diagnostics=diagnostics,
        )