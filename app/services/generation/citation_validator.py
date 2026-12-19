import re

from app.services.generation.context_schemas import (
    CitationValidationResult,
    ContextBundle,
)


CITATION_GROUP_PATTERN = re.compile(
    r"\[\s*S[1-9]\d*"
    r"(?:\s*,\s*S[1-9]\d*)*\s*\]"
)

CITATION_ID_PATTERN = re.compile(
    r"\bS[1-9]\d*\b"
)


class CitationValidator:

    def validate(
        self,
        answer: str,
        context: ContextBundle,
        require_citations: bool = True,
    ) -> CitationValidationResult:

        citation_ids = []

        # ----------------------------------------------------
        # Extract citation groups
        # ----------------------------------------------------

        for match in (
            CITATION_GROUP_PATTERN.finditer(answer)
        ):

            group = match.group(0)

            ids = CITATION_ID_PATTERN.findall(
                group
            )

            citation_ids.extend(ids)

        # Preserve order and remove duplicates.

        citation_ids = list(
            dict.fromkeys(citation_ids)
        )

        available_ids = set(
            context.sources
        )

        unknown_ids = [
            citation_id
            for citation_id in citation_ids
            if citation_id not in available_ids
        ]

        missing_citations = (
            require_citations
            and not citation_ids
        )

        return CitationValidationResult(
            valid=(
                not unknown_ids
                and not missing_citations
            ),
            cited_ids=citation_ids,
            unknown_ids=unknown_ids,
            missing_citations=missing_citations,
        )

    