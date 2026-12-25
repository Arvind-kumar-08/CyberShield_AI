from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, Request, Response
from starlette.responses import JSONResponse
from app.schemas.admin_ingestion_actions import ApproveRequest, RetryRequest, ReviewView, ActionView
from app.schemas.admin_ingestion_jobs import JobMonitoringError
from app.services.ingestion.job_actions import ActionFailure, ERRORS, WorkerStateError
import logging

logger = logging.getLogger(__name__)

def actions_router(admin_dependency, service):
    router = APIRouter(prefix="/admin/ingestion/jobs",tags=["Admin Ingestion Jobs"],
        responses={code:{"model":JobMonitoringError} for code in (401,403,404,409,422,503)})

    def call(request,response,fn,*args):
        response.headers["Cache-Control"] = "no-store"
        try:
            return fn(*args)
        except ActionFailure as exc:
            code = exc.code
        except WorkerStateError:
            code = "job_state_changed"
        except Exception as exc:
            logger.error("ingestion_admin_action_failed error_type=%s",type(exc).__name__)
            code = "ingestion_unavailable"
        status, detail = ERRORS[code]
        rid = str(getattr(request.state,"http_request_id",None) or uuid4())
        return JSONResponse(status_code=status,content={"error_code":code,"detail":detail,"request_id":rid},
                            headers={"Cache-Control":"no-store","X-Request-ID":rid})

    @router.get("/{job_id}/review",response_model=ReviewView)
    def review(job_id:UUID,request:Request,response:Response,admin=Depends(admin_dependency)):
        return call(request,response,service.review,job_id)

    @router.get("/{job_id}/review/source",response_class=Response,
                responses={200:{"content":{"application/pdf":{}},"description":"Verified original PDF"}})
    def source(job_id:UUID,request:Request,response:Response,admin=Depends(admin_dependency)):
        def download():
            return Response(service.source(job_id),media_type="application/pdf",headers={
                "Cache-Control":"no-store","Content-Disposition":'attachment; filename="review-source.pdf"',
                "X-Content-Type-Options":"nosniff"})
        return call(request,response,download)

    @router.post("/{job_id}/approve",response_model=ActionView,status_code=202)
    def approve(job_id:UUID,payload:ApproveRequest,request:Request,response:Response,admin=Depends(admin_dependency)):
        return call(request,response,service.mutate,job_id,payload,admin.id,"approve")

    @router.post("/{job_id}/retry",response_model=ActionView,status_code=202)
    def retry(job_id:UUID,payload:RetryRequest,request:Request,response:Response,admin=Depends(admin_dependency)):
        return call(request,response,service.mutate,job_id,payload,admin.id,"retry")
    return router
