import json
from pathlib import Path
from collections import Counter


EVALUATION_DIR = Path("data/evaluation/retrieval")

QUESTIONS_PATH = EVALUATION_DIR / "questions.json"
CORPUS_PATH = EVALUATION_DIR / "corpus_review.json"
BACKUP_PATH = EVALUATION_DIR / "questions.unreviewed.json"


# Document identifiers

C = "e9dff11c3d63a03ee5244309ac04233cc9efbbb74d1536edefb6acfb59786bc4"

T = "8e222744e648b2d694c98b3e4781bbd60de4ca9cea441af986daf28258a5da4e"


# Format:
# (
#     primary_document,
#     direct_chunks,
#     supporting_chunks,
#     other_document_direct_chunks,
#     other_document_supporting_chunks
# )

LABELS = {
    "q01": (
        C, [8, 9, 10], [7, 28, 30], [], []
    ),
    "q02": (
        C, [9, 13, 29], [8, 28, 30], [], []
    ),
    "q03": (
        C, [15, 18], [6, 12, 17, 19], [], []
    ),
    "q04": (
        C, [12], [13, 14, 17], [], []
    ),
    "q05": (
        C, [26, 27], [18, 25, 28], [], []
    ),
    "q06": (
        C, [26, 27], [24, 25, 28], [], []
    ),
    "q07": (
        T, [72], [71, 73], [], []
    ),
    "q08": (
        T, [74], [75], [], []
    ),
    "q09": (
        C, [21, 22, 24], [6, 23, 25], [], [39, 40, 41]
    ),
    "q10": (
        T, [37, 38, 39], [21, 35, 47, 61, 123],
        [6, 21, 25], [22]
    ),
    "q11": (
        T, [23, 35, 39, 120, 123, 128],
        [37, 47, 117, 122, 124, 125, 126, 127, 152],
        [], []
    ),
    "q12": (
        T, [37], [21, 35, 115, 123], [], [22]
    ),
    "q13": (
        T, [46, 54, 76, 107], [34, 77, 132], [], []
    ),
    "q14": (
        T, [42, 59, 69, 124],
        [21, 43, 44, 45, 51, 116, 121], [], []
    ),
    "q15": (
        T, [76], [54, 77], [], []
    ),
    "q16": (
        T, [47, 57, 65, 74, 154],
        [17, 54, 72, 73, 75, 156], [], []
    ),
    "q17": (
        C, [13, 14], [9, 12, 18], [], []
    ),
    "q18": (
        T, [51, 59, 69], [42, 43, 45, 70, 124],
        [], []
    ),
    "q19": (
        T, [138, 139, 140],
        [
            137, 141, 142, 143, 144, 145,
            146, 147, 148, 149, 150, 151,
            152, 153, 154, 155, 156
        ],
        [], []
    ),
    "q20": (
        T, [67], [68], [], []
    ),
}


def load_json(path: Path):
    return json.loads(
        path.read_text(encoding="utf-8-sig")
    )


def build_relevance_labels(annotation):
    (
        source,
        direct,
        supporting,
        other_direct,
        other_supporting,
    ) = annotation

    other_source = T if source == C else C

    relevant_chunks = {}

    for index in supporting:
        relevant_chunks[f"{source}:{index}"] = 1

    for index in other_supporting:
        relevant_chunks[f"{other_source}:{index}"] = 1

    for index in direct:
        relevant_chunks[f"{source}:{index}"] = 2

    for index in other_direct:
        relevant_chunks[f"{other_source}:{index}"] = 2

    return relevant_chunks


def validate_relevance(question_id, relevance, corpus_keys):
    unknown_keys = set(relevance) - corpus_keys

    if unknown_keys:
        raise ValueError(
            f"{question_id}: Unknown chunks: {unknown_keys}"
        )

    if not any(grade == 2 for grade in relevance.values()):
        raise ValueError(
            f"{question_id}: No directly relevant chunk"
        )

    if any(grade not in (1, 2) for grade in relevance.values()):
        raise ValueError(
            f"{question_id}: Invalid relevance grade"
        )


def main():
    questions = load_json(QUESTIONS_PATH)
    corpus = load_json(CORPUS_PATH)

    corpus_keys = {
        chunk["chunk_key"]
        for chunk in corpus
    }

    question_ids = {
        question["id"]
        for question in questions
    }

    if len(corpus) != 171 or len(corpus_keys) != 171:
        raise ValueError(
            "Corpus does not match the reviewed corpus."
        )

    if len(questions) != 20 or question_ids != set(LABELS):
        raise ValueError(
            "Question IDs do not match the reviewed dataset."
        )

    stats = Counter()

    for question in questions:
        question_id = question["id"]

        relevance = build_relevance_labels(
            LABELS[question_id]
        )

        validate_relevance(
            question_id,
            relevance,
            corpus_keys
        )

        if question.get("reviewed"):
            if question.get("relevant_chunks") != relevance:
                raise ValueError(
                    f"{question_id}: Existing review differs. "
                    "Refusing to overwrite."
                )

        question["reviewed"] = True
        question["relevant_chunks"] = relevance

        direct_count = sum(
            grade == 2
            for grade in relevance.values()
        )

        supporting_count = sum(
            grade == 1
            for grade in relevance.values()
        )

        stats["direct"] += direct_count
        stats["supporting"] += supporting_count
        stats[question["split"]] += 1

        print(
            f"{question_id}: "
            f"direct={direct_count}, "
            f"supporting={supporting_count}"
        )

    # Preserve the original dataset
    if not BACKUP_PATH.exists():
        BACKUP_PATH.write_bytes(
            QUESTIONS_PATH.read_bytes()
        )

    QUESTIONS_PATH.write_text(
        json.dumps(
            questions,
            indent=2,
            ensure_ascii=False
        ),
        encoding="utf-8"
    )

    print("\nDATASET ANNOTATION COMPLETE")
    print(f"Questions: {len(questions)}")
    print(f"Corpus: {len(corpus_keys)}")
    print(f"Dev: {stats['dev']}")
    print(f"Test: {stats['test']}")
    print(f"Direct judgments: {stats['direct']}")
    print(f"Supporting judgments: {stats['supporting']}")
    print(f"Output: {QUESTIONS_PATH}")
    print(f"Backup: {BACKUP_PATH}")


if __name__ == "__main__":
    main()
    