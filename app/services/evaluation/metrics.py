from app.services.evaluation.judge_schemas import (
    AnswerRelevance,
    EvidenceVerdict,
    EvaluationMetrics,
    FactCoverage,
    JudgeResult,
)


def safe_ratio(
    numerator: float,
    denominator: int,
) -> float | None:

    if denominator == 0:
        return None

    return round(numerator / denominator, 4)


class MetricCalculator:

    @staticmethod
    def calculate(
        result: JudgeResult,
    ) -> EvaluationMetrics:

        claims = result.claims

        facts = result.reference_facts

        passages = result.passages

        # --------------------------------------------
        # 1. Faithfulness
        # --------------------------------------------

        supported = sum(
            claim.verdict == EvidenceVerdict.SUPPORTED
            for claim in claims
        )

        unsupported = sum(
            claim.verdict == EvidenceVerdict.UNSUPPORTED
            for claim in claims
        )

        contradicted = sum(
            claim.verdict == EvidenceVerdict.CONTRADICTED
            for claim in claims
        )

        faithfulness = safe_ratio(
            supported,
            len(claims),
        )

        # --------------------------------------------
        # 2. Answer relevance
        # --------------------------------------------

        relevance_scores = {
            AnswerRelevance.RELEVANT: 1.0,
            AnswerRelevance.PARTIALLY_RELEVANT: 0.5,
            AnswerRelevance.IRRELEVANT: 0.0,
        }

        answer_relevance = relevance_scores[
            result.answer_relevance
        ]

        # --------------------------------------------
        # 3. Answer completeness
        # --------------------------------------------

        coverage_scores = {
            FactCoverage.COMPLETE: 1.0,
            FactCoverage.PARTIAL: 0.5,
            FactCoverage.MISSING: 0.0,
            FactCoverage.CONTRADICTED: 0.0,
        }

        completeness = safe_ratio(
            sum(
                coverage_scores[fact.coverage]
                for fact in facts
            ),
            len(facts),
        )

        # --------------------------------------------
        # 4. Citation correctness
        # --------------------------------------------

        citations = [
            citation
            for claim in claims
            for citation in claim.citations
        ]

        correct_citations = sum(
            citation.verdict == EvidenceVerdict.SUPPORTED
            for citation in citations
        )

        citation_correctness = safe_ratio(
            correct_citations,
            len(citations),
        )

        # --------------------------------------------
        # 5. Citation coverage
        # --------------------------------------------

        cited_claims = sum(
            bool(claim.citations)
            for claim in claims
        )

        citation_coverage = safe_ratio(
            cited_claims,
            len(claims),
        )

        # --------------------------------------------
        # 6. Context relevance
        # --------------------------------------------

        relevant_passages = sum(
            passage.relevant
            for passage in passages
        )

        context_relevance = safe_ratio(
            relevant_passages,
            len(passages),
        )

        return EvaluationMetrics(

            faithfulness=faithfulness,

            answer_relevance=answer_relevance,

            answer_completeness=completeness,

            citation_correctness=citation_correctness,

            citation_coverage=citation_coverage,

            context_relevance=context_relevance,

            claim_count=len(claims),

            supported_claim_count=supported,

            unsupported_claim_count=unsupported,

            contradicted_claim_count=contradicted,
        )