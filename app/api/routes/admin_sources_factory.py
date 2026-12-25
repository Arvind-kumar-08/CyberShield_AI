"""Factory permits route/authorization tests without a live database."""
import logging
from typing import Annotated
from uuid import UUID,uuid4

from fastapi import APIRouter,Depends,Query,Request,Response
from starlette.responses import JSONResponse
from app.schemas.knowledge_sources import SourceCreate,SourcePatch,SourceView,SourcePage
from app.services.knowledge_base.source_repository import ERRORS,SourceFailure

logger=logging.getLogger(__name__)

def problem(request,code):
    status,detail=ERRORS[code]
    rid=str(getattr(request.state,'http_request_id',None) or uuid4())
    return JSONResponse(status_code=status,content={'error_code':code,'detail':detail,'request_id':rid},
        headers={'Cache-Control':'no-store','X-Request-ID':rid})

def source_router(admin_dependency,service):
    router=APIRouter(prefix='/admin/sources',tags=['Admin Knowledge Sources'])
    def call(request,response,fn,*args,**kwargs):
        response.headers['Cache-Control']='no-store'
        try: return fn(*args,**kwargs)
        except SourceFailure as exc: return problem(request,exc.code)

    @router.get('',response_model=SourcePage)
    def listing(request:Request,response:Response,admin=Depends(admin_dependency),
                search:Annotated[str|None,Query(max_length=150)]=None,
                is_active:bool|None=None,limit:Annotated[int,Query(ge=1,le=100)]=50,
                offset:Annotated[int,Query(ge=0,le=100000)]=0):
        return call(request,response,service.list,search=search.strip() if search else None,
                    is_active=is_active,limit=limit,offset=offset)

    @router.get('/{source_id}',response_model=SourceView)
    def detail(source_id:UUID,request:Request,response:Response,admin=Depends(admin_dependency)):
        return call(request,response,service.get,source_id)

    @router.post('',response_model=SourceView,status_code=201)
    def create(payload:SourceCreate,request:Request,response:Response,admin=Depends(admin_dependency)):
        result=call(request,response,service.create,payload)
        if not isinstance(result,Response):
            logger.info('admin_source_created admin_id=%s source_id=%s',admin.id,result['id'])
        return result

    @router.patch('/{source_id}',response_model=SourceView)
    def update(source_id:UUID,payload:SourcePatch,request:Request,response:Response,admin=Depends(admin_dependency)):
        result=call(request,response,service.patch,source_id,payload)
        if not isinstance(result,Response):
            logger.info('admin_source_updated admin_id=%s source_id=%s fields=%s',admin.id,source_id,
                        ','.join(sorted(payload.model_fields_set)))
        return result
    return router
