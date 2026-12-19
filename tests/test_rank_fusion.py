import unittest

from app.services.retrieval.rank_fusion import (
    reciprocal_rank_fusion,
)


class TestRankFusion(unittest.TestCase):

    def test_shared_chunk_ranks_first(self):

        dense = [
            {"chunk_id": "A"},
            {"chunk_id": "B"},
        ]

        sparse = [
            {"chunk_id": "B"},
            {"chunk_id": "C"},
        ]

        result = reciprocal_rank_fusion(
            [dense, sparse]
        )

        self.assertEqual(
            result[0]["chunk_id"],
            "B",
        )

    def test_empty_results(self):

        self.assertEqual(
            reciprocal_rank_fusion([[], []]),
            [],
        )

    def test_top_k(self):

        dense = [
            {"chunk_id": "A"},
            {"chunk_id": "B"},
            {"chunk_id": "C"},
        ]

        result = reciprocal_rank_fusion(
            [dense],
            top_k=2,
        )

        self.assertEqual(len(result), 2)

    def test_no_duplicates(self):

        result = reciprocal_rank_fusion([
            [{"chunk_id": "A"}],
            [{"chunk_id": "A"}],
        ])

        self.assertEqual(len(result), 1)

    def test_expected_score(self):

        result = reciprocal_rank_fusion([
            [{"chunk_id": "A"}],
            [{"chunk_id": "A"}],
        ], k=60)

        self.assertAlmostEqual(
            result[0]["rrf_score"],
            2 / 61,
        )


if __name__ == "__main__":
    unittest.main()