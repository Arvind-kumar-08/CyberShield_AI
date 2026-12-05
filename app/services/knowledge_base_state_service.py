from sqlalchemy import func, update

from sqlmodel import Session, select

from app.models.knowledge_base_state import (
    KnowledgeBaseState,
)


def get_knowledge_base_revision(
    session: Session,
) -> int:

    statement = (
        select(KnowledgeBaseState.revision)
        .where(KnowledgeBaseState.id == 1)
    )

    revision = session.exec(
        statement
    ).one_or_none()

    if revision is None:
        raise RuntimeError(
            "Knowledge base state is not initialized"
        )

    return revision


def increment_knowledge_base_revision(
    session: Session,
) -> int:

    statement = (
        update(KnowledgeBaseState)
        .where(KnowledgeBaseState.id == 1)
        .values(
            revision=KnowledgeBaseState.revision + 1,
            updated_at=func.now(),
        )
        .returning(
            KnowledgeBaseState.revision
        )
    )

    revision = session.execute(
        statement
    ).scalar_one_or_none()

    if revision is None:
        raise RuntimeError(
            "Knowledge base state is not initialized"
        )

    return revision