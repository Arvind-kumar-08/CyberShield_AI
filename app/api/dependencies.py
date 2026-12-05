from typing import Annotated

from fastapi import Depends
from sqlmodel import Session
from redis import Redis

from app.db.database import get_session
from app.db.redis import get_redis


SessionDep = Annotated[
    Session,
    Depends(get_session),
]


RedisDep = Annotated[
    Redis,
    Depends(get_redis),
]