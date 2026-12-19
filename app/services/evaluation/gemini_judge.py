import os
import re
import time

from collections import Counter
from dataclasses import dataclass
from typing import Any

from google import genai
from google.genai import types

from app.services.evaluation.judge_prompt import (
    JUDGE_PROMPT_VERSION,
    JUDGE_SYSTEM_PROMPT,
    build_judge_prompt,
)

from app.services.evaluation.judge_schemas import (
    JudgeResult,
)


DEFAULT_JUDGE_MODEL = "gemini-3.5-flash-lite"


CITATION_GROUP_PATTERN = re.compile(
    r"\[\s*S[1-9]\d*"
    r"(?:\s*,\s*S[1-9]\d*)*\s*\]"
)

CITATION_ID_PATTERN = re.compile(
    r"\bS[1-9]\d*\b"
)


@dataclass
class JudgeEvaluation:

    result: JudgeResult

    model: str

    prompt_version: str

    latency_ms: float

    usage: dict[str, Any]

    raw_response: str


class GeminiJudge:

    def __init__(
        self,
        model: str = DEFAULT_JUDGE_MODEL,
        api_key: str | None = None,
        timeout_seconds: int = 120,
    ):

        key = api_key or os.getenv("GEMINI_API_KEY")

        if not key:
            raise RuntimeError(
                "GEMINI_API_KEY is not configured"
            )

        self.model = model

        self.client = genai.Client(
            api_key=key,
            vertexai=False,
            http_options=types.HttpOptions(
                timeout=timeout_seconds * 1000,
                retry_options=types.HttpRetryOptions(
                attempts=4,
                initial_delay=2.0,
                max_delay=20.0,
                exp_base=2.0,
                jitter=1.0,
                http_status_codes=[
                    500,
                    502,
                    503,
                    504,
                ],
),
            ),
        )

    @staticmethod
    def extract_citations(
        answer: str,
    ) -> set[str]:

        citation_ids = set()

        for match in (
            CITATION_GROUP_PATTERN.finditer(answer)
        ):

            citation_ids.update(
                CITATION_ID_PATTERN.findall(
                    match.group()
                )
            )

        return citation_ids

    @staticmethod
    def validate_result(
        result: JudgeResult,
        answer: str,
        reference_facts: list[str],
        passages: list[dict],
    ) -> None:

        # --------------------------------------------
        # Validate reference fact IDs
        # --------------------------------------------

        expected_fact_ids = [
            f"F{index}"
            for index in range(
                1,
                len(reference_facts) + 1,
            )
        ]

        actual_fact_ids = [
            fact.fact_id
            for fact in result.reference_facts
        ]

        if Counter(actual_fact_ids) != Counter(
            expected_fact_ids
        ):
            raise ValueError(
                "Missing, duplicate or unknown "
                "reference fact IDs"
            )

        # --------------------------------------------
        # Validate context passage IDs
        # --------------------------------------------

        expected_passage_ids = [
            passage["citation_id"]
            for passage in passages
        ]

        if len(expected_passage_ids) != len(
            set(expected_passage_ids)
        ):
            raise ValueError(
                "Duplicate input passage IDs"
            )

        actual_passage_ids = [
            passage.citation_id
            for passage in result.passages
        ]

        if Counter(actual_passage_ids) != Counter(
            expected_passage_ids
        ):
            raise ValueError(
                "Missing, duplicate or unknown "
                "passage IDs"
            )

        # --------------------------------------------
        # Validate citations
        # --------------------------------------------

        answer_citations = GeminiJudge.extract_citations(
            answer
        )

        available_citations = set(
            expected_passage_ids
        )

        if not answer_citations.issubset(
            available_citations
        ):
            raise ValueError(
                "Answer contains unknown citation IDs"
            )

        assessed_citations = set()

        for claim in result.claims:

            claim_citations = [
                citation.citation_id
                for citation in claim.citations
            ]

            if len(claim_citations) != len(
                set(claim_citations)
            ):
                raise ValueError(
                    "Duplicate citations within a claim"
                )

            for citation_id in claim_citations:

                if citation_id not in answer_citations:
                    raise ValueError(
                        "Judge invented a citation"
                    )

                assessed_citations.add(citation_id)

        if assessed_citations != answer_citations:
            raise ValueError(
                "Judge omitted answer citations"
            )

        # Successful answer evaluations should
        # contain substantive claims.

        if not result.claims:
            raise ValueError(
                "Judge returned no factual claims"
            )

        normalized_claims = [
            " ".join(
                claim.claim.casefold().split()
            )
            for claim in result.claims
        ]

        if len(normalized_claims) != len(
            set(normalized_claims)
        ):
            raise ValueError(
                "Judge returned duplicate claims"
            )

    def evaluate(
        self,
        question: str,
        answer: str,
        reference_facts: list[str],
        passages: list[dict],
    ) -> JudgeEvaluation:

        prompt = build_judge_prompt(
            question=question,
            answer=answer,
            reference_facts=reference_facts,
            passages=passages,
        )

        started = time.perf_counter()

        response = self.client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=JUDGE_SYSTEM_PROMPT,
                temperature=0.0,
                max_output_tokens=16000,
                response_mime_type="application/json",
                response_json_schema=(
                    JudgeResult.model_json_schema()
                ),
            ),
        )

        latency_ms = round(
            (time.perf_counter() - started) * 1000,
            3,
        )

        raw_response = response.text

        if not raw_response:
            raise RuntimeError(
                "Gemini judge returned an empty response"
            )

        # Pydantic validates structure, field types
        # and allowed enum values.

        result = JudgeResult.model_validate_json(
            raw_response
        )

        # Additional validation checks consistency
        # with the actual evaluation inputs.

        self.validate_result(
            result=result,
            answer=answer,
            reference_facts=reference_facts,
            passages=passages,
        )

        usage = (
            response.usage_metadata.model_dump(
                mode="json",
                exclude_none=True,
            )
            if response.usage_metadata
            else {}
        )

        return JudgeEvaluation(
            result=result,
            model=self.model,
            prompt_version=JUDGE_PROMPT_VERSION,
            latency_ms=latency_ms,
            usage=usage,
            raw_response=raw_response,
        )

    def close(self) -> None:

        self.client.close()