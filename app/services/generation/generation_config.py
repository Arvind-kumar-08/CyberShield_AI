from enum import Enum

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from pydantic_settings import (
    BaseSettings,
    SettingsConfigDict,
)


class ProviderName(str, Enum):

    GROQ = "groq"
    GEMINI = "gemini"


class ModelRoute(BaseModel):

    model_config = ConfigDict(frozen=True)

    provider: ProviderName

    model: str = Field(min_length=1)


class GenerationConfig(BaseSettings):

    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="GENERATION_",
        extra="ignore",
        case_sensitive=False,
    )

    primary_provider: ProviderName = (
        ProviderName.GROQ
    )

    primary_model: str = (
        "openai/gpt-oss-120b"
    )

    fallback_1_provider: ProviderName = (
        ProviderName.GROQ
    )

    fallback_1_model: str = (
        "openai/gpt-oss-20b"
    )

    fallback_2_provider: ProviderName = (
        ProviderName.GEMINI
    )

    fallback_2_model: str = ""

    fallback_enabled: bool = True

    provider_timeout_seconds: float = Field(
        default=15.0,
        gt=0,
        le=120,
    )

    total_timeout_seconds: float = Field(
        default=40.0,
        gt=0,
        le=180,
    )

    max_output_tokens: int = Field(
        default=2048,
        ge=128,
        le=8192,
    )

    @model_validator(mode="after")
    def validate_config(self):

        if not self.primary_model.strip():
            raise ValueError(
                "Primary model cannot be empty"
            )

        if (
            self.total_timeout_seconds
            < self.provider_timeout_seconds
        ):
            raise ValueError(
                "Total timeout must be greater "
                "than or equal to provider timeout"
            )

        routes = self.get_routes()

        route_keys = [
            (route.provider, route.model)
            for route in routes
        ]

        if len(route_keys) != len(set(route_keys)):
            raise ValueError(
                "Duplicate generation model routes"
            )

        return self

    def get_routes(self) -> list[ModelRoute]:

        routes = [
            ModelRoute(
                provider=self.primary_provider,
                model=self.primary_model.strip(),
            )
        ]

        if not self.fallback_enabled:
            return routes

        fallback_models = [
            (
                self.fallback_1_provider,
                self.fallback_1_model,
            ),
            (
                self.fallback_2_provider,
                self.fallback_2_model,
            ),
        ]

        for provider, model in fallback_models:

            if model.strip():

                routes.append(
                    ModelRoute(
                        provider=provider,
                        model=model.strip(),
                    )
                )

        return routes