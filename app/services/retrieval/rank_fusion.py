def reciprocal_rank_fusion(
    ranked_lists: list[list[dict]],
    k: int = 60,
    top_k: int = 5,
) -> list[dict]:

    if k < 1 or top_k < 1:
        raise ValueError("k and top_k must be positive")

    fused = {}

    for ranked_results in ranked_lists:
        seen = set()

        for rank, result in enumerate(
            ranked_results, start=1
        ):
            chunk_id = str(result["chunk_id"])

            if chunk_id in seen:
                raise ValueError(
                    "Duplicate chunk in ranked list"
                )

            seen.add(chunk_id)

            if chunk_id not in fused:
                fused[chunk_id] = {
                    **result,
                    "rrf_score": 0.0,
                }

            fused[chunk_id]["rrf_score"] += (
                1.0 / (k + rank)
            )

            for field in (
                "dense_score",
                "sparse_score",
                "dense_rank",
                "sparse_rank",
            ):
                if field in result:
                    fused[chunk_id][field] = result[field]

    return sorted(
        fused.values(),
        key=lambda item: (
            -item["rrf_score"],
            str(item["chunk_id"]),
        ),
    )[:top_k]