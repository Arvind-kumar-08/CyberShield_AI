from typing import Literal

from pydantic import BaseModel


class LivenessResponse(BaseModel):
    status: Literal["alive"]


class DependencyHealth(BaseModel):
    status: Literal["healthy", "unhealthy"]


class ReadinessResponse(BaseModel):
    status: Literal[
        "ready",
        "degraded",
        "not_ready",
    ]

    checks: dict[str, DependencyHealth]