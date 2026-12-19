import unittest

from scripts.weighted_rrf import weighted_rrf


class TestWeightedRRF(unittest.TestCase):

    def test_dense_only(self):

        result = weighted_rrf(
            ["A", "B", "C"],
            ["C", "D", "A"],
            dense_weight=1.0,
            sparse_weight=0.0,
        )

        self.assertEqual(
            result,
            ["A", "B", "C"]
        )

    def test_sparse_only(self):

        result = weighted_rrf(
            ["A", "B"],
            ["C", "D"],
            dense_weight=0.0,
            sparse_weight=1.0,
        )

        self.assertEqual(
            result,
            ["C", "D"]
        )

    def test_overlapping_chunks(self):

        result = weighted_rrf(
            ["A", "B"],
            ["B", "C"],
            dense_weight=0.5,
            sparse_weight=0.5,
        )

        self.assertEqual(result[0], "B")

    def test_top_k(self):

        result = weighted_rrf(
            ["A", "B", "C"],
            ["D", "E", "F"],
            top_k=2,
        )

        self.assertEqual(len(result), 2)

    def test_duplicate_chunks(self):

        result = weighted_rrf(
            ["A", "A", "B"],
            [],
        )

        self.assertEqual(
            result,
            ["A", "B"]
        )

    def test_empty_results(self):

        result = weighted_rrf([], [])

        self.assertEqual(result, [])

    def test_invalid_weights(self):

        with self.assertRaises(ValueError):

            weighted_rrf(
                ["A"],
                ["B"],
                dense_weight=-0.5,
            )

    def test_zero_weights(self):

        with self.assertRaises(ValueError):

            weighted_rrf(
                ["A"],
                ["B"],
                dense_weight=0,
                sparse_weight=0,
            )


if __name__ == "__main__":
    unittest.main()