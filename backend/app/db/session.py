from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings


def create_db_engine(database_url: str | None = None) -> Engine:
    """Create a pooled SQLAlchemy engine using the configured database URL."""
    settings = get_settings()
    url = database_url or settings.database_url
    if not url:
        raise RuntimeError("DATABASE_URL environment variable is not configured.")

    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=settings.db_pool_recycle,
        echo=settings.db_echo,
    )


@lru_cache
def get_engine() -> Engine:
    """Return the cached application SQLAlchemy engine."""
    return create_db_engine()


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    """Return the cached SQLAlchemy session factory."""
    return sessionmaker(
        bind=get_engine(),
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )


def get_db() -> Generator[Session, None, None]:
    """Yield a scoped database session and ensure proper cleanup."""
    session = get_session_factory()()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def check_database_connection(db: Session | None = None) -> bool:
    """Verify PostgreSQL connectivity with a lightweight SELECT 1 query."""
    if db is not None:
        result = db.execute(text("SELECT 1")).scalar()
        return result == 1

    with get_engine().connect() as connection:
        result = connection.execute(text("SELECT 1")).scalar()
        return result == 1
