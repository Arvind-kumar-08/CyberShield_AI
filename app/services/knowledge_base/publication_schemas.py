from uuid import UUID

from pydantic import (
    BaseModel,
    Field,
    model_validator,
)


class PublicationTarget(BaseModel):

    version_id: UUID

    expected_content_hash: str = Field(
        pattern=r"^[0-9a-f]{64}$"
    )

    expected_chunk_count: int = Field(gt=0)


class PublicationRequest(BaseModel):

    targets: list[PublicationTarget] = Field(
        min_length=1
    )

    expected_revision: int = Field(ge=1)

    dry_run: bool = True

    @model_validator(mode="after")
    def validate_targets(self):

        version_ids = [
            target.version_id
            for target in self.targets
        ]

        if len(version_ids) != len(set(version_ids)):

            raise ValueError(
                "Duplicate target version IDs"
            )

        return self


class PublicationItem(BaseModel):

    document_id: UUID

    document_title: str

    version_id: UUID

    previous_version_id: UUID | None = None

    version_number: int

    chunk_count: int

    action: str


class PublicationResult(BaseModel):

    previous_revision: int

    current_revision: int

    proposed_revision: int

    dry_run: bool

    changed: bool

    total_chunks: int

    items: list[PublicationItem]