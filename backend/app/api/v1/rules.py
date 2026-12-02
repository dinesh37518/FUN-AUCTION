import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.auth import (
    AuthenticatedUser,
    get_current_user,
    get_optional_user,
    require_rules_admin_or_controller,
)
from app.db.session import get_db
from app.models import (
    AuctionMode,
    Franchise,
    FranchisePurseLedger,
    RetentionChoice,
    RuleProfile,
    SimulationFranchiseState,
    SimulationRoomConfig,
    SimulationRoomMembership,
)
from app.schemas import (
    EligibilityValidationRequest,
    EligibilityValidationResponse,
    PaginatedResponse,
    PurseLedgerEntryRead,
    RetentionChoiceCreate,
    RetentionChoiceRead,
    RuleProfileCreate,
    RuleProfileRead,
    SimulationRoomCreate,
    SimulationRoomRead,
)
from app.services import (
    RuleConflictError,
    RuleEngineError,
    RuleForbiddenError,
    RuleNotFoundError,
    RuleUnauthorizedError,
    apply_retention_choice,
    authorize_room_read,
    create_rule_profile_version,
    create_simulation_room_config,
    release_retention_choice,
    validate_player_auction_eligibility,
    validate_rtm_eligibility,
    validate_squad_and_xi,
)

router = APIRouter(tags=["rules-and-retentions"])


def _handle_rule_error(exc: RuleEngineError) -> HTTPException:
    if isinstance(exc, RuleUnauthorizedError):
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        )
    if isinstance(exc, RuleForbiddenError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, RuleNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, RuleConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc))


