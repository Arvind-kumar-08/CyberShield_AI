from dotenv import load_dotenv

from app.services.retrieval.groq_reranker import (
    GroqReranker,
)


def main():

    load_dotenv()

    reranker = GroqReranker()

    query = "What is phishing?"

    candidates = [
        {
            "chunk_key": "chunk_1",
            "content": (
                "Python is a general-purpose "
                "programming language."
            ),
        },
        {
            "chunk_key": "chunk_2",
            "content": (
                "Phishing is a cyberattack involving "
                "deceptive communications intended "
                "to steal sensitive information."
            ),
        },
        {
            "chunk_key": "chunk_3",
            "content": (
                "Users can reduce online security "
                "risks by verifying email senders."
            ),
        },
    ]

    result = reranker.rerank(
        query=query,
        candidates=candidates,
        top_k=3,
    )

    print("\nRERANKED RESULTS")

    for chunk in result["ranked_chunks"]:
        print(chunk)

    print(
        "\nLatency:",
        round(result["latency_ms"], 2),
        "ms",
    )

    print(
        "Input tokens:",
        result["input_tokens"],
    )

    print(
        "Output tokens:",
        result["output_tokens"],
    )


if __name__ == "__main__":
    main()