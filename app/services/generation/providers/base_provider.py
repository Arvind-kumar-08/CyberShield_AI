from abc import ABC, abstractmethod

from app.services.generation.generation_config import (
    ProviderName,
)

from app.services.generation.generation_schemas import (
    GenerationPrompt,
    ProviderResponse,
)


class BaseLLMProvider(ABC):

    @property
    @abstractmethod
    def name(self) -> ProviderName:

        raise NotImplementedError

    @abstractmethod
    async def generate(
        self,
        prompt: GenerationPrompt,
        model: str,
        max_output_tokens: int,
        timeout_seconds: float,
    ) -> ProviderResponse:

        raise NotImplementedError

    @abstractmethod
    async def aclose(self) -> None:

        raise NotImplementedError