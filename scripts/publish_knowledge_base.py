import argparse
import logging

from uuid import UUID

from sqlmodel import Session

from app.db.database import engine

from app.services.knowledge_base.publication_schemas import (
    PublicationRequest,
    PublicationTarget,
)

from app.services.knowledge_base.publication_service import (
    PublicationService,
)


def main():

    parser = argparse.ArgumentParser(
        description="Inspect knowledge base publication"
    )

    parser.add_argument(
        "--expected-revision",
        type=int,
        required=True,
    )

    args = parser.parse_args()

    targets = [

        PublicationTarget(
            version_id=UUID(
                "912452a9-2688-4ce3-9499-114d5ccfdaa7"
            ),
            expected_content_hash=(
                "e9dff11c3d63a03ee5244309ac04233cc"
                "9efbbb74d1536edefb6acfb59786bc4"
            ),
            expected_chunk_count=32,
        ),

        PublicationTarget(
            version_id=UUID(
                "a987a976-de85-4c1c-9de8-4267ee750001"
            ),
            expected_content_hash=(
                "8e222744e648b2d694c98b3e4781bbd6"
                "0de4ca9cea441af986daf28258a5da4e"
            ),
            expected_chunk_count=139,
        ),
    ]

    request = PublicationRequest(
        targets=targets,
        expected_revision=args.expected_revision,
        dry_run=True,
    )

    try:

        with Session(engine) as session:

            service = PublicationService(
                session=session
            )

            result = service.publish(
                request
            )

            print(
                "=" * 65
            )

            print(
                "KNOWLEDGE BASE PUBLICATION - DRY RUN"
            )

            print(
                "=" * 65
            )

            print(
                result.model_dump_json(
                    indent=2
                )
            )

    finally:

        engine.dispose()


if __name__ == "__main__":

    logging.basicConfig(
        level=logging.INFO
    )

    main()