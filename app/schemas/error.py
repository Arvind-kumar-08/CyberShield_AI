"""Stable, intentionally small public API error contract. """
from pydantic import BaseModel,ConfigDict,Field

class ErrorResponse(BaseModel):
    model_config=ConfigDict(extra='forbid')

    error_code:str =Field(min_length=1)
    detail:str=Field(min_length=1)
    request_id:str=Field(min_length=1,description="HTTP correlation ID")