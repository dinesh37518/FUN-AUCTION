import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.db.session import get_db
from app.models import Era, Franchise, RuleProfile, Season, SeasonFranchise
from app.schemas import (
    EraRead,
    FranchiseRead,
    PaginatedResponse,
    RuleProfileRead,
    SeasonDetail,
    SeasonFranchiseRead,
    SeasonRead,
    SeasonRulesResponse,
)

router = APIRouter(tags=["seasons-and-franchises"])


@router.get("/eras", response_model=PaginatedResponse[EraRead])
def list_eras(
    era_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[EraRead]:
    stmt = select(Era)
    count_stmt = select(func.count(Era.id))
    if era_status is not None:
        stmt = stmt.where(Era.status == era_status)
        count_stmt = count_stmt.where(Era.status == era_status)

    total = db.scalar(count_stmt) or 0
    items = db.scalars(stmt.order_by(Era.code.asc()).limit(limit).offset(offset)).all()
    return PaginatedResponse(
        items=[EraRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/seasons", response_model=PaginatedResponse[SeasonRead])
def list_seasons(
    era_code: str | None = Query(default=None),
    season_status: str | None = Query(default=None, alias="status"),
    year: int | None = Query(default=None, ge=2008, le=2100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[SeasonRead]:
    stmt = select(Season)
    count_stmt = select(func.count(Season.id))

    if era_code is not None:
        stmt = stmt.join(Era, Season.era_id == Era.id).where(Era.code == era_code)
        count_stmt = count_stmt.join(Era, Season.era_id == Era.id).where(Era.code == era_code)
    if season_status is not None:
        stmt = stmt.where(Season.status == season_status)
        count_stmt = count_stmt.where(Season.status == season_status)
    if year is not None:
        stmt = stmt.where(Season.year == year)
        count_stmt = count_stmt.where(Season.year == year)

    total = db.scalar(count_stmt) or 0
    items = db.scalars(
        stmt.order_by(Season.year.asc(), Season.edition_code.asc()).limit(limit).offset(offset)
    ).all()
    return PaginatedResponse(
        items=[SeasonRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/seasons/{season_id}", response_model=SeasonDetail)
def get_season(season_id: uuid.UUID, db: Session = Depends(get_db)) -> SeasonDetail:
    season = db.scalar(
        select(Season).options(joinedload(Season.era)).where(Season.id == season_id)
    )
    if season is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Season not found.")

    franchise_count = (
        db.scalar(
            select(func.count(SeasonFranchise.id)).where(SeasonFranchise.season_id == season.id)
        )
        or 0
    )
    return SeasonDetail(
        id=season.id,
        era_id=season.era_id,
        year=season.year,
        edition_code=season.edition_code,
        display_name=season.display_name,
        status=season.status,
        data_status=season.data_status,
        created_at=season.created_at,
        updated_at=season.updated_at,
        era=EraRead.model_validate(season.era),
        franchise_count=franchise_count,
    )


@router.get("/franchises", response_model=PaginatedResponse[FranchiseRead])
def list_franchises(
    is_custom: bool | None = Query(default=None),
    franchise_status: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[FranchiseRead]:
    stmt = select(Franchise)
    count_stmt = select(func.count(Franchise.id))

    if is_custom is not None:
        stmt = stmt.where(Franchise.is_custom == is_custom)
        count_stmt = count_stmt.where(Franchise.is_custom == is_custom)
    if franchise_status is not None:
        stmt = stmt.where(Franchise.status == franchise_status)
        count_stmt = count_stmt.where(Franchise.status == franchise_status)

    total = db.scalar(count_stmt) or 0
    items = db.scalars(stmt.order_by(Franchise.code.asc()).limit(limit).offset(offset)).all()
    return PaginatedResponse(
        items=[FranchiseRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/seasons/{season_id}/franchises",
    response_model=PaginatedResponse[SeasonFranchiseRead],
)
def list_season_franchises(
    season_id: uuid.UUID,
    participation_type: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[SeasonFranchiseRead]:
    season_exists = db.scalar(select(Season.id).where(Season.id == season_id))
    if season_exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Season not found.")

    stmt = (
        select(SeasonFranchise)
        .options(joinedload(SeasonFranchise.franchise))
        .where(SeasonFranchise.season_id == season_id)
    )
    count_stmt = select(func.count(SeasonFranchise.id)).where(
        SeasonFranchise.season_id == season_id
    )
    if participation_type is not None:
        stmt = stmt.where(SeasonFranchise.participation_type == participation_type)
        count_stmt = count_stmt.where(SeasonFranchise.participation_type == participation_type)

    total = db.scalar(count_stmt) or 0
    items = db.scalars(
        stmt.order_by(SeasonFranchise.display_order.asc()).limit(limit).offset(offset)
    ).all()
    return PaginatedResponse(
        items=[SeasonFranchiseRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/rules/{season_id}", response_model=SeasonRulesResponse)
def get_season_rules(
    season_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> SeasonRulesResponse:
    season = db.scalar(select(Season).where(Season.id == season_id))
    if season is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Season not found.")

    profiles = db.scalars(
        select(RuleProfile)
        .options(joinedload(RuleProfile.retention_slabs))
        .where(RuleProfile.season_id == season.id)
        .order_by(RuleProfile.version.desc())
    ).unique().all()

    note = (
        "No verified rule profile published for this season yet."
        if not profiles
        else None
    )
    return SeasonRulesResponse(
        season_id=season.id,
        edition_code=season.edition_code,
        season_status=season.status,
        rule_profiles=[RuleProfileRead.model_validate(profile) for profile in profiles],
        note=note,
    )
