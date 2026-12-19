import unittest

from app.services.evaluation.judge_schemas import (
    JudgeResult,
)

from app.services.evaluation.metrics import (
    MetricCalculator,
    safe_ratio,
)


class TestEvaluationMetrics(unittest.TestCase):

    def setUp(self):

        self.result = JudgeResult.model_validate({
            "claims": [
                {
                    "claim": "Enable two-factor authentication.",
                    "verdict": "supported",
                    "reason": "The context recommends it.",
                    "citations": [
                        {
                            "citation_id": "S1",
                            "verdict": "supported",
                            "reason": "Directly supports claim.",
                        }
                    ],
                },
                {
                    "claim": "Keep accounts private.",
                    "verdict": "supported",
                    "reason": "Supported by the context.",
                    "citations": [],
                },
                {
                    "claim": "An unsupported recommendation.",
                    "verdict": "unsupported",
                    "reason": "No supporting evidence.",
                    "citations": [
                        {
                            "citation_id": "S2",
                            "verdict": "unsupported",
                            "reason": "Passage does not support claim.",
                        }
                    ],
                },
            ],
            "reference_facts": [
                {
                    "fact_id": "F1",
                    "coverage": "complete",
                    "reason": "Fully covered.",
                },
                {
                    "fact_id": "F2",
                    "coverage": "partial",
                    "reason": "Partially covered.",
                },
            ],
            "passages": [
                {
                    "citation_id": "S1",
                    "relevant": True,
                    "reason": "Relevant evidence.",
                },
                {
                    "citation_id": "S2",
                    "relevant": False,
                    "reason": "Unrelated passage.",
                },
            ],
            "answer_relevance": "relevant",
            "relevance_reason": "Addresses the question.",
        })

        self.metrics = MetricCalculator.calculate(
            self.result
        )

    def test_faithfulness(self):

        self.assertAlmostEqual(
            self.metrics.faithfulness,
            0.6667,
        )

    def test_answer_relevance(self):

        self.assertEqual(
            self.metrics.answer_relevance,
            1.0,
        )

    def test_answer_completeness(self):

        self.assertEqual(
            self.metrics.answer_completeness,
            0.75,
        )

    def test_citation_correctness(self):

        self.assertEqual(
            self.metrics.citation_correctness,
            0.5,
        )

    def test_citation_coverage(self):

        self.assertAlmostEqual(
            self.metrics.citation_coverage,
            0.6667,
        )

    def test_context_relevance(self):

        self.assertEqual(
            self.metrics.context_relevance,
            0.5,
        )

    def test_claim_counts(self):

        self.assertEqual(
            self.metrics.claim_count, 3
        )

        self.assertEqual(
            self.metrics.supported_claim_count, 2
        )

        self.assertEqual(
            self.metrics.unsupported_claim_count, 1
        )

    def test_zero_denominator(self):

        self.assertIsNone(
            safe_ratio(0, 0)
        )

    def test_empty_evaluation(self):

        result = JudgeResult.model_validate({
            "claims": [],
            "reference_facts": [],
            "passages": [],
            "answer_relevance": "irrelevant",
            "relevance_reason": "No answer.",
        })

        metrics = MetricCalculator.calculate(result)

        self.assertIsNone(metrics.faithfulness)
        self.assertIsNone(metrics.answer_completeness)
        self.assertIsNone(metrics.citation_correctness)
        self.assertIsNone(metrics.citation_coverage)
        self.assertIsNone(metrics.context_relevance)


if __name__ == "__main__":
    unittest.main()