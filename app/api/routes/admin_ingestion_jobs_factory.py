"""Read-only admin ingestion monitoring endpoints."""
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Query, Request, Response
from starlette.responses import JSONResponse

from app.schemas.admin_ingestion_jobs import JobMonitoringError, JobPage, JobStatus, JobSummary, JobView
from app.services.ingestion.job_monitoring_repository import MonitoringFailure, ERRORS


def job_monitoring_router(admin_dependency, service):
    router = APIRouter(prefix="/admin/ingestion/jobs", tags=["Admin Ingestion Jobs"],
                       responses={code: {"model": JobMonitoringError} for code in (401,403,404,422,503)})

    def call(request, response, fn, *args, **kwargs):
        response.headers["Cache-Control"] = "no-store"
        try:
            return fn(*args, **kwargs)
        except MonitoringFailure as exc:
            status, detail = ERRORS[exc.code]
            rid = str(getattr(request.state, "http_request_id", None) or uuid4())
            return JSONResponse(status_code=status,
                                content={"error_code": exc.code, "detail": detail, "request_id": rid},
                                headers={"Cache-Control":"no-store", "X-Request-ID":rid})

    @router.get("", response_model=JobPage, summary="List ingestion jobs")
    def listing(request: Request, response: Response, admin=Depends(admin_dependency),
                status: JobStatus | None = None, document_id: UUID | None = None,
                version_id: UUID | None = None, source_id: UUID | None = None,
                lease_expired: Annotated[bool | None, Query(description="True selects running jobs with expired leases; false selects all other jobs")] = None,
                limit: Annotated[int, Query(ge=1,le=100)] = 50,
                offset: Annotated[int, Query(ge=0,le=100000)] = 0):
        return call(request,response,service.list,status=status,document_id=document_id,
                    version_id=version_id,source_id=source_id,lease_expired=lease_expired,
                    limit=limit,offset=offset)

    # Register static path before UUID path.
    @router.get("/summary", response_model=JobSummary, summary="Count ingestion jobs by status")
    def summary(request: Request, response: Response, admin=Depends(admin_dependency),
                source_id: UUID | None = None, document_id: UUID | None = None):
        return call(request,response,service.summary,source_id=source_id,document_id=document_id)

    @router.get("/{job_id}", response_model=JobView, summary="Get ingestion job details")
    def detail(job_id: UUID, request: Request, response: Response, admin=Depends(admin_dependency)):
        return call(request,response,service.get,job_id)

    return router
