from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.session import check_database_connection, get_db
from app.schemas import DatabaseHealthRead

router = APIRouter(tags=["health"])


@router.get("/health/db", response_model=DatabaseHealthRead)
def database_health(db: Session = Depends(get_db)) -> DatabaseHealthRead:
    """Verify PostgreSQL database connectivity without exposing credentials."""
    try:
        if check_database_connection(db):
            return DatabaseHealthRead(status="ok", database="connected")
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection unavailable.",
        ) from exc

    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Database health check failed.",
    )
