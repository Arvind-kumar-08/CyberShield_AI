from collections import defaultdict
from math import isfinite


def weighted_rrf(
    dense_results: list[str],
    sparse_results: list[str],
    dense_weight: float = 0.7,
    sparse_weight: float = 0.3,
    rrf_k: int = 60,
    top_k: int = 5,
) -> list[str]:

    if not all(
        isfinite(weight) and weight >= 0
        for weight in (dense_weight, sparse_weight)
    ):
        raise ValueError("Invalid retrieval weights")

    if dense_weight + sparse_weight == 0:
        raise ValueError("At least one weight must be positive")

    if rrf_k <= 0 or top_k <= 0:
        raise ValueError("rrf_k and top_k must be positive")

    scores = defaultdict(float)

    ranked_lists = [
        (dense_results, dense_weight),
        (sparse_results, sparse_weight),
    ]

    for results, weight in ranked_lists:

        if weight == 0:
            continue

        # Prevent duplicate chunks from receiving extra scores
        unique_results = list(dict.fromkeys(results))

        for rank, chunk_key in enumerate(
            unique_results,
            start=1
        ):
            scores[chunk_key] += weight / (rrf_k + rank)

    ranked_chunks = sorted(
        scores,
        key=lambda key: (-scores[key], key)
    )

    return ranked_chunks[:top_k]