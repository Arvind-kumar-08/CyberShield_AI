"""Admin-only multipart upload. Authenticate before consuming the request body."""
from threading import BoundedSemaphore
from fastapi import APIRouter, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect
from python_multipart.exceptions import MultipartParseError

from app.api.auth_dependencies import AdminUserDep
from uuid import uuid4
from fastapi.responses import JSONResponse
from app.services.ingestion.upload_errors import ERRORS
from app.schemas.document_upload import UploadAccepted, UploadMetadata
from app.schemas.error import ErrorResponse
from app.services.ingestion.upload_config import UploadConfig
from app.services.ingestion.upload_errors import UploadFailure
from app.services.ingestion.upload_service import queue_upload

def upload_error(request, code, headers=None):
    status_code, detail = ERRORS[code]
    request_id = getattr(
        request.state, "http_request_id", None
    ) or str(uuid4())

    return JSONResponse(
        status_code=status_code,
        content={
            "error_code": code,
            "detail": detail,
            "request_id": request_id,
        },
        headers={
            "Cache-Control": "no-store",
            "X-Request-ID": request_id,
            **(headers or {}),
        },
    )


router = APIRouter(prefix='/admin/documents', tags=['Admin Documents'])
_slots = BoundedSemaphore(2)
_FIELDS = {'source_id','title','source_url','language','jurisdiction','publication_date'}


def configuration():
    try:
        return UploadConfig()
    except ValidationError:
        raise UploadFailure('ingestion_upload_unavailable') from None


async def parse_and_queue(request: Request, admin_id, cfg):
    if request.headers.get('content-type','').split(';',1)[0].strip().lower() != 'multipart/form-data':
        raise UploadFailure('invalid_upload_form')
    limit = cfg.max_bytes + 64 * 1024
    length = request.headers.get('content-length')
    if length is not None:
        if not length.isdecimal():
            raise UploadFailure('invalid_upload_form')
        if int(length) > limit:
            raise UploadFailure('upload_too_large')
    too_large = False
    async def bounded_stream():
        nonlocal too_large
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                too_large = True
                raise MultiPartException('Upload too large')
            yield chunk
    try:
        form = await MultiPartParser(request.headers, bounded_stream(), max_files=1,
                                     max_fields=6, max_part_size=8192).parse()
    except (MultiPartException, MultipartParseError, ClientDisconnect):
        raise UploadFailure('upload_too_large' if too_large else 'invalid_upload_form') from None
    try:
        items = form.multi_items()
        if len({k for k,v in items}) != len(items) or any(k not in _FIELDS | {'file'} for k,v in items):
            raise UploadFailure('invalid_upload_form')
        file = form.get('file')
        if not isinstance(file, UploadFile):
            raise UploadFailure('invalid_upload_form')
        if file.size is not None and file.size > cfg.max_bytes:
            raise UploadFailure('upload_too_large')
        values = {k:v for k,v in items if k != 'file'}
        if not all(isinstance(v,str) for v in values.values()):
            raise UploadFailure('invalid_upload_form')
        if values.get('publication_date') == '':
            values.pop('publication_date')
        try:
            meta = UploadMetadata.model_validate(values)
        except ValidationError:
            raise UploadFailure('invalid_upload_form') from None
        return await run_in_threadpool(queue_upload, meta, file.file, file.filename or '', file.content_type or '', admin_id, cfg)
    finally:
        await form.close()


@router.post('/upload', status_code=202, response_model=UploadAccepted,
    responses={code:{'model':ErrorResponse} for code in (401,403,404,409,413,415,422,503)},
    openapi_extra={'requestBody':{'required':True,'content':{'multipart/form-data':{'schema':{
        'type':'object','required':['file','source_id','title','source_url'],'properties':{
        'file':{'type':'string','format':'binary'}, 'source_id':{'type':'string','format':'uuid'},
        'title':{'type':'string'}, 'source_url':{'type':'string'},
        'language':{'type':'string','default':'en'}, 'jurisdiction':{'type':'string','default':'IN'},
        'publication_date':{'type':'string','format':'date'}}}}}}})
async def upload_document(request: Request, admin: AdminUserDep) -> UploadAccepted:
    if not _slots.acquire(blocking=False):
        return upload_error(request, 'ingestion_upload_busy', headers={'Retry-After':'5'})
    try:
        return await parse_and_queue(request, admin.id, configuration())
    except UploadFailure as exc:
        return upload_error(request, exc.code)
    except OSError:
        return upload_error(request, 'ingestion_upload_unavailable')
    finally:
        _slots.release()
