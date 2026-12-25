from pydantic import BaseModel,Field
from typing import Literal

class DeleteResult(BaseModel):
    message:str
    deleted:Literal[True]=True
    cleanup_pending:int=Field(default=0,ge=0)

class DeleteError(BaseModel):
    error_code:str
    detail:str
    request_id:str
