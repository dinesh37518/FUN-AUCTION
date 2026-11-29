import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.db.session import get_db
from app.ingestion.completeness import build_auction_completeness_report
from app.models import (
    AuctionEvent,
    AuctionMode,
    AuctionModeFranchise,
    AuctionPlayerEntry,
    Franchise,
    Player,
    PlayerSeason,
    Season,
)
from app.models.enums import AUCTION_STATUSES, DATA_VERIFICATION_STATUSES, PLAYER_ROLES
from app.schemas import (
    AuctionCompletenessReportResponse,
    AuctionModeDetail,
    AuctionModeFranchiseRead,
    AuctionModeRead,
    FranchiseSummary,
    ModePlayerFiltersResponse,
    ModePlayerPoolItem,
    ModeYearCompleteness,
    PaginatedResponse,
)

router = APIRouter(tags=["modes"])


def _resolve_mode(db: Session, mode_identifier: str) -> AuctionMode:
    """Resolve an AuctionMode by code ('vintage'/'fiery') or UUID string."""
    normalized = mode_identifier.strip().lower()
    mode = db.scalar(select(AuctionMode).where(AuctionMode.code == normalized))
    if mode is not None:
        return mode

    try:
        parsed_uuid = uuid.UUID(mode_identifier)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Auction mode not found.",
        ) from exc

    mode = db.scalar(select(AuctionMode).where(AuctionMode.id == parsed_uuid))
    if mode is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Auction mode not found.",
        )
    return mode


def _build_mode_detail(db: Session, mode: AuctionMode) -> AuctionModeDetail:
    mode_franchises = db.scalars(
        select(AuctionModeFranchise)
        .options(joinedload(AuctionModeFranchise.franchise))
        .where(
            AuctionModeFranchise.mode_id == mode.id,
            AuctionModeFranchise.is_active.is_(True),
        )
        .order_by(AuctionModeFranchise.display_order.asc())
    ).all()

    seasons = db.scalars(
        select(Season)
        .where(Season.year >= mode.pool_start_year, Season.year <= mode.pool_end_year)
        .order_by(Season.year.asc())
    ).all()

    auction_counts = dict(
        db.execute(
            select(AuctionEvent.auction_year, func.count(AuctionPlayerEntry.id))
            .join(AuctionPlayerEntry, AuctionPlayerEntry.auction_event_id == AuctionEvent.id)
            .where(
                AuctionEvent.auction_year >= mode.pool_start_year,
                AuctionEvent.auction_year <= mode.pool_end_year,
            )
            .group_by(AuctionEvent.auction_year)
        ).all()
    )

    match_player_counts = dict(
        db.execute(
            select(Season.year, func.count(PlayerSeason.id))
            .join(PlayerSeason, PlayerSeason.season_id == Season.id)
            .where(Season.year >= mode.pool_start_year, Season.year <= mode.pool_end_year)
            .group_by(Season.year)
        ).all()
    )

    status_counts = dict(
        db.execute(
            select(AuctionPlayerEntry.source_status, func.count(AuctionPlayerEntry.id))
            .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
            .where(
                AuctionEvent.auction_year >= mode.pool_start_year,
                AuctionEvent.auction_year <= mode.pool_end_year,
            )
            .group_by(AuctionPlayerEntry.source_status)
        ).all()
    )

    completeness = [
        ModeYearCompleteness(
            year=s.year,
            edition_code=s.edition_code,
            season_status=s.status,
            data_status=s.data_status,
            auction_entries_count=int(auction_counts.get(s.year, 0)),
            match_players_count=int(match_player_counts.get(s.year, 0)),
        )
        for s in seasons
    ]

    total_entries = sum(int(v) for v in status_counts.values())
    return AuctionModeDetail(
        id=mode.id,
        code=mode.code,
        display_name=mode.display_name,
        description=mode.description,
        pool_start_year=mode.pool_start_year,
        pool_end_year=mode.pool_end_year,
        eligibility_rule=mode.eligibility_rule,
        includes_provisional_2027=mode.includes_provisional_2027,
        status=mode.status,
        franchise_count=len(mode_franchises),
        franchises=[AuctionModeFranchiseRead.model_validate(item) for item in mode_franchises],
        year_completeness=completeness,
        total_auction_entries=total_entries,
        verified_entries=int(status_counts.get("VERIFIED", 0)),
        partially_verified_entries=int(status_counts.get("PARTIALLY_VERIFIED", 0)),
        unverified_entries=int(status_counts.get("UNVERIFIED", 0)),
    )


