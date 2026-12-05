from collections.abc import Generator

from sqlmodel import Session, create_engine

from app.core.config import settings


# Database engine and connection pool
engine = create_engine(
    settings.DATABASE_URL,
    pool_size=settings.DB_POOL_SIZE,
    max_overflow=settings.DB_MAX_OVERFLOW,
    pool_timeout=settings.DB_POOL_TIMEOUT,
    pool_recycle=settings.DB_POOL_RECYCLE,
    pool_pre_ping=settings.DB_POOL_PRE_PING,
    echo=False,
)


# Database session dependency
def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        try:
            yield session

        except Exception:
            session.rollback()
            raise