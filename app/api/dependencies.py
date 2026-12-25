from typing import Annotated, AsyncIterator

from fastapi import Depends, HTTPException, Request, status
from sqlmodel import Session
from redis import Redis

from app.api.auth_dependencies import CurrentUserDep
from app.api.rate_limits import enforce_rag_limit
from app.schemas.rag import AskRequest
from app.db.database import get_session
from app.db.redis import get_redis

from app.services.rag.rag_resources import (
    RAGResourceBusy,
    RAGResourcesClosed,
)
from app.services.rag.rag_service import RAGService, open_rag_service
from app.services.retrieval.snapshot_corpus import verify_scope


SessionDep = Annotated[Session, Depends(get_session)]
RedisDep = Annotated[Redis, Depends(get_redis)]


async def get_rag_service(
    request: Request,
    user: CurrentUserDep,
    payload: AskRequest,
) -> AsyncIterator[RAGService]:
    # Authenticate before attempting a lease (even if the factory is called
    # from another route). The auth service closes its DB transaction first.
    # Use the same named body parameter as the ask route. FastAPI validates
    # this dependency's body before opening a resource lease, so malformed
    # questions do not occupy the sole pipeline slot.
    await enforce_rag_limit(request, user.id)
    owner = getattr(request.app.state, "rag_resources", None)
    options = getattr(request.app.state, "rag_options", None)
    scope = getattr(request.app.state, "rag_scope", None)

    if owner is None or options is None or not scope:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service is unavailable",
        )

    try:
        async with open_rag_service(
            options,
            load_scope=lambda: dict(scope),
            verify_scope=verify_scope,
            shared_resources=owner,
            lease_timeout_seconds=30.0,
        ) as service:
            yield service
    except (RAGResourceBusy, RAGResourcesClosed) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="RAG service is temporarily unavailable. Please retry.",
            headers={"Retry-After": "5"},
        ) from exc


RAGServiceDep = Annotated[RAGService, Depends(get_rag_service)]
