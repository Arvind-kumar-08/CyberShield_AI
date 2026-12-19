from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)


class RetrievalConfig(BaseModel):

    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
    )

    candidate_k: int = Field(
        default=10,
        ge=1,
        le=50,
    )

    final_top_k: int = Field(
        default=5,
        ge=1,
        le=20,
    )

    embedding_model: str = "gemini-embedding-2"

    embedding_dimension: int = 768

    reranker_model: str = "openai/gpt-oss-20b"

    enable_reranking: bool = True

    embedding_timeout_seconds: float = Field(
        default=15.0,
        gt=0,
    )

    retrieval_timeout_seconds: float = Field(
        default=5.0,
        gt=0,
    )

    reranking_timeout_seconds: float = Field(
        default=10.0,
        gt=0,
    )

    max_query_length: int = Field(
        default=4000,
        ge=1,
    )

    @model_validator(mode="after")
    def validate_candidate_depth(self):

        if self.final_top_k > self.candidate_k:

            raise ValueError(
                "final_top_k cannot exceed candidate_k"
            )

        return self