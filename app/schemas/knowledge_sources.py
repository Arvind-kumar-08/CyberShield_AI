"""Admin source contracts; website URLs are metadata, never fetched."""
from datetime import datetime
from uuid import UUID
from urllib.parse import urlsplit
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

def clean_name(value):
    if value is None: return value
    if any(ord(c)<32 or ord(c)==127 for c in value): raise ValueError('Invalid source name')
    return value

def clean_url(value):
    if value is None: return value
    if any(c.isspace() or ord(c)<32 or ord(c)==127 for c in value) or '\\' in value:
        raise ValueError('Invalid website URL')
    parts=urlsplit(value)
    if parts.scheme not in ('http','https') or not parts.hostname or parts.username is not None or parts.password is not None or parts.fragment:
        raise ValueError('Expected HTTP(S) website URL without credentials or fragment')
    _=parts.port
    return value

def clean_description(value):
    if value is not None and any((ord(c)<32 and c not in '\n\r\t') or ord(c)==127 for c in value):
        raise ValueError('Invalid description')
    return value or None


class SourceCreate(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    name: str=Field(min_length=1,max_length=150)
    website_url: str=Field(min_length=1,max_length=2048)
    description: str | None=Field(default=None,max_length=2000)
    is_active: StrictBool=True

    _name=field_validator('name')(clean_name)
    _url=field_validator('website_url')(clean_url)
    _description=field_validator('description')(clean_description)


class SourcePatch(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    name: str | None=Field(default=None,min_length=1,max_length=150)
    website_url: str | None=Field(default=None,min_length=1,max_length=2048)
    description: str | None=Field(default=None,max_length=2000)
    is_active: StrictBool | None=None

    _name=field_validator('name')(clean_name)
    _url=field_validator('website_url')(clean_url)
    _description=field_validator('description')(clean_description)

    @model_validator(mode='after')
    def validate_patch(self):
        if not self.model_fields_set: raise ValueError('Expected at least one field')
        for field in ('name','website_url','is_active'):
            if field in self.model_fields_set and getattr(self,field) is None:
                raise ValueError(f'{field} cannot be null')
        return self


class SourceView(BaseModel):
    id: UUID
    name: str
    website_url: str
    description: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime
    document_count: int=Field(ge=0)
    active_document_count: int=Field(ge=0)


class SourcePage(BaseModel):
    items: list[SourceView]
    total: int=Field(ge=0)
    limit: int
    offset: int
