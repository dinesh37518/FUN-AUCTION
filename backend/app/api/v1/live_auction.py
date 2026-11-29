from datetime import datetime, timezone
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.api.v1.rules import _handle_rule_error
from app.auth import AuthenticatedUser, get_current_user, get_optional_user
from app.db.session import get_db
from app.models import (
    RetentionChoice,
    RuleProfile,
    SimulationAuctionLot,
    SimulationBid,
    SimulationFranchiseState,
    SimulationRoomConfig,
    SimulationRoomEvent,
    SimulationRoomMembership,
)
from app.realtime import get_realtime_manager
from app.schemas import (
    BidCreateRequest,
    FinalizeLotRequest,
    FranchisePurseSquadSummaryRead,
    FranchiseSummary,
    GenerateLotsRequest,
    PaginatedResponse,
    RealtimePresenceItem,
    RecoverLotRequest,
    RetentionChoiceRead,
    RoomMemberCreateRequest,
    RoomMemberRead,
    RoomSnapshotResponse,
    RoomSyncStatusResponse,
    RoomTransitionRequest,
    SimulationAuctionLotRead,
    SimulationBidRead,
    SimulationRoomEventRead,
    SimulationRoomFranchisesSummaryResponse,
    SimulationRoomRead,
)
from app.services import (
    RuleEngineError,
    add_room_member,
    authorize_room_read,
    compute_minimum_next_bid,
    finalize_auction_lot,
    generate_room_lots,
    lock_room_retentions,
    open_auction_lot,
    place_bid,
    process_lot_timeout,
    reconcile_room_franchises_purses,
    recover_auction_lot,
    resolve_room_bid_increment_config,
    transition_room_state,
)

router = APIRouter(tags=["live-auction-engine"])


def _serialize_lot(
    lot: SimulationAuctionLot,
    increment_config: dict | None = None,
) -> SimulationAuctionLotRead:
    model = SimulationAuctionLotRead.model_validate(lot)
    if lot.pool_origin == "custom_simulation":
        model.historical_base_price_verified = False
        model.provenance_label = "custom_simulation"
    else:
        src = lot.source_auction_entry
        if src is not None and src.base_price_inr is not None and src.source_status == "VERIFIED":
            model.historical_base_price_verified = True
            model.provenance_label = "historical_verified_base_price"
        elif src is not None and src.base_price_inr is None:
            model.historical_base_price_verified = False
            model.provenance_label = "historical_missing_base_price_fallback"
        else:
            model.historical_base_price_verified = False
            model.provenance_label = "historical_unverified_base_price"
    if increment_config is not None:
        model.min_next_bid_inr = compute_minimum_next_bid(lot, increment_config)
    return model


