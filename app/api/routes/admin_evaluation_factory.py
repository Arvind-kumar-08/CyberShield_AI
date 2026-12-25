"""Authenticated evaluation dashboard read APIs."""
from typing import Annotated
from uuid import UUID,uuid4
from fastapi import APIRouter, Depends, Query, Request, Response
from starlette.responses import JSONResponse
from app.schemas.admin_evaluation import JobPage,JobSummary,JobView,ReportView,Status,Error
from app.services.evaluation.admin_repository import ERRORS,EvaluationReadError

Profile=Annotated[str,Query(min_length=1,max_length=64,pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]

def evaluation_router(admin_dependency,service):
    router=APIRouter(prefix="/admin/evaluation/jobs",tags=["Admin Evaluation"],
                     responses={c:{"model":Error} for c in (401,403,404,409,422,503)})
    def call(request,response,fn,*args,**kwargs):
        response.headers["Cache-Control"]="no-store"
        try: return fn(*args,**kwargs)
        except EvaluationReadError as exc:
            code,detail=ERRORS[exc.code]
            rid=str(getattr(request.state,"http_request_id",None) or uuid4())
            return JSONResponse(status_code=code,content={"error_code":exc.code,"detail":detail,"request_id":rid},
                                headers={"Cache-Control":"no-store","X-Request-ID":rid})

    @router.get("",response_model=JobPage,summary="List evaluation jobs and target quality summaries")
    def listing(request:Request,response:Response,admin=Depends(admin_dependency),status:Status|None=None,
                document_id:UUID|None=None,version_id:UUID|None=None,source_id:UUID|None=None,
                profile:Profile|None=None,lease_expired:bool|None=None,
                limit:Annotated[int,Query(ge=1,le=100)]=50,offset:Annotated[int,Query(ge=0,le=100000)]=0):
        return call(request,response,service.list,status=status,document_id=document_id,version_id=version_id,
                    source_id=source_id,profile=profile,lease_expired=lease_expired,limit=limit,offset=offset)

    @router.get("/summary",response_model=JobSummary,summary="Count evaluation jobs by status")
    def summary(request:Request,response:Response,admin=Depends(admin_dependency),document_id:UUID|None=None,
                version_id:UUID|None=None,source_id:UUID|None=None,profile:Profile|None=None):
        return call(request,response,service.summary,document_id=document_id,version_id=version_id,
                    source_id=source_id,profile=profile)

    @router.get("/{job_id}",response_model=JobView,summary="Get evaluation job metadata and summary")
    def detail(job_id:UUID,request:Request,response:Response,admin=Depends(admin_dependency)):
        return call(request,response,service.get,job_id)

    @router.get("/{job_id}/report",response_model=ReportView,summary="Get verified target and regression report")
    def report(job_id:UUID,request:Request,response:Response,admin=Depends(admin_dependency)):
        return call(request,response,service.report,job_id)

    return router
