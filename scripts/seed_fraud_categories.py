import logging
from uuid import UUID, uuid4

from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, select

import app.models
from app.core.fraud_taxonomy import FRAUD_TAXONOMY
from app.db.database import engine
from app.models.fraud_category import FraudCategory
from app.services.knowledge_base_state_service import (
    increment_knowledge_base_revision,
)


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def ensure_category(
    session: Session,
    *,
    name: str,
    slug: str,
    parent_id: UUID | None = None,
) -> tuple[UUID, bool]:

    statement = (
        insert(FraudCategory)
        .values(
            id=uuid4(),
            name=name,
            slug=slug,
            parent_id=parent_id,
        )
        .on_conflict_do_nothing(
            index_elements=["slug"]
        )
        .returning(FraudCategory.id)
    )

    inserted_id = session.execute(
        statement
    ).scalar_one_or_none()

    if inserted_id is not None:
        logger.info("Created category: %s", slug)
        return inserted_id, True

    existing = session.exec(
        select(FraudCategory).where(
            FraudCategory.slug == slug
        )
    ).one()

    if existing.parent_id != parent_id:
        raise RuntimeError(
            f"Category hierarchy conflict: {slug}"
        )

    logger.info("Category already exists: %s", slug)

    return existing.id, False


def seed_fraud_categories() -> None:

    inserted_count = 0
    skipped_count = 0

    with Session(engine) as session:

        with session.begin():

            for parent_slug, parent_data in (
                FRAUD_TAXONOMY.items()
            ):

                parent_id, created = ensure_category(
                    session,
                    name=parent_data["name"],
                    slug=parent_slug,
                )

                inserted_count += int(created)
                skipped_count += int(not created)

                for child_slug, child_name in (
                    parent_data["children"].items()
                ):

                    _, created = ensure_category(
                        session,
                        name=child_name,
                        slug=child_slug,
                        parent_id=parent_id,
                    )

                    inserted_count += int(created)
                    skipped_count += int(not created)

            if inserted_count > 0:

                revision = (
                    increment_knowledge_base_revision(
                        session
                    )
                )

                logger.info(
                    "Knowledge base revision updated to %s",
                    revision,
                )

    logger.info(
        "Seeding completed: inserted=%s, skipped=%s",
        inserted_count,
        skipped_count,
    )


if __name__ == "__main__":
    seed_fraud_categories()