@router.post("/simulation-rooms/{room_id}/members", response_model=RoomMemberRead, status_code=status.HTTP_201_CREATED)
def add_room_member_endpoint(
    room_id: uuid.UUID,
    payload: RoomMemberCreateRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RoomMemberRead:
    try:
        member = add_room_member(
            db,
            room_id=room_id,
            actor_id=current_user.user_id,
            member_user_id=payload.user_id,
            member_role=payload.member_role,
            franchise_code=payload.franchise_code,
        )
        loaded = db.scalar(
            select(SimulationRoomMembership)
            .options(joinedload(SimulationRoomMembership.franchise))
            .where(SimulationRoomMembership.id == member.id)
        )
        return RoomMemberRead.model_validate(loaded)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get("/simulation-rooms/{room_id}/members", response_model=list[RoomMemberRead])
def list_room_members_endpoint(
    room_id: uuid.UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[RoomMemberRead]:
    try:
        authorize_room_read(db, room_id, current_user)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc

    members = (
        db.scalars(
            select(SimulationRoomMembership)
            .options(joinedload(SimulationRoomMembership.franchise))
            .where(SimulationRoomMembership.room_config_id == room_id)
            .order_by(SimulationRoomMembership.created_at.asc())
        )
        .unique()
        .all()
    )
    return [RoomMemberRead.model_validate(m) for m in members]


@router.post("/simulation-rooms/{room_id}/lock-retentions", response_model=SimulationRoomRead)
def lock_retentions_endpoint(
    room_id: uuid.UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimulationRoomRead:
    try:
        room = lock_room_retentions(
            db,
            room_id=room_id,
            actor_id=current_user.user_id,
            actor_role="controller",
        )
        return SimulationRoomRead.model_validate(room)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.post("/simulation-rooms/{room_id}/transition", response_model=SimulationRoomRead)
def transition_room_endpoint(
    room_id: uuid.UUID,
    payload: RoomTransitionRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimulationRoomRead:
    try:
        room = transition_room_state(
            db,
            room_id=room_id,
            target_state=payload.target_state,
            actor_id=current_user.user_id,
            actor_role="controller",
            reason=payload.reason,
        )
        return SimulationRoomRead.model_validate(room)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.post(
    "/simulation-rooms/{room_id}/generate-lots",
    response_model=list[SimulationAuctionLotRead],
    status_code=status.HTTP_201_CREATED,
)
def generate_lots_endpoint(
    room_id: uuid.UUID,
    payload: GenerateLotsRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[SimulationAuctionLotRead]:
    effective_key = payload.idempotency_key or idempotency_key
    try:
        lots = generate_room_lots(
            db,
            room_id=room_id,
            actor_id=current_user.user_id,
            actor_role="controller",
            include_mode_pool=payload.include_mode_pool,
            auction_years=payload.auction_years,
            player_ids=payload.player_ids,
            custom_players=[cp.model_dump() for cp in payload.custom_players],
            default_base_price_inr=payload.default_base_price_inr,
            limit=payload.limit,
            idempotency_key=effective_key,
        )
        room = db.scalar(
            select(SimulationRoomConfig)
            .options(joinedload(SimulationRoomConfig.rule_profile))
            .where(SimulationRoomConfig.id == room_id)
        )
        inc_cfg = (
            resolve_room_bid_increment_config(room, room.rule_profile) if room else None
        )
        return [_serialize_lot(l, inc_cfg) for l in lots]
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/lots",
    response_model=PaginatedResponse[SimulationAuctionLotRead],
)
def list_room_lots_endpoint(
    room_id: uuid.UUID,
    lot_status: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    current_user: AuthenticatedUser | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> PaginatedResponse[SimulationAuctionLotRead]:
    try:
        authorize_room_read(db, room_id, current_user)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc

    room = db.scalar(
        select(SimulationRoomConfig)
        .options(joinedload(SimulationRoomConfig.rule_profile))
        .where(SimulationRoomConfig.id == room_id)
    )
    assert room is not None

    inc_cfg = resolve_room_bid_increment_config(room, room.rule_profile)
    stmt = (
        select(SimulationAuctionLot)
        .options(
            joinedload(SimulationAuctionLot.player),
            joinedload(SimulationAuctionLot.source_auction_entry),
            joinedload(SimulationAuctionLot.current_highest_franchise),
            joinedload(SimulationAuctionLot.winning_franchise),
        )
        .where(SimulationAuctionLot.room_config_id == room.id)
    )
    count_stmt = select(func.count(SimulationAuctionLot.id)).where(
        SimulationAuctionLot.room_config_id == room.id
    )
    if lot_status is not None:
        st_norm = lot_status.strip().upper()
        stmt = stmt.where(SimulationAuctionLot.lot_status == st_norm)
        count_stmt = count_stmt.where(SimulationAuctionLot.lot_status == st_norm)

    total = db.scalar(count_stmt) or 0
    lots = (
        db.scalars(
            stmt.order_by(SimulationAuctionLot.sequence_number.asc()).limit(limit).offset(offset)
        )
        .unique()
        .all()
    )
    return PaginatedResponse(
        items=[_serialize_lot(l, inc_cfg) for l in lots],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/simulation-rooms/{room_id}/lots/open-next", response_model=SimulationAuctionLotRead)
def open_next_lot_endpoint(
    room_id: uuid.UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimulationAuctionLotRead:
    try:
        lot = open_auction_lot(
            db,
            room_id=room_id,
            actor_id=current_user.user_id,
            actor_role="controller",
        )
        room = db.scalar(
            select(SimulationRoomConfig)
            .options(joinedload(SimulationRoomConfig.rule_profile))
            .where(SimulationRoomConfig.id == room_id)
        )
        inc_cfg = resolve_room_bid_increment_config(room, room.rule_profile) if room else None
        return _serialize_lot(lot, inc_cfg)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.post("/simulation-rooms/{room_id}/lots/{lot_id}/open", response_model=SimulationAuctionLotRead)
def open_specific_lot_endpoint(
    room_id: uuid.UUID,
    lot_id: uuid.UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimulationAuctionLotRead:
    try:
        lot = open_auction_lot(
            db,
            room_id=room_id,
            lot_id=lot_id,
            actor_id=current_user.user_id,
            actor_role="controller",
        )
        room = db.scalar(
            select(SimulationRoomConfig)
            .options(joinedload(SimulationRoomConfig.rule_profile))
            .where(SimulationRoomConfig.id == room_id)
        )
        inc_cfg = resolve_room_bid_increment_config(room, room.rule_profile) if room else None
        return _serialize_lot(lot, inc_cfg)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.post(
    "/simulation-rooms/{room_id}/lots/{lot_id}/bids",
    response_model=SimulationBidRead,
    status_code=status.HTTP_201_CREATED,
)
def submit_bid_endpoint(
    room_id: uuid.UUID,
    lot_id: uuid.UUID,
    payload: BidCreateRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimulationBidRead:
    try:
        bid = place_bid(
            db,
            room_id=room_id,
            lot_id=lot_id,
            franchise_code=payload.franchise_code,
            bid_amount_inr=payload.bid_amount_inr,
            actor_id=current_user.user_id,
            actor_role="participant",
            idempotency_key=payload.idempotency_key,
        )
        return SimulationBidRead.model_validate(bid)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get("/simulation-rooms/{room_id}/lots/{lot_id}/bids", response_model=list[SimulationBidRead])
def list_lot_bids_endpoint(
    room_id: uuid.UUID,
    lot_id: uuid.UUID,
    current_user: AuthenticatedUser | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> list[SimulationBidRead]:
    try:
        authorize_room_read(db, room_id, current_user)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc

    lot = db.scalar(
        select(SimulationAuctionLot.id).where(
            SimulationAuctionLot.id == lot_id,
            SimulationAuctionLot.room_config_id == room_id,
        )
    )
    if lot is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Auction lot not found.")

    bids = (
        db.scalars(
            select(SimulationBid)
            .options(joinedload(SimulationBid.franchise))
            .where(SimulationBid.lot_id == lot_id)
            .order_by(SimulationBid.created_at.asc())
        )
        .unique()
        .all()
    )
    return [SimulationBidRead.model_validate(b) for b in bids]


@router.post(
    "/simulation-rooms/{room_id}/lots/{lot_id}/finalize",
    response_model=SimulationAuctionLotRead,
)
def finalize_lot_endpoint(
    room_id: uuid.UUID,
    lot_id: uuid.UUID,
    payload: FinalizeLotRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimulationAuctionLotRead:
    try:
        lot = finalize_auction_lot(
            db,
            room_id=room_id,
            lot_id=lot_id,
            outcome=payload.outcome,
            actor_id=current_user.user_id,
            actor_role="controller",
            reason=payload.reason,
        )
        return _serialize_lot(lot)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.post(
    "/simulation-rooms/{room_id}/lots/{lot_id}/recover",
    response_model=SimulationAuctionLotRead,
)
def recover_lot_endpoint(
    room_id: uuid.UUID,
    lot_id: uuid.UUID,
    payload: RecoverLotRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimulationAuctionLotRead:
    try:
        lot = recover_auction_lot(
            db,
            room_id=room_id,
            lot_id=lot_id,
            action=payload.action,
            actor_id=current_user.user_id,
            actor_role="controller",
            reason=payload.reason,
        )
        return _serialize_lot(lot)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.post(
    "/simulation-rooms/{room_id}/lots/{lot_id}/process-timeout",
    response_model=SimulationAuctionLotRead,
)
def process_lot_timeout_endpoint(
    room_id: uuid.UUID,
    lot_id: uuid.UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimulationAuctionLotRead:
    try:
        lot = process_lot_timeout(
            db,
            room_id=room_id,
            lot_id=lot_id,
            actor_id=current_user.user_id,
            actor_role="controller",
        )
        return _serialize_lot(lot)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/franchises/summary",
    response_model=SimulationRoomFranchisesSummaryResponse,
)
def get_room_franchises_summary_endpoint(
    room_id: uuid.UUID,
    current_user: AuthenticatedUser | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> SimulationRoomFranchisesSummaryResponse:
    try:
        room = authorize_room_read(db, room_id, current_user)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc

    states = (
        db.scalars(
            select(SimulationFranchiseState)
            .options(
                joinedload(SimulationFranchiseState.franchise),
                joinedload(SimulationFranchiseState.retention_choices).joinedload(
                    RetentionChoice.player
                ),
            )
            .where(SimulationFranchiseState.room_config_id == room.id)
        )
        .unique()
        .all()
    )
    sold_lots = (
        db.scalars(
            select(SimulationAuctionLot)
            .options(
                joinedload(SimulationAuctionLot.player),
                joinedload(SimulationAuctionLot.source_auction_entry),
                joinedload(SimulationAuctionLot.winning_franchise),
            )
            .where(
                SimulationAuctionLot.room_config_id == room.id,
                SimulationAuctionLot.lot_status == "SOLD",
            )
            .order_by(SimulationAuctionLot.closed_at.asc())
        )
        .unique()
        .all()
    )
    lots_by_franchise: dict[uuid.UUID, list[SimulationAuctionLotRead]] = {}
    for sl in sold_lots:
        if sl.winning_franchise_id:
            lots_by_franchise.setdefault(sl.winning_franchise_id, []).append(_serialize_lot(sl))

    reconciled_by_state = reconcile_room_franchises_purses(db, room_id=room.id)
    summaries: list[FranchisePurseSquadSummaryRead] = []
    all_ok = True
    for st in sorted(states, key=lambda item: item.franchise.code):
        rem, ledger_sum, reconciled = reconciled_by_state.get(
            st.id, (st.remaining_purse_inr, 0, False)
        )
        if not reconciled:
            all_ok = False
        summaries.append(
            FranchisePurseSquadSummaryRead(
                franchise=FranchiseSummary.model_validate(st.franchise),
                initial_purse_inr=st.initial_purse_inr,
                remaining_purse_inr=rem,
                spent_inr=st.initial_purse_inr - rem,
                ledger_sum_inr=ledger_sum,
                ledger_reconciled=reconciled,
                retentions_used=st.retentions_used,
                squad_size=st.squad_size,
                overseas_count=st.overseas_count,
                rtm_cards_remaining=st.rtm_cards_remaining,
                acquired_lots=lots_by_franchise.get(st.franchise_id, []),
                retained_players=[
                    RetentionChoiceRead.model_validate(rc) for rc in st.retention_choices
                ],
            )
        )

    return SimulationRoomFranchisesSummaryResponse(
        room_id=room.id,
        room_code=room.room_code,
        room_status=room.status,
        all_ledgers_reconciled=all_ok,
        franchises=summaries,
    )


@router.get(
    "/simulation-rooms/{room_id}/events",
    response_model=list[SimulationRoomEventRead],
)
def list_room_events_endpoint(
    room_id: uuid.UUID,
    current_user: AuthenticatedUser | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> list[SimulationRoomEventRead]:
    try:
        authorize_room_read(db, room_id, current_user)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc

    events = db.scalars(
        select(SimulationRoomEvent)
        .where(SimulationRoomEvent.room_config_id == room_id)
        .order_by(SimulationRoomEvent.sequence_number.asc(), SimulationRoomEvent.created_at.asc())
    ).all()
    return [SimulationRoomEventRead.model_validate(e) for e in events]


def build_room_snapshot_data(
    db: Session,
    *,
    room_id: uuid.UUID,
    since_sequence: int | None = None,
    replay_limit: int = 200,
) -> RoomSnapshotResponse:
    """Assemble authoritative PostgreSQL room state, active lot, bids, purses, and missed events."""
    room = (
        db.scalars(
            select(SimulationRoomConfig)
            .options(
                joinedload(SimulationRoomConfig.mode),
                joinedload(SimulationRoomConfig.rule_profile).joinedload(RuleProfile.retention_slabs),
                joinedload(SimulationRoomConfig.franchise_states).joinedload(
                    SimulationFranchiseState.franchise
                ),
            )
            .where(SimulationRoomConfig.id == room_id)
        )
        .unique()
        .one_or_none()
    )
    assert room is not None
    inc_config = resolve_room_bid_increment_config(room, room.rule_profile)

    active_lot_model = (
        db.scalars(
            select(SimulationAuctionLot)
            .options(
                joinedload(SimulationAuctionLot.player),
                joinedload(SimulationAuctionLot.source_auction_entry),
                joinedload(SimulationAuctionLot.current_highest_franchise),
                joinedload(SimulationAuctionLot.winning_franchise),
            )
            .where(
                SimulationAuctionLot.room_config_id == room.id,
                SimulationAuctionLot.lot_status.in_(("OPEN", "PAUSED")),
            )
        )
        .unique()
        .one_or_none()
    )
    active_lot = (
        _serialize_lot(active_lot_model, inc_config) if active_lot_model is not None else None
    )

    active_lot_bids: list[SimulationBidRead] = []
    if active_lot_model is not None:
        raw_bids = (
            db.scalars(
                select(SimulationBid)
                .options(joinedload(SimulationBid.franchise))
                .where(SimulationBid.lot_id == active_lot_model.id)
                .order_by(SimulationBid.created_at.asc())
            )
            .unique()
            .all()
        )
        active_lot_bids = [SimulationBidRead.model_validate(b) for b in raw_bids]

    summary_resp = _build_franchises_summary(db, room)
    latest_seq = int(room.last_event_sequence or 0)

    missed_events: list[SimulationRoomEventRead] = []
    snapshot_required = True
    if since_sequence is not None and since_sequence >= 0:
        if since_sequence >= latest_seq:
            snapshot_required = False
        else:
            gap = latest_seq - since_sequence
            if gap <= replay_limit:
                rows = db.scalars(
                    select(SimulationRoomEvent)
                    .where(
                        SimulationRoomEvent.room_config_id == room.id,
                        SimulationRoomEvent.sequence_number > since_sequence,
                    )
                    .order_by(SimulationRoomEvent.sequence_number.asc())
                ).all()
                missed_events = [SimulationRoomEventRead.model_validate(r) for r in rows]
                snapshot_required = False

    presence_items = [
        RealtimePresenceItem(**item)
        for item in get_realtime_manager().get_distributed_room_presence_sync(str(room.id))
    ]
    return RoomSnapshotResponse(
        room=SimulationRoomRead.model_validate(room),
        active_lot=active_lot,
        active_lot_bids=active_lot_bids,
        franchises=summary_resp.franchises,
        latest_sequence=latest_seq,
        missed_events=missed_events,
        snapshot_required=snapshot_required,
        server_timestamp=datetime.now(timezone.utc),
        presence=presence_items,
    )


def _build_franchises_summary(
    db: Session, room: SimulationRoomConfig
) -> SimulationRoomFranchisesSummaryResponse:
    states = (
        db.scalars(
            select(SimulationFranchiseState)
            .options(
                joinedload(SimulationFranchiseState.franchise),
                joinedload(SimulationFranchiseState.retention_choices).joinedload(
                    RetentionChoice.player
                ),
            )
            .where(SimulationFranchiseState.room_config_id == room.id)
        )
        .unique()
        .all()
    )
    sold_lots = (
        db.scalars(
            select(SimulationAuctionLot)
            .options(
                joinedload(SimulationAuctionLot.player),
                joinedload(SimulationAuctionLot.source_auction_entry),
                joinedload(SimulationAuctionLot.winning_franchise),
            )
            .where(
                SimulationAuctionLot.room_config_id == room.id,
                SimulationAuctionLot.lot_status == "SOLD",
            )
            .order_by(SimulationAuctionLot.closed_at.asc())
        )
        .unique()
        .all()
    )
    lots_by_franchise: dict[uuid.UUID, list[SimulationAuctionLotRead]] = {}
    for sl in sold_lots:
        if sl.winning_franchise_id:
            lots_by_franchise.setdefault(sl.winning_franchise_id, []).append(_serialize_lot(sl))

    reconciled_by_state = reconcile_room_franchises_purses(db, room_id=room.id)
    summaries: list[FranchisePurseSquadSummaryRead] = []
    all_ok = True
    for st in sorted(states, key=lambda item: item.franchise.code):
        rem, ledger_sum, reconciled = reconciled_by_state.get(
            st.id, (st.remaining_purse_inr, 0, False)
        )
        if not reconciled:
            all_ok = False
        summaries.append(
            FranchisePurseSquadSummaryRead(
                franchise=FranchiseSummary.model_validate(st.franchise),
                initial_purse_inr=st.initial_purse_inr,
                remaining_purse_inr=rem,
                spent_inr=st.initial_purse_inr - rem,
                ledger_sum_inr=ledger_sum,
                ledger_reconciled=reconciled,
                retentions_used=st.retentions_used,
                squad_size=st.squad_size,
                overseas_count=st.overseas_count,
                rtm_cards_remaining=st.rtm_cards_remaining,
                acquired_lots=lots_by_franchise.get(st.franchise_id, []),
                retained_players=[
                    RetentionChoiceRead.model_validate(rc) for rc in st.retention_choices
                ],
            )
        )
    return SimulationRoomFranchisesSummaryResponse(
        room_id=room.id,
        room_code=room.room_code,
        room_status=room.status,
        all_ledgers_reconciled=all_ok,
        franchises=summaries,
    )


@router.get(
    "/simulation-rooms/{room_id}/snapshot",
    response_model=RoomSnapshotResponse,
)
def get_room_snapshot_endpoint(
    room_id: uuid.UUID,
    since_sequence: int | None = Query(default=None, ge=0),
    current_user: AuthenticatedUser | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> RoomSnapshotResponse:
    try:
        authorize_room_read(db, room_id, current_user)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc
    return build_room_snapshot_data(db, room_id=room_id, since_sequence=since_sequence)


@router.get(
    "/simulation-rooms/{room_id}/sync-status",
    response_model=RoomSyncStatusResponse,
)
def get_room_sync_status_endpoint(
    room_id: uuid.UUID,
    since_sequence: int | None = Query(default=None, ge=0),
    replay_limit: int = Query(default=200, ge=1, le=500),
    current_user: AuthenticatedUser | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> RoomSyncStatusResponse:
    """Lightweight room-level sequence check and bounded event replay for periodic & resume sync."""
    try:
        room = authorize_room_read(db, room_id, current_user)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc

    latest_seq = int(room.last_event_sequence or 0)
    missed_events: list[SimulationRoomEventRead] = []
    snapshot_required = False

    if since_sequence is None:
        snapshot_required = latest_seq > 0
    elif since_sequence < latest_seq:
        gap = latest_seq - since_sequence
        if gap > replay_limit:
            snapshot_required = True
        else:
            rows = db.scalars(
                select(SimulationRoomEvent)
                .where(
                    SimulationRoomEvent.room_config_id == room.id,
                    SimulationRoomEvent.sequence_number > since_sequence,
                )
                .order_by(SimulationRoomEvent.sequence_number.asc())
            ).all()
            if len(rows) < gap:
                # Sequence gap in persisted audit history; force authoritative snapshot.
                snapshot_required = True
            else:
                missed_events = [SimulationRoomEventRead.model_validate(r) for r in rows]

    return RoomSyncStatusResponse(
        room_id=room.id,
        room_status=room.status,
        retentions_locked=bool(room.retentions_locked),
        latest_sequence=latest_seq,
        missed_events=missed_events,
        snapshot_required=snapshot_required,
        server_timestamp=datetime.now(timezone.utc),
    )