@router.get("/modes", response_model=PaginatedResponse[AuctionModeRead])
def list_modes(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AuctionModeRead]:
    total = db.scalar(select(func.count(AuctionMode.id))) or 0
    modes = db.scalars(
        select(AuctionMode).order_by(AuctionMode.pool_start_year.asc()).limit(limit).offset(offset)
    ).all()

    counts = dict(
        db.execute(
            select(AuctionModeFranchise.mode_id, func.count(AuctionModeFranchise.id))
            .where(AuctionModeFranchise.is_active.is_(True))
            .group_by(AuctionModeFranchise.mode_id)
        ).all()
    )
    items = [
        AuctionModeRead(
            id=m.id,
            code=m.code,
            display_name=m.display_name,
            description=m.description,
            pool_start_year=m.pool_start_year,
            pool_end_year=m.pool_end_year,
            eligibility_rule=m.eligibility_rule,
            includes_provisional_2027=m.includes_provisional_2027,
            status=m.status,
            franchise_count=int(counts.get(m.id, 0)),
        )
        for m in modes
    ]
    return PaginatedResponse(items=items, total=total, limit=limit, offset=offset)


@router.get("/modes/vintage", response_model=AuctionModeDetail)
def get_vintage_mode(db: Session = Depends(get_db)) -> AuctionModeDetail:
    return _build_mode_detail(db, _resolve_mode(db, "vintage"))


@router.get("/modes/fiery", response_model=AuctionModeDetail)
def get_fiery_mode(db: Session = Depends(get_db)) -> AuctionModeDetail:
    return _build_mode_detail(db, _resolve_mode(db, "fiery"))


@router.get("/auction-completeness", response_model=AuctionCompletenessReportResponse)
def get_auction_completeness(
    db: Session = Depends(get_db),
) -> AuctionCompletenessReportResponse:
    """Return year-by-year (2008-2027) auction registration counts, status, and source licenses."""
    return build_auction_completeness_report(db)


