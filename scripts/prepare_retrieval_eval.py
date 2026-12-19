import json

from pathlib import Path

from sqlalchemy import text, bindparam
from sqlmodel import Session

from app.core.config import settings
from app.db.database import engine

from scripts.search_chunks import (
    load_scope,
    verify_scope,
)

from app.services.retrieval.retriever import (
    COMMON_COLUMNS,
    COMMON_FROM,
    COMMON_FILTER,
    MODEL,
    FORMAT_VERSION,
)


OUTPUT_DIR = Path("data/evaluation/retrieval")


QUESTIONS = [
    # Cyber safety and awareness
    ("q01", "dev", "cyber_safety",
     "What is cyberbullying and how should a student respond?"),

    ("q02", "dev", "cyber_safety",
     "How can students protect their privacy on social media?"),

    ("q03", "dev", "cyber_safety",
     "What precautions should children take while gaming online?"),

    ("q04", "test", "cyber_safety",
     "What is online grooming?"),

    # Financial fraud
    ("q05", "dev", "financial_fraud",
     "How can users protect their payment card information?"),

    ("q06", "dev", "financial_fraud",
     "What security precautions are recommended for online transactions?"),

    ("q07", "test", "financial_fraud",
     "What weaknesses were highlighted in the digital wallet exploitation case?"),

    ("q08", "test", "financial_fraud",
     "What happened in the cashback manipulation case?"),

    # Social engineering
    ("q09", "dev", "social_engineering",
     "How can I identify a suspicious email?"),

    ("q10", "dev", "social_engineering",
     "How do attackers use social engineering to steal credentials?"),

    ("q11", "test", "social_engineering",
     "How is artificial intelligence changing cyber threats?"),

    ("q12", "test", "social_engineering",
     "What is business email compromise?"),

    # Technical cybersecurity
    ("q13", "dev", "technical",
     "How do cloud misconfigurations introduce security risks?"),

    ("q14", "dev", "technical",
     "What are the cybersecurity risks associated with third-party vendors?"),

    ("q15", "test", "technical",
     "How was cross-site scripting involved in the webshell breach?"),

    ("q16", "test", "technical",
     "What security risks are associated with vulnerable APIs?"),

    # Scenario-based
    ("q17", "dev", "scenario",
     "An unknown person asks a student for private photos online. "
     "What precautions should the student take?"),

    ("q18", "dev", "scenario",
     "A bank depends on an external core banking provider. "
     "What security risks should it consider?"),

    ("q19", "dev", "scenario",
     "An organization wants to improve cybersecurity across people, "
     "processes and technology. What should it focus on?"),

    ("q20", "test", "scenario",
     "A financial institution notices repeated low-value unauthorized "
     "transactions. Which case study describes a similar threat?"),
]


def chunk_key(source_sha256, chunk_index):

    return f"{source_sha256}:{chunk_index}"


def export_corpus(session, scope):

    statement = text(f"""
        SELECT {COMMON_COLUMNS}
        {COMMON_FROM}
        WHERE {COMMON_FILTER}
        ORDER BY
            dv.content_hash,
            dc.chunk_index
    """).bindparams(
        bindparam("version_ids", expanding=True)
    )

    results = session.execute(
        statement,
        {
            "version_ids": list(scope),
            "model": MODEL,
            "input_format": FORMAT_VERSION,
        }
    ).mappings().all()

    return [
        {
            "chunk_key": chunk_key(
                row["source_sha256"],
                row["chunk_index"],
            ),
            "source_sha256": row["source_sha256"],
            "chunk_index": row["chunk_index"],
            "document_title": row["document_title"],
            "section_title": row["section_title"],
            "page_numbers": row["chunk_metadata"].get(
                "page_numbers", []
            ),
            "content": row["content"],
        }
        for row in results
    ]


def main():

    if settings.APP_ENV == "production":
        raise RuntimeError(
            "Evaluation must run outside production"
        )

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    questions_path = OUTPUT_DIR / "questions.json"

    if questions_path.exists():
        raise FileExistsError(
            "questions.json already exists. "
            "Preserve existing relevance annotations."
        )

    scope = load_scope()

    try:
        with Session(engine) as session:
            with session.begin():

                session.execute(text("""
                    SET TRANSACTION
                    ISOLATION LEVEL REPEATABLE READ,
                    READ ONLY
                """))

                verify_scope(session, scope)

                corpus = export_corpus(
                    session,
                    scope,
                )

    finally:
        engine.dispose()

    if len(corpus) != sum(
        count for _, count in scope.values()
    ):
        raise RuntimeError("Corpus count mismatch")

    (OUTPUT_DIR / "corpus_review.json").write_text(
        json.dumps(
            corpus,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    dataset = [
        {
            "id": question_id,
            "split": split,
            "category": category,
            "question": question,
            "reviewed": False,
            "relevant_chunks": {},
        }
        for question_id, split, category, question
        in QUESTIONS
    ]

    questions_path.write_text(
        json.dumps(
            dataset,
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print(f"Exported chunks: {len(corpus)}")
    print(f"Evaluation questions: {len(dataset)}")
    print(f"Output: {OUTPUT_DIR.resolve()}")


if __name__ == "__main__":
    main()