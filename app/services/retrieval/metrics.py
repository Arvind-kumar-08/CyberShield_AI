import math


def precision_at_k(
    retrieved: list[str],
    relevant: dict[str, int],
    k: int,
) -> float:

    if k < 1:
        raise ValueError("k must be positive")

    top_k = retrieved[:k]

    hits = len({
        chunk for chunk in top_k
        if relevant.get(chunk, 0) > 0
    })

    return hits / k


def recall_at_k(
    retrieved: list[str],
    relevant: dict[str, int],
    k: int,
) -> float:

    relevant_ids = {
        chunk
        for chunk, grade in relevant.items()
        if grade > 0
    }

    if not relevant_ids:
        raise ValueError("No relevant chunks")

    hits = len(
        set(retrieved[:k]) & relevant_ids
    )

    return hits / len(relevant_ids)


def reciprocal_rank(
    retrieved: list[str],
    relevant: dict[str, int],
    k: int,
) -> float:

    for rank, chunk in enumerate(
        retrieved[:k],
        start=1,
    ):
        if relevant.get(chunk, 0) > 0:
            return 1.0 / rank

    return 0.0


def ndcg_at_k(
    retrieved: list[str],
    relevant: dict[str, int],
    k: int,
) -> float:

    dcg = sum(
        (2 ** relevant.get(chunk, 0) - 1)
        / math.log2(rank + 1)
        for rank, chunk in enumerate(
            retrieved[:k],
            start=1,
        )
    )

    ideal_grades = sorted(
        relevant.values(),
        reverse=True,
    )[:k]

    idcg = sum(
        (2 ** grade - 1)
        / math.log2(rank + 1)
        for rank, grade in enumerate(
            ideal_grades,
            start=1,
        )
    )

    return dcg / idcg if idcg > 0 else 0.0


def evaluate_ranking(
    retrieved: list[str],
    relevant: dict[str, int],
    k: int = 5,
) -> dict:

    if k < 1:
        raise ValueError("k must be positive")

    if len(retrieved) != len(set(retrieved)):
        raise ValueError("Duplicate retrieved chunks")

    return {
        "precision": precision_at_k(
            retrieved, relevant, k
        ),
        "recall": recall_at_k(
            retrieved, relevant, k
        ),
        "reciprocal_rank": reciprocal_rank(
            retrieved, relevant, k
        ),
        "ndcg": ndcg_at_k(
            retrieved, relevant, k
        ),
    }