@router.get("/modes/{mode_id}/franchises", response_model=PaginatedResponse[FranchiseSummary])
def list_mode_franchises(
    mode_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[FranchiseSummary]:
    mode = _resolve_mode(db, mode_id)
    total = (
        db.scalar(
            select(func.count(AuctionModeFranchise.id)).where(
                AuctionModeFranchise.mode_id == mode.id,
                AuctionModeFranchise.is_active.is_(True),
            )
        )
        or 0
    )
    links = db.scalars(
        select(AuctionModeFranchise)
        .options(joinedload(AuctionModeFranchise.franchise))
        .where(
            AuctionModeFranchise.mode_id == mode.id,
            AuctionModeFranchise.is_active.is_(True),
        )
        .order_by(AuctionModeFranchise.display_order.asc())
        .limit(limit)
        .offset(offset)
    ).all()
    return PaginatedResponse(
        items=[FranchiseSummary.model_validate(link.franchise) for link in links],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/modes/{mode_id}/players", response_model=PaginatedResponse[ModePlayerPoolItem])
def list_mode_players(
    mode_id: str,
    player_name: str | None = Query(default=None, min_length=1, max_length=100),
    search: str | None = Query(default=None, min_length=1, max_length=100),
    nationality: str | None = Query(default=None, min_length=2, max_length=8),
    role: str | None = Query(default=None),
    auction_year: int | None = Query(default=None, ge=2008, le=2100),
    auction_status: str | None = Query(default=None),
    min_base_price_inr: int | None = Query(default=None, ge=0),
    max_base_price_inr: int | None = Query(default=None, ge=0),
    winning_franchise_id: uuid.UUID | None = Query(default=None),
    winning_franchise_code: str | None = Query(default=None),
    source_status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ModePlayerPoolItem]:
    mode = _resolve_mode(db, mode_id)

    normalized_role: str | None = None
    if role is not None:
        normalized_role = role.strip().lower()
        if normalized_role not in PLAYER_ROLES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid role filter. Expected one of: {', '.join(PLAYER_ROLES)}.",
            )

    normalized_status: str | None = None
    if auction_status is not None:
        normalized_status = auction_status.strip().upper()
        if normalized_status not in AUCTION_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid auction_status. Expected one of: {', '.join(AUCTION_STATUSES)}.",
            )

    normalized_source_status: str | None = None
    if source_status is not None:
        normalized_source_status = source_status.strip().upper()
        if normalized_source_status not in DATA_VERIFICATION_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    "Invalid source_status. Expected one of: "
                    f"{', '.join(DATA_VERIFICATION_STATUSES)}."
                ),
            )

    if (
        min_base_price_inr is not None
        and max_base_price_inr is not None
        and min_base_price_inr > max_base_price_inr
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="min_base_price_inr cannot exceed max_base_price_inr.",
        )

    stmt = (
        select(AuctionPlayerEntry)
        .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
        .join(Player, Player.id == AuctionPlayerEntry.player_id)
        .outerjoin(PlayerSeason, PlayerSeason.id == AuctionPlayerEntry.player_season_id)
        .options(
            joinedload(AuctionPlayerEntry.auction_event),
            joinedload(AuctionPlayerEntry.player),
            joinedload(AuctionPlayerEntry.player_season),
            joinedload(AuctionPlayerEntry.winning_franchise),
            joinedload(AuctionPlayerEntry.source),
        )
        .where(
            AuctionEvent.auction_year >= mode.pool_start_year,
            AuctionEvent.auction_year <= mode.pool_end_year,
        )
    )
    count_stmt = (
        select(func.count(AuctionPlayerEntry.id))
        .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
        .join(Player, Player.id == AuctionPlayerEntry.player_id)
        .outerjoin(PlayerSeason, PlayerSeason.id == AuctionPlayerEntry.player_season_id)
        .where(
            AuctionEvent.auction_year >= mode.pool_start_year,
            AuctionEvent.auction_year <= mode.pool_end_year,
        )
    )

    name_query = player_name or search
    if name_query is not None:
        pattern = f"%{name_query.strip()}%"
        cond = or_(Player.full_name.ilike(pattern), Player.display_name.ilike(pattern))
        stmt = stmt.where(cond)
        count_stmt = count_stmt.where(cond)

    if nationality is not None:
        nat_upper = nationality.strip().upper()
        stmt = stmt.where(Player.nationality_code == nat_upper)
        count_stmt = count_stmt.where(Player.nationality_code == nat_upper)

    if normalized_role is not None:
        role_cond = or_(
            PlayerSeason.role == normalized_role,
            func.lower(AuctionPlayerEntry.player_category) == normalized_role,
        )
        stmt = stmt.where(role_cond)
        count_stmt = count_stmt.where(role_cond)

    if auction_year is not None:
        stmt = stmt.where(AuctionEvent.auction_year == auction_year)
        count_stmt = count_stmt.where(AuctionEvent.auction_year == auction_year)

    if normalized_status is not None:
        stmt = stmt.where(AuctionPlayerEntry.auction_status == normalized_status)
        count_stmt = count_stmt.where(AuctionPlayerEntry.auction_status == normalized_status)

    if min_base_price_inr is not None:
        stmt = stmt.where(AuctionPlayerEntry.base_price_inr >= min_base_price_inr)
        count_stmt = count_stmt.where(AuctionPlayerEntry.base_price_inr >= min_base_price_inr)

    if max_base_price_inr is not None:
        stmt = stmt.where(AuctionPlayerEntry.base_price_inr <= max_base_price_inr)
        count_stmt = count_stmt.where(AuctionPlayerEntry.base_price_inr <= max_base_price_inr)

    if winning_franchise_id is not None:
        stmt = stmt.where(AuctionPlayerEntry.winning_franchise_id == winning_franchise_id)
        count_stmt = count_stmt.where(
            AuctionPlayerEntry.winning_franchise_id == winning_franchise_id
        )

    if winning_franchise_code is not None:
        code_upper = winning_franchise_code.strip().upper()
        stmt = stmt.join(
            Franchise, Franchise.id == AuctionPlayerEntry.winning_franchise_id
        ).where(Franchise.code == code_upper)
        count_stmt = count_stmt.join(
            Franchise, Franchise.id == AuctionPlayerEntry.winning_franchise_id
        ).where(Franchise.code == code_upper)

    if normalized_source_status is not None:
        stmt = stmt.where(AuctionPlayerEntry.source_status == normalized_source_status)
        count_stmt = count_stmt.where(AuctionPlayerEntry.source_status == normalized_source_status)

    total = db.scalar(count_stmt) or 0
    entries = db.scalars(
        stmt.order_by(
            AuctionEvent.auction_year.desc(),
            AuctionPlayerEntry.final_price_inr.desc().nulls_last(),
            Player.full_name.asc(),
        )
        .limit(limit)
        .offset(offset)
    ).all()

    items = [
        ModePlayerPoolItem(
            entry_id=e.id,
            auction_event_id=e.auction_event_id,
            auction_year=e.auction_event.auction_year,
            event_name=e.auction_event.event_name,
            event_type=e.auction_event.event_type,
            player=e.player,
            role=(
                e.player_season.role
                if e.player_season and e.player_season.role != "unknown"
                else e.player_category
            ),
            auction_status=e.auction_status,
            base_price_inr=e.base_price_inr,
            final_price_inr=e.final_price_inr,
            transaction_type=e.transaction_type,
            original_currency=e.original_currency,
            original_price_unit=e.original_price_unit,
            original_base_price=e.original_base_price,
            original_final_price=e.original_final_price,
            historical_winning_franchise=(
                FranchiseSummary.model_validate(e.winning_franchise)
                if e.winning_franchise
                else None
            ),
            source_status=e.source_status,
            source_name=e.source.source_name if e.source else None,
        )
        for e in entries
    ]
    return PaginatedResponse(items=items, total=total, limit=limit, offset=offset)


