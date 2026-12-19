import unittest

from app.services.retrieval.groq_reranker import (
    validate_ranking,
)


class TestGroqReranker(unittest.TestCase):

    def test_valid_ranking(self):

        validate_ranking(
            ["D3", "D1", "D2"],
            ["D1", "D2", "D3"],
        )

    def test_missing_document(self):

        with self.assertRaises(ValueError):

            validate_ranking(
                ["D1"],
                ["D1", "D2"],
            )

    def test_duplicate_document(self):

        with self.assertRaises(ValueError):

            validate_ranking(
                ["D1", "D1"],
                ["D1", "D2"],
            )

    def test_hallucinated_document(self):

        with self.assertRaises(ValueError):

            validate_ranking(
                ["D1", "D99"],
                ["D1", "D2"],
            )

    def test_extra_document(self):

        with self.assertRaises(ValueError):

            validate_ranking(
                ["D1", "D2", "D3"],
                ["D1", "D2"],
            )

    def test_invalid_document_type(self):

        with self.assertRaises(ValueError):

            validate_ranking(
                ["D1", 2],
                ["D1", "D2"],
            )

    def test_invalid_response_type(self):

        with self.assertRaises(ValueError):

            validate_ranking(
                "D1",
                ["D1"],
            )

    def test_empty_ranking(self):

        validate_ranking([], [])


if __name__ == "__main__":
    unittest.main()