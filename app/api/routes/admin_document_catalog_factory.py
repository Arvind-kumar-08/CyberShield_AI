"""Read-only routes isolated from multipart upload and ingestion worker."""
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request, Response
from starlette.responses import JSONResponse
from app.schemas.admin_document_catalog import (
    CatalogError, DocumentPage, DocumentSummary, VersionDetail, VersionPage, VersionStatus,
)
from app.services.knowledge_base.document_catalog_repository import CatalogFailure, ERRORS


def catalog_router(admin_dependency, service):
    router = APIRouter(prefix="/admin/documents", tags=["Admin Documents"],
                       responses={code: {"model": CatalogError} for code in (401, 403, 404, 422, 503)})

    def call(request, response, fn, *args, **kwargs):
        response.headers["Cache-Control"] = "no-store"
        try:
            return fn(*args, **kwargs)
        except CatalogFailure as exc:
            status, detail = ERRORS[exc.code]
            rid = str(getattr(request.state, "http_request_id", None) or uuid4())
            return JSONResponse(status_code=status,
                                content={"error_code": exc.code, "detail": detail, "request_id": rid},
                                headers={"Cache-Control": "no-store", "X-Request-ID": rid})

    @router.get("", response_model=DocumentPage, summary="List documents")
    def listing(request: Request, response: Response, admin=Depends(admin_dependency),
                search: Annotated[str | None, Query(max_length=500)] = None,
                source_id: UUID | None = None, is_active: bool | None = None,
                status: Annotated[VersionStatus | None, Query(description="Status of the latest version")] = None,
                limit: Annotated[int, Query(ge=1, le=100)] = 50,
                offset: Annotated[int, Query(ge=0, le=100000)] = 0):
        return call(request, response, service.list,
                    search=search.strip() if search else None, source_id=source_id,
                    is_active=is_active, status=status, limit=limit, offset=offset)

    @router.get("/{document_id}", response_model=DocumentSummary, summary="Get document details")
    def detail(document_id: UUID, request: Request, response: Response, admin=Depends(admin_dependency)):
        return call(request, response, service.get, document_id)

    @router.get("/{document_id}/versions", response_model=VersionPage, summary="List document versions")
    def versions(document_id: UUID, request: Request, response: Response, admin=Depends(admin_dependency),
                 limit: Annotated[int, Query(ge=1, le=100)] = 50,
                 offset: Annotated[int, Query(ge=0, le=100000)] = 0):
        return call(request, response, service.versions, document_id, limit=limit, offset=offset)

    @router.get("/{document_id}/versions/{version_id}", response_model=VersionDetail,
                summary="Get document version details")
    def version(document_id: UUID, version_id: UUID, request: Request, response: Response,
                admin=Depends(admin_dependency)):
        return call(request, response, service.version, document_id, version_id)

    return router