@router.get("/modes/{mode_id}/players/filters", response_model=ModePlayerFiltersResponse)
def get_mode_player_filters(
    mode_id: str,
    db: Session = Depends(get_db),
) -> ModePlayerFiltersResponse:
    mode = _resolve_mode(db, mode_id)
    configured_years = list(range(mode.pool_start_year, mode.pool_end_year + 1))

    year_rows = db.scalars(
        select(AuctionEvent.auction_year)
        .join(AuctionPlayerEntry, AuctionPlayerEntry.auction_event_id == AuctionEvent.id)
        .where(
            AuctionEvent.auction_year >= mode.pool_start_year,
            AuctionEvent.auction_year <= mode.pool_end_year,
        )
        .distinct()
        .order_by(AuctionEvent.auction_year.asc())
    ).all()
    available_years = [int(y) for y in year_rows]
    missing_years = [y for y in configured_years if y not in available_years]

    statuses = db.scalars(
        select(AuctionPlayerEntry.auction_status)
        .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
        .where(
            AuctionEvent.auction_year >= mode.pool_start_year,
            AuctionEvent.auction_year <= mode.pool_end_year,
        )
        .distinct()
        .order_by(AuctionPlayerEntry.auction_status.asc())
    ).all()

    nationalities = db.scalars(
        select(Player.nationality_code)
        .join(AuctionPlayerEntry, AuctionPlayerEntry.player_id == Player.id)
        .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
        .where(
            AuctionEvent.auction_year >= mode.pool_start_year,
            AuctionEvent.auction_year <= mode.pool_end_year,
            Player.nationality_code.is_not(None),
        )
        .distinct()
        .order_by(Player.nationality_code.asc())
    ).all()

    roles_from_categories = db.scalars(
        select(AuctionPlayerEntry.player_category)
        .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
        .where(
            AuctionEvent.auction_year >= mode.pool_start_year,
            AuctionEvent.auction_year <= mode.pool_end_year,
            AuctionPlayerEntry.player_category.is_not(None),
        )
        .distinct()
    ).all()
    roles_from_seasons = db.scalars(
        select(PlayerSeason.role)
        .join(AuctionPlayerEntry, AuctionPlayerEntry.player_season_id == PlayerSeason.id)
        .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
        .where(
            AuctionEvent.auction_year >= mode.pool_start_year,
            AuctionEvent.auction_year <= mode.pool_end_year,
            PlayerSeason.role != "unknown",
        )
        .distinct()
    ).all()
    roles = sorted({r.lower() for r in [*roles_from_categories, *roles_from_seasons] if r})

    winning_franchises = db.scalars(
        select(Franchise)
        .join(AuctionPlayerEntry, AuctionPlayerEntry.winning_franchise_id == Franchise.id)
        .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
        .where(
            AuctionEvent.auction_year >= mode.pool_start_year,
            AuctionEvent.auction_year <= mode.pool_end_year,
        )
        .distinct()
        .order_by(Franchise.code.asc())
    ).all()

    min_price, max_price = db.execute(
        select(
            func.min(AuctionPlayerEntry.base_price_inr),
            func.max(AuctionPlayerEntry.base_price_inr),
        )
        .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
        .where(
            AuctionEvent.auction_year >= mode.pool_start_year,
            AuctionEvent.auction_year <= mode.pool_end_year,
        )
    ).one()

    status_counts = dict(
        db.execute(
            select(AuctionPlayerEntry.source_status, func.count(AuctionPlayerEntry.id))
            .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
            .where(
                AuctionEvent.auction_year >= mode.pool_start_year,
                AuctionEvent.auction_year <= mode.pool_end_year,
            )
            .group_by(AuctionPlayerEntry.source_status)
        ).all()
    )
    total_entries = sum(int(v) for v in status_counts.values())

    return ModePlayerFiltersResponse(
        mode_code=mode.code,
        pool_start_year=mode.pool_start_year,
        pool_end_year=mode.pool_end_year,
        configured_years=configured_years,
        available_auction_years=available_years,
        auction_statuses=list(statuses),
        nationalities=[n for n in nationalities if n],
        roles=roles,
        historical_winning_franchises=[
            FranchiseSummary.model_validate(f) for f in winning_franchises
        ],
        min_base_price_inr=int(min_price) if min_price is not None else None,
        max_base_price_inr=int(max_price) if max_price is not None else None,
        total_entries=total_entries,
        verified_entries=int(status_counts.get("VERIFIED", 0)),
        partially_verified_entries=int(status_counts.get("PARTIALLY_VERIFIED", 0)),
        unverified_entries=int(status_counts.get("UNVERIFIED", 0)),
        missing_years=missing_years,
        has_provisional_2027=mode.includes_provisional_2027,
    )
