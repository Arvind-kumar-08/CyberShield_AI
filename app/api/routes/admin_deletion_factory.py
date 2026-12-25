from uuid import UUID,uuid4
from fastapi import APIRouter,Depends,Request,Response
from starlette.responses import JSONResponse
from app.schemas.admin_deletion import DeleteResult,DeleteError
from app.services.knowledge_base.deletion_repository import DeleteFailure,ERRORS

def deletion_router(admin_dependency,service):
    router=APIRouter(prefix="/admin",responses={code:{"model":DeleteError} for code in (401,403,404,409,422,503)})
    def execute(request,response,kind,resource_id,admin):
        response.headers["Cache-Control"]="no-store"
        try:
            return service.delete(kind,resource_id,admin.id,getattr(request.app.state,"rag_scope",None))
        except DeleteFailure as exc:
            status,detail=ERRORS[exc.code]
            rid=str(getattr(request.state,"http_request_id",None) or uuid4())
            return JSONResponse(status_code=status,content={"error_code":exc.code,"detail":detail,"request_id":rid},
                                headers={"Cache-Control":"no-store","X-Request-ID":rid})

    @router.delete("/documents/{document_id}",response_model=DeleteResult,tags=["Admin Documents"])
    def document(document_id:UUID,request:Request,response:Response,admin=Depends(admin_dependency)):
        return execute(request,response,"document",document_id,admin)

    @router.delete("/sources/{source_id}",response_model=DeleteResult,tags=["Admin Knowledge Sources"])
    def source(source_id:UUID,request:Request,response:Response,admin=Depends(admin_dependency)):
        return execute(request,response,"source",source_id,admin)
    return router
