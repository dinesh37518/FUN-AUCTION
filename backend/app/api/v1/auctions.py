import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.db.session import get_db
from app.models import (
    AuctionEvent,
    AuctionPlayerEntry,
    Franchise,
    Player,
    PlayerSeason,
    Season,
)
from app.models.enums import AUCTION_STATUSES, PLAYER_ROLES
from app.schemas import AuctionEventRead, AuctionPlayerEntryRead, PaginatedResponse

router = APIRouter(tags=["auctions"])


@router.get(
    "/seasons/{season_id}/auction-events",
    response_model=PaginatedResponse[AuctionEventRead],
)
def list_season_auction_events(
    season_id: uuid.UUID,
    event_type: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AuctionEventRead]:
    season_exists = db.scalar(select(Season.id).where(Season.id == season_id))
    if season_exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Season not found.")

    stmt = select(AuctionEvent).where(AuctionEvent.season_id == season_id)
    count_stmt = select(func.count(AuctionEvent.id)).where(AuctionEvent.season_id == season_id)

    if event_type is not None:
        stmt = stmt.where(AuctionEvent.event_type == event_type)
        count_stmt = count_stmt.where(AuctionEvent.event_type == event_type)

    total = db.scalar(count_stmt) or 0
    items = db.scalars(
        stmt.order_by(AuctionEvent.auction_date.asc().nulls_last(), AuctionEvent.event_name.asc())
        .limit(limit)
        .offset(offset)
    ).all()
    return PaginatedResponse(
        items=[AuctionEventRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/auction-events/{event_id}/players",
    response_model=PaginatedResponse[AuctionPlayerEntryRead],
)
def list_auction_event_players(
    event_id: uuid.UUID,
    auction_status: str | None = Query(default=None),
    winning_franchise_id: uuid.UUID | None = Query(default=None),
    winning_franchise_code: str | None = Query(default=None),
    role: str | None = Query(default=None),
    search: str | None = Query(default=None, min_length=1, max_length=100),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[AuctionPlayerEntryRead]:
    event_exists = db.scalar(select(AuctionEvent.id).where(AuctionEvent.id == event_id))
    if event_exists is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Auction event not found.",
        )

    normalized_status: str | None = None
    if auction_status is not None:
        normalized_status = auction_status.strip().upper()
        if normalized_status not in AUCTION_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid auction_status. Expected one of: {', '.join(AUCTION_STATUSES)}.",
            )

    normalized_role: str | None = None
    if role is not None:
        normalized_role = role.strip().lower()
        if normalized_role not in PLAYER_ROLES:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"Invalid role filter. Expected one of: {', '.join(PLAYER_ROLES)}.",
            )

    stmt = (
        select(AuctionPlayerEntry)
        .join(Player, Player.id == AuctionPlayerEntry.player_id)
        .options(
            joinedload(AuctionPlayerEntry.player),
            joinedload(AuctionPlayerEntry.winning_franchise),
        )
        .where(AuctionPlayerEntry.auction_event_id == event_id)
    )
    count_stmt = (
        select(func.count(AuctionPlayerEntry.id))
        .join(Player, Player.id == AuctionPlayerEntry.player_id)
        .where(AuctionPlayerEntry.auction_event_id == event_id)
    )

    if normalized_status is not None:
        stmt = stmt.where(AuctionPlayerEntry.auction_status == normalized_status)
        count_stmt = count_stmt.where(AuctionPlayerEntry.auction_status == normalized_status)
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
    if normalized_role is not None:
        stmt = stmt.join(
            PlayerSeason, PlayerSeason.id == AuctionPlayerEntry.player_season_id
        ).where(PlayerSeason.role == normalized_role)
        count_stmt = count_stmt.join(
            PlayerSeason, PlayerSeason.id == AuctionPlayerEntry.player_season_id
        ).where(PlayerSeason.role == normalized_role)
    if search is not None:
        pattern = f"%{search.strip()}%"
        search_filter = or_(Player.full_name.ilike(pattern), Player.display_name.ilike(pattern))
        stmt = stmt.where(search_filter)
        count_stmt = count_stmt.where(search_filter)

    total = db.scalar(count_stmt) or 0
    items = db.scalars(
        stmt.order_by(
            AuctionPlayerEntry.sequence_number.asc().nulls_last(),
            Player.full_name.asc(),
        )
        .limit(limit)
        .offset(offset)
    ).all()
    return PaginatedResponse(
        items=[AuctionPlayerEntryRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )
