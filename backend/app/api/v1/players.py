import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.db.session import get_db
from app.models import (
    AuctionEvent,
    AuctionMode,
    AuctionPlayerEntry,
    Franchise,
    Player,
    PlayerMatchStatistics,
    PlayerSeason,
    PlayerSeasonStatistics,
    PlayerTeamHistory,
    Season,
)
from app.models.enums import PLAYER_ROLES
from app.schemas import (
    FranchiseSummary,
    PaginatedResponse,
    PlayerAuctionHistoryItem,
    PlayerAuctionHistoryResponse,
    PlayerDetail,
    PlayerMatchStatisticsRead,
    PlayerRead,
    PlayerSeasonRead,
    PlayerSeasonStatisticsRead,
    PlayerStatisticsResponse,
    PlayerTeamHistoryRead,
)

router = APIRouter(tags=["players"])


def _validate_role(role: str | None) -> str | None:
    if role is None:
        return None
    normalized = role.strip().lower()
    if normalized not in PLAYER_ROLES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid role filter. Expected one of: {', '.join(PLAYER_ROLES)}.",
        )
    return normalized


@router.get("/players", response_model=PaginatedResponse[PlayerRead])
def list_players(
    season_id: uuid.UUID | None = Query(default=None),
    season_year: int | None = Query(default=None, ge=2008, le=2100),
    franchise_id: uuid.UUID | None = Query(default=None),
    franchise_code: str | None = Query(default=None),
    role: str | None = Query(default=None),
    nationality_code: str | None = Query(default=None),
    search: str | None = Query(default=None, min_length=1, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[PlayerRead]:
    normalized_role = _validate_role(role)
    needs_season_join = any(
        value is not None
        for value in (season_id, season_year, franchise_id, franchise_code, normalized_role)
    )

    stmt = select(Player)
    count_stmt = select(func.count(func.distinct(Player.id)))

    if needs_season_join:
        stmt = stmt.join(PlayerSeason, PlayerSeason.player_id == Player.id)
        count_stmt = count_stmt.join(PlayerSeason, PlayerSeason.player_id == Player.id)

        if season_id is not None:
            stmt = stmt.where(PlayerSeason.season_id == season_id)
            count_stmt = count_stmt.where(PlayerSeason.season_id == season_id)
        if season_year is not None:
            stmt = stmt.join(Season, Season.id == PlayerSeason.season_id).where(
                Season.year == season_year
            )
            count_stmt = count_stmt.join(Season, Season.id == PlayerSeason.season_id).where(
                Season.year == season_year
            )
        if franchise_id is not None:
            stmt = stmt.where(PlayerSeason.season_team_id == franchise_id)
            count_stmt = count_stmt.where(PlayerSeason.season_team_id == franchise_id)
        if franchise_code is not None:
            code_upper = franchise_code.strip().upper()
            stmt = stmt.join(Franchise, Franchise.id == PlayerSeason.season_team_id).where(
                Franchise.code == code_upper
            )
            count_stmt = count_stmt.join(
                Franchise, Franchise.id == PlayerSeason.season_team_id
            ).where(Franchise.code == code_upper)
        if normalized_role is not None:
            stmt = stmt.where(PlayerSeason.role == normalized_role)
            count_stmt = count_stmt.where(PlayerSeason.role == normalized_role)
        stmt = stmt.distinct()

    if nationality_code is not None:
        nat_upper = nationality_code.strip().upper()
        stmt = stmt.where(Player.nationality_code == nat_upper)
        count_stmt = count_stmt.where(Player.nationality_code == nat_upper)

    if search is not None:
        pattern = f"%{search.strip()}%"
        search_filter = or_(Player.full_name.ilike(pattern), Player.display_name.ilike(pattern))
        stmt = stmt.where(search_filter)
        count_stmt = count_stmt.where(search_filter)

    total = db.scalar(count_stmt) or 0
    items = db.scalars(stmt.order_by(Player.full_name.asc()).limit(limit).offset(offset)).all()
    return PaginatedResponse(
        items=[PlayerRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/players/{player_id}", response_model=PlayerDetail)
def get_player(player_id: uuid.UUID, db: Session = Depends(get_db)) -> PlayerDetail:
    player = db.scalar(
        select(Player)
        .options(
            joinedload(Player.player_seasons).joinedload(PlayerSeason.season_team),
            joinedload(Player.player_seasons).joinedload(PlayerSeason.player),
        )
        .where(Player.id == player_id)
    )
    if player is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Player not found.")

    return PlayerDetail(
        id=player.id,
        full_name=player.full_name,
        display_name=player.display_name,
        date_of_birth=player.date_of_birth,
        nationality_code=player.nationality_code,
        primary_identity_reference=player.primary_identity_reference,
        created_at=player.created_at,
        updated_at=player.updated_at,
        seasons=[PlayerSeasonRead.model_validate(ps) for ps in player.player_seasons],
    )


@router.get("/seasons/{season_id}/players", response_model=PaginatedResponse[PlayerSeasonRead])
def list_season_players(
    season_id: uuid.UUID,
    franchise_id: uuid.UUID | None = Query(default=None),
    franchise_code: str | None = Query(default=None),
    role: str | None = Query(default=None),
    eligibility_status: str | None = Query(default=None),
    search: str | None = Query(default=None, min_length=1, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[PlayerSeasonRead]:
    season_exists = db.scalar(select(Season.id).where(Season.id == season_id))
    if season_exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Season not found.")

    normalized_role = _validate_role(role)
    stmt = (
        select(PlayerSeason)
        .join(Player, Player.id == PlayerSeason.player_id)
        .options(joinedload(PlayerSeason.player), joinedload(PlayerSeason.season_team))
        .where(PlayerSeason.season_id == season_id)
    )
    count_stmt = (
        select(func.count(PlayerSeason.id))
        .join(Player, Player.id == PlayerSeason.player_id)
        .where(PlayerSeason.season_id == season_id)
    )

    if franchise_id is not None:
        stmt = stmt.where(PlayerSeason.season_team_id == franchise_id)
        count_stmt = count_stmt.where(PlayerSeason.season_team_id == franchise_id)
    if franchise_code is not None:
        code_upper = franchise_code.strip().upper()
        stmt = stmt.join(Franchise, Franchise.id == PlayerSeason.season_team_id).where(
            Franchise.code == code_upper
        )
        count_stmt = count_stmt.join(
            Franchise, Franchise.id == PlayerSeason.season_team_id
        ).where(Franchise.code == code_upper)
    if normalized_role is not None:
        stmt = stmt.where(PlayerSeason.role == normalized_role)
        count_stmt = count_stmt.where(PlayerSeason.role == normalized_role)
    if eligibility_status is not None:
        stmt = stmt.where(PlayerSeason.eligibility_status == eligibility_status)
        count_stmt = count_stmt.where(PlayerSeason.eligibility_status == eligibility_status)
    if search is not None:
        pattern = f"%{search.strip()}%"
        search_filter = or_(Player.full_name.ilike(pattern), Player.display_name.ilike(pattern))
        stmt = stmt.where(search_filter)
        count_stmt = count_stmt.where(search_filter)

    total = db.scalar(count_stmt) or 0
    items = db.scalars(stmt.order_by(Player.full_name.asc()).limit(limit).offset(offset)).all()
    return PaginatedResponse(
        items=[PlayerSeasonRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/players/{player_id}/history",
    response_model=PaginatedResponse[PlayerTeamHistoryRead],
)
def get_player_history(
    player_id: uuid.UUID,
    season_id: uuid.UUID | None = Query(default=None),
    franchise_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[PlayerTeamHistoryRead]:
    player_exists = db.scalar(select(Player.id).where(Player.id == player_id))
    if player_exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Player not found.")

    stmt = (
        select(PlayerTeamHistory)
        .join(Season, Season.id == PlayerTeamHistory.season_id)
        .options(joinedload(PlayerTeamHistory.franchise))
        .where(PlayerTeamHistory.player_id == player_id)
    )
    count_stmt = select(func.count(PlayerTeamHistory.id)).where(
        PlayerTeamHistory.player_id == player_id
    )

    if season_id is not None:
        stmt = stmt.where(PlayerTeamHistory.season_id == season_id)
        count_stmt = count_stmt.where(PlayerTeamHistory.season_id == season_id)
    if franchise_id is not None:
        stmt = stmt.where(PlayerTeamHistory.franchise_id == franchise_id)
        count_stmt = count_stmt.where(PlayerTeamHistory.franchise_id == franchise_id)

    total = db.scalar(count_stmt) or 0
    items = db.scalars(
        stmt.order_by(Season.year.asc(), PlayerTeamHistory.valid_from.asc().nulls_last())
        .limit(limit)
        .offset(offset)
    ).all()
    return PaginatedResponse(
        items=[PlayerTeamHistoryRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/players/{player_id}/statistics", response_model=PlayerStatisticsResponse)
def get_player_statistics(
    player_id: uuid.UUID,
    season_id: uuid.UUID | None = Query(default=None),
    db: Session = Depends(get_db),
) -> PlayerStatisticsResponse:
    player_exists = db.scalar(select(Player.id).where(Player.id == player_id))
    if player_exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Player not found.")

    season_stats_stmt = (
        select(PlayerSeasonStatistics)
        .join(Season, Season.id == PlayerSeasonStatistics.season_id)
        .where(PlayerSeasonStatistics.player_id == player_id)
        .order_by(Season.year.asc())
    )
    match_stats_stmt = select(PlayerMatchStatistics).where(
        PlayerMatchStatistics.player_id == player_id
    )

    if season_id is not None:
        season_stats_stmt = season_stats_stmt.where(PlayerSeasonStatistics.season_id == season_id)
        from app.models import Match

        match_stats_stmt = match_stats_stmt.join(
            Match, Match.id == PlayerMatchStatistics.match_id
        ).where(Match.season_id == season_id)

    season_stats = db.scalars(season_stats_stmt).all()
    match_stats = db.scalars(match_stats_stmt).all()
    return PlayerStatisticsResponse(
        player_id=player_id,
        season_statistics=[
            PlayerSeasonStatisticsRead.model_validate(item) for item in season_stats
        ],
        match_statistics=[
            PlayerMatchStatisticsRead.model_validate(item) for item in match_stats
        ],
    )


@router.get("/players/{player_id}/auction-history", response_model=PlayerAuctionHistoryResponse)
def get_player_auction_history(
    player_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> PlayerAuctionHistoryResponse:
    player = db.scalar(select(Player).where(Player.id == player_id))
    if player is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Player not found.")

    modes = db.scalars(select(AuctionMode)).all()
    entries = db.scalars(
        select(AuctionPlayerEntry)
        .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
        .options(
            joinedload(AuctionPlayerEntry.auction_event),
            joinedload(AuctionPlayerEntry.winning_franchise),
            joinedload(AuctionPlayerEntry.source),
        )
        .where(AuctionPlayerEntry.player_id == player_id)
        .order_by(AuctionEvent.auction_year.asc(), AuctionPlayerEntry.sequence_number.asc().nulls_last())
    ).all()

    items = [
        PlayerAuctionHistoryItem(
            entry_id=e.id,
            auction_event_id=e.auction_event_id,
            season_id=e.auction_event.season_id,
            auction_year=e.auction_event.auction_year,
            event_name=e.auction_event.event_name,
            event_type=e.auction_event.event_type,
            auction_date=e.auction_event.auction_date,
            registration_number=e.registration_number,
            player_category=e.player_category,
            base_price_inr=e.base_price_inr,
            auction_status=e.auction_status,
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
            eligible_modes=[
                m.code
                for m in modes
                if m.pool_start_year <= e.auction_event.auction_year <= m.pool_end_year
            ],
        )
        for e in entries
    ]
    return PlayerAuctionHistoryResponse(
        player=PlayerRead.model_validate(player),
        total_registrations=len(items),
        items=items,
    )