@router.get("/rules", response_model=PaginatedResponse[RuleProfileRead])
def list_rule_profiles(
    season_id: uuid.UUID | None = Query(default=None),
    mode_code: str | None = Query(default=None),
    rule_status: str | None = Query(default=None, alias="status"),
    is_simulation_preset: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> PaginatedResponse[RuleProfileRead]:
    stmt = select(RuleProfile).options(joinedload(RuleProfile.retention_slabs))
    count_stmt = select(func.count(RuleProfile.id))

    if season_id is not None:
        stmt = stmt.where(RuleProfile.season_id == season_id)
        count_stmt = count_stmt.where(RuleProfile.season_id == season_id)
    if mode_code is not None:
        normalized = mode_code.strip().lower()
        stmt = stmt.join(AuctionMode, AuctionMode.id == RuleProfile.mode_id).where(
            AuctionMode.code == normalized
        )
        count_stmt = count_stmt.join(AuctionMode, AuctionMode.id == RuleProfile.mode_id).where(
            AuctionMode.code == normalized
        )
    if rule_status is not None:
        stmt = stmt.where(RuleProfile.status == rule_status)
        count_stmt = count_stmt.where(RuleProfile.status == rule_status)
    if is_simulation_preset is not None:
        stmt = stmt.where(RuleProfile.is_simulation_preset == is_simulation_preset)
        count_stmt = count_stmt.where(RuleProfile.is_simulation_preset == is_simulation_preset)

    total = db.scalar(count_stmt) or 0
    items = (
        db.scalars(
            stmt.order_by(RuleProfile.created_at.desc(), RuleProfile.version.desc())
            .limit(limit)
            .offset(offset)
        )
        .unique()
        .all()
    )
    return PaginatedResponse(
        items=[RuleProfileRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/rules", response_model=RuleProfileRead, status_code=status.HTTP_201_CREATED)
def create_rule_profile(
    payload: RuleProfileCreate,
    _current_user: AuthenticatedUser = Depends(require_rules_admin_or_controller),
    db: Session = Depends(get_db),
) -> RuleProfileRead:
    try:
        profile = create_rule_profile_version(
            db,
            season_id=payload.season_id,
            mode_code=payload.mode_code,
            name=payload.name,
            is_simulation_preset=payload.is_simulation_preset,
            purse_cap_inr=payload.purse_cap_inr,
            min_squad_size=payload.min_squad_size,
            max_squad_size=payload.max_squad_size,
            max_overseas_players=payload.max_overseas_players,
            playing_xi_size=payload.playing_xi_size,
            max_overseas_in_xi=payload.max_overseas_in_xi,
            max_retentions=payload.max_retentions,
            max_capped_retentions=payload.max_capped_retentions,
            max_uncapped_retentions=payload.max_uncapped_retentions,
            max_overseas_retentions=payload.max_overseas_retentions,
            max_rtm_cards=payload.max_rtm_cards,
            rtm_enabled=payload.rtm_enabled,
            status=payload.status,
            source_status=payload.source_status,
            config_json=payload.config_json,
            slabs=[s.model_dump() for s in payload.slabs],
        )
        return RuleProfileRead.model_validate(profile)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get("/rules/profile/{rule_profile_id}", response_model=RuleProfileRead)
def get_rule_profile(
    rule_profile_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> RuleProfileRead:
    profile = db.scalar(
        select(RuleProfile)
        .options(joinedload(RuleProfile.retention_slabs))
        .where(RuleProfile.id == rule_profile_id)
    )
    if profile is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="RuleProfile not found.")
    return RuleProfileRead.model_validate(profile)


@router.get("/simulation-rooms", response_model=PaginatedResponse[SimulationRoomRead])
def list_simulation_rooms(
    room_status: str | None = Query(default=None, alias="status"),
    mode_code: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    current_user: AuthenticatedUser | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> PaginatedResponse[SimulationRoomRead]:
    stmt = select(SimulationRoomConfig).options(
        joinedload(SimulationRoomConfig.mode),
        joinedload(SimulationRoomConfig.rule_profile).joinedload(RuleProfile.retention_slabs),
        joinedload(SimulationRoomConfig.franchise_states).joinedload(
            SimulationFranchiseState.franchise
        ),
    )
    count_stmt = select(func.count(SimulationRoomConfig.id))
    if current_user is None:
        visibility_filter = SimulationRoomConfig.is_private.is_(False)
    else:
        uid = current_user.user_id
        visibility_filter = or_(
            SimulationRoomConfig.is_private.is_(False),
            SimulationRoomConfig.controller_id == uid,
            exists(
                select(SimulationRoomMembership.id).where(
                    SimulationRoomMembership.room_config_id == SimulationRoomConfig.id,
                    SimulationRoomMembership.user_id == uid,
                )
            ),
            exists(
                select(SimulationFranchiseState.id).where(
                    SimulationFranchiseState.room_config_id == SimulationRoomConfig.id,
                    SimulationFranchiseState.authorized_actor_id == uid,
                )
            ),
        )
    stmt = stmt.where(visibility_filter)
    count_stmt = count_stmt.where(visibility_filter)

    if room_status is not None:
        normalized_status = room_status.strip().upper()
        stmt = stmt.where(SimulationRoomConfig.status == normalized_status)
        count_stmt = count_stmt.where(SimulationRoomConfig.status == normalized_status)
    if mode_code is not None:
        norm_mode = mode_code.strip().lower()
        stmt = stmt.join(AuctionMode, AuctionMode.id == SimulationRoomConfig.mode_id).where(
            AuctionMode.code == norm_mode
        )
        count_stmt = count_stmt.join(AuctionMode, AuctionMode.id == SimulationRoomConfig.mode_id).where(
            AuctionMode.code == norm_mode
        )
    total = db.scalar(count_stmt) or 0
    items = (
        db.scalars(
            stmt.order_by(SimulationRoomConfig.created_at.desc()).limit(limit).offset(offset)
        )
        .unique()
        .all()
    )
    return PaginatedResponse(
        items=[SimulationRoomRead.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/simulation-rooms",
    response_model=SimulationRoomRead,
    status_code=status.HTTP_201_CREATED,
)
def create_simulation_room(
    payload: SimulationRoomCreate,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> SimulationRoomRead:
    try:
        room = create_simulation_room_config(
            db,
            room_code=payload.room_code,
            name=payload.name,
            mode_code=payload.mode_code,
            rule_profile_id=payload.rule_profile_id,
            controller_id=current_user.user_id,
            is_private=payload.is_private,
            strict_completion_checks=payload.strict_completion_checks,
            cancellation_policy=payload.cancellation_policy,
            allow_provisional_rules=payload.allow_provisional_rules,
            timer_duration_seconds=payload.timer_duration_seconds,
            bid_reset_seconds=payload.bid_reset_seconds,
            bid_increment_config=payload.bid_increment_config,
            franchise_assignments=payload.franchise_assignments,
            scoring_profile_name=payload.scoring_profile_name,
            scoring_profile_version=payload.scoring_profile_version,
        )
        return SimulationRoomRead.model_validate(room)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get("/simulation-rooms/{room_id}", response_model=SimulationRoomRead)
def get_simulation_room(
    room_id: uuid.UUID,
    current_user: AuthenticatedUser | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> SimulationRoomRead:
    try:
        authorize_room_read(db, room_id, current_user)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc

    room = db.scalar(
        select(SimulationRoomConfig)
        .options(
            joinedload(SimulationRoomConfig.mode),
            joinedload(SimulationRoomConfig.rule_profile).joinedload(RuleProfile.retention_slabs),
            joinedload(SimulationRoomConfig.franchise_states).joinedload(
                SimulationFranchiseState.franchise
            ),
            joinedload(SimulationRoomConfig.franchise_states)
            .joinedload(SimulationFranchiseState.retention_choices)
            .joinedload(RetentionChoice.player),
        )
        .where(SimulationRoomConfig.id == room_id)
    )
    if room is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Simulation room not found.",
        )
    return SimulationRoomRead.model_validate(room)


@router.post(
    "/simulation-rooms/{room_id}/retentions",
    response_model=RetentionChoiceRead,
    status_code=status.HTTP_201_CREATED,
)
def add_room_retention(
    room_id: uuid.UUID,
    payload: RetentionChoiceCreate,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> RetentionChoiceRead:
    try:
        choice = apply_retention_choice(
            db,
            room_id=room_id,
            franchise_code=payload.franchise_code,
            player_id=payload.player_id,
            slot_order=payload.slot_order,
            retention_priority=payload.retention_priority,
            player_category=payload.player_category,
            is_overseas=payload.is_overseas,
            custom_deduction_inr=payload.custom_deduction_inr,
            idempotency_key=payload.idempotency_key,
            notes=payload.notes,
            actor_id=current_user.user_id,
        )
        refreshed = db.scalar(
            select(RetentionChoice)
            .options(joinedload(RetentionChoice.player))
            .where(RetentionChoice.id == choice.id)
        )
        return RetentionChoiceRead.model_validate(refreshed)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.delete(
    "/simulation-rooms/{room_id}/retentions/{retention_id}",
    response_model=PurseLedgerEntryRead,
)
def remove_room_retention(
    room_id: uuid.UUID,
    retention_id: uuid.UUID,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PurseLedgerEntryRead:
    try:
        refund_entry = release_retention_choice(
            db,
            room_id=room_id,
            retention_id=retention_id,
            idempotency_key=idempotency_key,
            actor_id=current_user.user_id,
        )
        return PurseLedgerEntryRead.model_validate(refund_entry)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/franchises/{franchise_code}/ledger",
    response_model=list[PurseLedgerEntryRead],
)
def get_franchise_purse_ledger(
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> list[PurseLedgerEntryRead]:
    try:
        authorize_room_read(db, room_id, current_user)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc

    franchise = db.scalar(
        select(Franchise).where(Franchise.code == franchise_code.strip().upper())
    )
    if franchise is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Franchise not found.")

    f_state = db.scalar(
        select(SimulationFranchiseState).where(
            SimulationFranchiseState.room_config_id == room_id,
            SimulationFranchiseState.franchise_id == franchise.id,
        )
    )
    if f_state is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Franchise state not found in room.",
        )

    entries = db.scalars(
        select(FranchisePurseLedger)
        .where(FranchisePurseLedger.franchise_state_id == f_state.id)
        .order_by(FranchisePurseLedger.created_at.asc())
    ).all()
    return [PurseLedgerEntryRead.model_validate(e) for e in entries]


@router.post(
    "/simulation-rooms/{room_id}/validate-eligibility",
    response_model=EligibilityValidationResponse,
)
def validate_room_eligibility(
    room_id: uuid.UUID,
    payload: EligibilityValidationRequest,
    current_user: AuthenticatedUser | None = Depends(get_optional_user),
    db: Session = Depends(get_db),
) -> EligibilityValidationResponse:
    try:
        authorize_room_read(db, room_id, current_user)
        room = db.scalar(
            select(SimulationRoomConfig)
            .options(joinedload(SimulationRoomConfig.rule_profile))
            .where(SimulationRoomConfig.id == room_id)
        )
        assert room is not None

        reasons: list[str] = []
        if payload.player_id is not None:
            if payload.check_rtm:
                if not payload.franchise_code:
                    raise RuleEngineError("franchise_code is required when check_rtm is true.")
                _, r_reasons = validate_rtm_eligibility(
                    db,
                    room_id=room_id,
                    franchise_code=payload.franchise_code,
                    player_id=payload.player_id,
                    current_squad_count=payload.current_squad_count,
                    current_overseas_count=payload.current_overseas_count,
                    is_overseas=payload.is_overseas,
                    match_bid_inr=payload.bid_amount_inr,
                )
                reasons.extend(r_reasons)
            else:
                _, p_reasons = validate_player_auction_eligibility(
                    db,
                    room_id=room_id,
                    player_id=payload.player_id,
                    franchise_code=payload.franchise_code,
                    current_squad_count=payload.current_squad_count,
                    current_overseas_count=payload.current_overseas_count,
                    is_overseas=payload.is_overseas,
                    bid_amount_inr=payload.bid_amount_inr,
                )
                reasons.extend(p_reasons)

        if payload.squad_player_ids is not None:
            _, s_reasons = validate_squad_and_xi(
                room.rule_profile,
                squad_player_ids=payload.squad_player_ids,
                overseas_player_ids=set(payload.overseas_player_ids),
                playing_xi_ids=payload.playing_xi_ids,
            )
            reasons.extend(s_reasons)

        return EligibilityValidationResponse(eligible=len(reasons) == 0, reasons=reasons)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc
