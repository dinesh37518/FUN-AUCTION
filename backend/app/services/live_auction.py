from datetime import datetime, timedelta, timezone
import hashlib
import json
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.auth import AuthenticatedUser
from app.models import (
    AuctionEvent,
    AuctionMode,
    AuctionPlayerEntry,
    Franchise,
    FranchisePurseLedger,
    Player,
    RetentionChoice,
    RuleProfile,
    SimulationAuctionLot,
    SimulationBid,
    SimulationFranchiseState,
    SimulationLotGenerationReceipt,
    SimulationRoomConfig,
    SimulationRoomEvent,
    SimulationRoomMembership,
)
from app.realtime.publisher import append_room_event, publish_committed_room_events
from app.services.rules_engine import (
    DEFAULT_SIMULATION_BID_INCREMENT_CONFIG,
    RuleConflictError,
    RuleEngineError,
    RuleForbiddenError,
    RuleNotFoundError,
    RuleUnauthorizedError,
    reconcile_franchise_purse,
    validate_bid_increment_config,
)

ALLOWED_ROOM_TRANSITIONS: dict[str, set[str]] = {
    "DRAFT": {"WAITING", "CANCELLED"},
    "WAITING": {"READY", "CANCELLED"},
    "READY": {"LIVE", "CANCELLED"},
    "LIVE": {"PAUSED", "COMPLETED", "CANCELLED"},
    "PAUSED": {"LIVE", "COMPLETED", "CANCELLED"},
    "COMPLETED": set(),
    "CANCELLED": set(),
}


def _now_utc(now_override: datetime | None = None) -> datetime:
    if now_override is not None:
        return now_override.astimezone(timezone.utc) if now_override.tzinfo else now_override.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _assert_controller(room: SimulationRoomConfig, actor_id: str, actor_role: str) -> None:
    if actor_role.strip().lower() != "controller" or actor_id.strip() != room.controller_id:
        raise RuleForbiddenError(
            "Only the authorized room controller may perform this auction control action."
        )


def _assert_franchise_bidder(
    f_state: SimulationFranchiseState,
    actor_id: str,
    actor_role: str,
) -> None:
    role_norm = actor_role.strip().lower()
    if role_norm not in ("participant", "franchise_bidder"):
        raise RuleForbiddenError("Bids may only be submitted by an authorized franchise participant.")
    if actor_id.strip() != f_state.authorized_actor_id:
        raise RuleForbiddenError("Actor is not authorized to bid on behalf of this franchise.")


def _assert_rule_profile_usable(room: SimulationRoomConfig, rule_profile: RuleProfile) -> None:
    if rule_profile.status == "archived":
        raise RuleConflictError("Archived rule profile cannot be used.")
    if rule_profile.status == "draft":
        raise RuleConflictError("Draft rule profile must be published before becoming READY or LIVE.")
    if rule_profile.status == "provisional" and not room.allow_provisional_rules:
        raise RuleConflictError(
            "Provisional 2027 rule profile is unverified and requires allow_provisional_rules=true."
        )


def resolve_room_bid_increment_config(
    room: SimulationRoomConfig,
    rule_profile: RuleProfile,
) -> dict:
    """Resolve room or rule-profile increment schedule, falling back to documented defaults."""
    if room.bid_increment_config:
        return validate_bid_increment_config(room.bid_increment_config)
    rp_sched = (rule_profile.config_json or {}).get("bid_increment_schedule")
    if rp_sched:
        return validate_bid_increment_config(rp_sched)
    return DEFAULT_SIMULATION_BID_INCREMENT_CONFIG


def authorize_room_read(
    db: Session,
    room_id: uuid.UUID,
    user: AuthenticatedUser | None,
) -> SimulationRoomConfig:
    """Verify read visibility for public vs private simulation rooms."""
    room = db.scalar(select(SimulationRoomConfig).where(SimulationRoomConfig.id == room_id))
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")
    if not room.is_private:
        return room
    if user is None:
        raise RuleUnauthorizedError("Authentication is required to access a private room.")

    if user.user_id == room.controller_id:
        return room

    is_assigned = db.scalar(
        select(SimulationFranchiseState.id).where(
            SimulationFranchiseState.room_config_id == room.id,
            SimulationFranchiseState.authorized_actor_id == user.user_id,
        )
    )
    if is_assigned is not None:
        return room

    has_membership = db.scalar(
        select(SimulationRoomMembership.id).where(
            SimulationRoomMembership.room_config_id == room.id,
            SimulationRoomMembership.user_id == user.user_id,
        )
    )
    if has_membership is not None:
        return room

    raise RuleForbiddenError("Access denied: user is not a member of this private room.")


def add_room_member(
    db: Session,
    *,
    room_id: uuid.UUID,
    actor_id: str,
    member_user_id: str,
    member_role: str,
    franchise_code: str | None = None,
) -> SimulationRoomMembership:
    """Controller-only membership invitation / franchise binding for a simulation room."""
    room = db.scalar(
        select(SimulationRoomConfig)
        .where(SimulationRoomConfig.id == room_id)
        .with_for_update()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")
    _assert_controller(room, actor_id, "controller")

    uid = member_user_id.strip()
    role_norm = member_role.strip().lower()
    if not uid:
        raise RuleEngineError("user_id cannot be empty.")
    if role_norm not in ("participant", "viewer"):
        raise RuleEngineError("member_role must be 'participant' or 'viewer'.")

    franchise_id: uuid.UUID | None = None
    if franchise_code:
        franchise = db.scalar(
            select(Franchise).where(Franchise.code == franchise_code.strip().upper())
        )
        if franchise is None:
            raise RuleNotFoundError(f"Franchise '{franchise_code}' not found.")
        f_state = db.scalar(
            select(SimulationFranchiseState)
            .where(
                SimulationFranchiseState.room_config_id == room.id,
                SimulationFranchiseState.franchise_id == franchise.id,
            )
            .with_for_update()
        )
        if f_state is None:
            raise RuleNotFoundError("Franchise is not active in this room.")
        franchise_id = franchise.id
        if role_norm == "participant":
            f_state.authorized_actor_id = uid
    elif role_norm == "participant":
        raise RuleEngineError("franchise_code is required when member_role is 'participant'.")

    membership = db.scalar(
        select(SimulationRoomMembership).where(
            SimulationRoomMembership.room_config_id == room.id,
            SimulationRoomMembership.user_id == uid,
        )
    )
    if membership is None:
        membership = SimulationRoomMembership(
            room_config_id=room.id,
            user_id=uid,
            member_role=role_norm,
            franchise_id=franchise_id,
            invited_by=actor_id,
        )
        db.add(membership)
    else:
        membership.member_role = role_norm
        membership.franchise_id = franchise_id
        membership.invited_by = actor_id

    ev = append_room_event(
        db,
        room_id=room.id,
        event_type="MEMBER_ADDED",
        from_state=room.status,
        to_state=room.status,
        actor_id=actor_id,
        actor_role="controller",
        reason=f"Authorized {uid} as {role_norm}" + (f" ({franchise_code})" if franchise_code else ""),
        metadata_json={"user_id": uid, "member_role": role_norm, "franchise_code": franchise_code},
    )
    db.commit()
    publish_committed_room_events([ev])
    db.refresh(membership)
    return membership


def _resolve_active_increment(current_or_base: int, increment_config: dict) -> int:
    for tier in increment_config["tiers"]:
        cap = tier["up_to_inr"]
        if cap is None or current_or_base < cap:
            return int(tier["increment_inr"])
    return int(increment_config["tiers"][-1]["increment_inr"])


def compute_minimum_next_bid(lot: SimulationAuctionLot, increment_config: dict) -> int:
    """Compute exact minimum allowed integer INR bid given lot state and increment tiers."""
    if lot.current_highest_bid_inr is None:
        return lot.base_price_inr
    current = lot.current_highest_bid_inr
    return current + _resolve_active_increment(current, increment_config)


def _lock_retentions_in_tx(
    db: Session,
    *,
    room: SimulationRoomConfig,
    rule_profile: RuleProfile,
    actor_id: str,
    actor_role: str,
    now: datetime,
) -> list[SimulationRoomEvent]:
    """Validate retentions, category limits, and purses, sync squad counts, and lock retentions."""
    franchise_states = db.scalars(
        select(SimulationFranchiseState)
        .options(joinedload(SimulationFranchiseState.franchise))
        .where(SimulationFranchiseState.room_config_id == room.id)
        .order_by(SimulationFranchiseState.id.asc())
    ).unique().all()

    if len(franchise_states) != 10:
        raise RuleEngineError("Simulation room must configure all 10 active franchises.")

    for f_state in franchise_states:
        choices = db.scalars(
            select(RetentionChoice).where(RetentionChoice.franchise_state_id == f_state.id)
        ).all()
        if len(choices) > rule_profile.max_retentions:
            raise RuleConflictError(
                f"Franchise {f_state.franchise.code} exceeds max_retentions ({rule_profile.max_retentions})."
            )
        capped_cnt = sum(1 for c in choices if c.player_category == "capped")
        uncapped_cnt = sum(1 for c in choices if c.player_category == "uncapped")
        overseas_cnt = sum(1 for c in choices if c.is_overseas)

        if (
            rule_profile.max_capped_retentions is not None
            and capped_cnt > rule_profile.max_capped_retentions
        ):
            raise RuleConflictError(
                f"Franchise {f_state.franchise.code} exceeds max_capped_retentions."
            )
        if (
            rule_profile.max_uncapped_retentions is not None
            and uncapped_cnt > rule_profile.max_uncapped_retentions
        ):
            raise RuleConflictError(
                f"Franchise {f_state.franchise.code} exceeds max_uncapped_retentions."
            )
        if (
            rule_profile.max_overseas_retentions is not None
            and overseas_cnt > rule_profile.max_overseas_retentions
        ):
            raise RuleConflictError(
                f"Franchise {f_state.franchise.code} exceeds max_overseas_retentions."
            )
        if overseas_cnt > rule_profile.max_overseas_players:
            raise RuleConflictError(
                f"Franchise {f_state.franchise.code} exceeds max_overseas_players."
            )

        f_state.retentions_used = len(choices)
        f_state.squad_size = len(choices)
        f_state.overseas_count = overseas_cnt

        _, _, ok = reconcile_franchise_purse(
            db, room_id=room.id, franchise_code=f_state.franchise.code
        )
        if not ok or f_state.remaining_purse_inr < 0:
            raise RuleConflictError(
                f"Purse ledger reconciliation failed for franchise {f_state.franchise.code}."
            )

    pending_events: list[SimulationRoomEvent] = []
    if not room.retentions_locked:
        room.retentions_locked = True
        room.retentions_locked_at = now
        pending_events.append(
            append_room_event(
                db,
                room_id=room.id,
                event_type="RETENTIONS_LOCKED",
                from_state=room.status,
                to_state=room.status,
                actor_id=actor_id,
                actor_role=actor_role,
                reason="Validated franchise retentions, purses, and locked retention modifications.",
                metadata_json={"franchise_count": len(franchise_states)},
            )
        )
    return pending_events


def lock_room_retentions(
    db: Session,
    *,
    room_id: uuid.UUID,
    actor_id: str,
    actor_role: str,
) -> SimulationRoomConfig:
    """Validate and permanently lock retentions prior to lot generation / auction readiness."""
    room = db.scalar(
        select(SimulationRoomConfig)
        .where(SimulationRoomConfig.id == room_id)
        .with_for_update()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")
    _assert_controller(room, actor_id, actor_role)
    if room.status not in ("DRAFT", "WAITING"):
        raise RuleConflictError(f"Retentions cannot be locked in room state '{room.status}'.")

    rule_profile = db.scalar(select(RuleProfile).where(RuleProfile.id == room.rule_profile_id))
    assert rule_profile is not None
    pending_events = _lock_retentions_in_tx(
        db,
        room=room,
        rule_profile=rule_profile,
        actor_id=actor_id,
        actor_role=actor_role,
        now=_now_utc(),
    )
    db.commit()
    publish_committed_room_events(pending_events)
    return db.scalar(
        select(SimulationRoomConfig)
        .options(
            joinedload(SimulationRoomConfig.rule_profile).joinedload(RuleProfile.retention_slabs),
            joinedload(SimulationRoomConfig.franchise_states).joinedload(
                SimulationFranchiseState.franchise
            ),
        )
        .where(SimulationRoomConfig.id == room.id)
    )  # type: ignore[return-value]


def _lot_gen_request_hash(
    *,
    include_mode_pool: bool,
    auction_years: list[int] | None,
    player_ids: list[uuid.UUID] | None,
    custom_players: list[dict] | None,
    default_base_price_inr: int,
    limit: int | None,
) -> str:
    payload = {
        "include_mode_pool": include_mode_pool,
        "auction_years": sorted(auction_years) if auction_years is not None else None,
        "player_ids": [str(p) for p in player_ids] if player_ids is not None else None,
        "custom_players": [
            {
                "player_id": str(cp["player_id"]),
                "base_price_inr": cp.get("base_price_inr", default_base_price_inr),
                "is_overseas": cp.get("is_overseas"),
                "player_role": cp.get("player_role"),
            }
            for cp in (custom_players or [])
        ],
        "default_base_price_inr": default_base_price_inr,
        "limit": limit,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def generate_room_lots(
    db: Session,
    *,
    room_id: uuid.UUID,
    actor_id: str,
    actor_role: str,
    include_mode_pool: bool = True,
    auction_years: list[int] | None = None,
    player_ids: list[uuid.UUID] | None = None,
    custom_players: list[dict] | None = None,
    default_base_price_inr: int = 2_000_000,
    limit: int | None = None,
    idempotency_key: str | None = None,
) -> list[SimulationAuctionLot]:
    """Validate and lock retentions, then generate non-retained, duplicate-free simulation lots."""
    if default_base_price_inr < 0:
        raise RuleEngineError("default_base_price_inr cannot be negative.")
    idem_norm = idempotency_key.strip() if idempotency_key and idempotency_key.strip() else None
    req_hash = _lot_gen_request_hash(
        include_mode_pool=include_mode_pool,
        auction_years=auction_years,
        player_ids=player_ids,
        custom_players=custom_players,
        default_base_price_inr=default_base_price_inr,
        limit=limit,
    )

    room = db.scalar(
        select(SimulationRoomConfig)
        .where(SimulationRoomConfig.id == room_id)
        .with_for_update()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")
    _assert_controller(room, actor_id, actor_role)

    if idem_norm is not None:
        existing_receipt = db.scalar(
            select(SimulationLotGenerationReceipt).where(
                SimulationLotGenerationReceipt.room_config_id == room.id,
                SimulationLotGenerationReceipt.idempotency_key == idem_norm,
            )
        )
        if existing_receipt is not None:
            if existing_receipt.request_hash != req_hash:
                raise RuleConflictError(
                    "Lot generation idempotency_key was already used with a different payload."
                )
            receipt_ids = [uuid.UUID(lid) for lid in existing_receipt.created_lot_ids]
            if not receipt_ids:
                return []
            return list(
                db.scalars(
                    select(SimulationAuctionLot)
                    .options(
                        joinedload(SimulationAuctionLot.player),
                        joinedload(SimulationAuctionLot.source_auction_entry),
                        joinedload(SimulationAuctionLot.current_highest_franchise),
                        joinedload(SimulationAuctionLot.winning_franchise),
                    )
                    .where(SimulationAuctionLot.id.in_(receipt_ids))
                    .order_by(SimulationAuctionLot.sequence_number.asc())
                )
                .unique()
                .all()
            )

    if room.status not in ("DRAFT", "WAITING"):
        raise RuleConflictError(f"Auction lots cannot be generated in room state '{room.status}'.")

    mode = db.scalar(select(AuctionMode).where(AuctionMode.id == room.mode_id))
    rule_profile = db.scalar(select(RuleProfile).where(RuleProfile.id == room.rule_profile_id))
    assert mode is not None and rule_profile is not None

    now = _now_utc()
    pending_events = _lock_retentions_in_tx(
        db,
        room=room,
        rule_profile=rule_profile,
        actor_id=actor_id,
        actor_role=actor_role,
        now=now,
    )

    retained_player_ids = set(
        db.scalars(
            select(RetentionChoice.player_id).where(RetentionChoice.room_config_id == room.id)
        ).all()
    )
    existing_lot_player_ids = set(
        db.scalars(
            select(SimulationAuctionLot.player_id).where(
                SimulationAuctionLot.room_config_id == room.id
            )
        ).all()
    )
    next_seq = (
        db.scalar(
            select(func.coalesce(func.max(SimulationAuctionLot.sequence_number), 0)).where(
                SimulationAuctionLot.room_config_id == room.id
            )
        )
        or 0
    ) + 1

    created_lots: list[SimulationAuctionLot] = []
    seen_player_ids = set(existing_lot_player_ids)

    # 1. Explicit custom simulation pool entries (kept distinct from historical registrations).
    for item in custom_players or []:
        pid = uuid.UUID(str(item["player_id"]))
        if pid in retained_player_ids:
            raise RuleConflictError("Retained players cannot enter the auction lot pool.")
        if pid in seen_player_ids:
            raise RuleConflictError(f"Duplicate lot for player '{pid}' is not allowed in this room.")
        player = db.scalar(select(Player).where(Player.id == pid))
        if player is None:
            raise RuleNotFoundError(f"Player '{pid}' not found.")

        bp = int(item.get("base_price_inr", default_base_price_inr))
        if bp < 0:
            raise RuleEngineError("Lot base_price_inr cannot be negative.")
        lot = SimulationAuctionLot(
            room_config_id=room.id,
            player_id=player.id,
            source_auction_entry_id=None,
            pool_origin="custom_simulation",
            is_overseas=bool(
                item.get(
                    "is_overseas",
                    bool(player.nationality_code and player.nationality_code.upper() != "IN"),
                )
            ),
            player_role=item.get("player_role"),
            sequence_number=next_seq,
            base_price_inr=bp,
            lot_status="PENDING",
        )
        db.add(lot)
        created_lots.append(lot)
        seen_player_ids.add(pid)
        next_seq += 1

    # 2. Historical mode pool entries (excluding retained and already-added players).
    if include_mode_pool:
        stmt = (
            select(AuctionPlayerEntry, AuctionEvent, Player)
            .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
            .join(Player, Player.id == AuctionPlayerEntry.player_id)
            .where(
                AuctionEvent.auction_year >= mode.pool_start_year,
                AuctionEvent.auction_year <= mode.pool_end_year,
            )
        )
        if auction_years:
            for yr in auction_years:
                if yr < mode.pool_start_year or yr > mode.pool_end_year:
                    raise RuleEngineError(
                        f"Auction year {yr} is outside {mode.display_name} ({mode.pool_start_year}-{mode.pool_end_year})."
                    )
            stmt = stmt.where(AuctionEvent.auction_year.in_(auction_years))
        if player_ids:
            for pid in player_ids:
                if pid in retained_player_ids:
                    raise RuleConflictError(
                        "Explicitly requested player is already retained in this simulation room."
                    )
                if pid in existing_lot_player_ids:
                    raise RuleConflictError(
                        f"Duplicate lot for player '{pid}' is not allowed in this room."
                    )
            stmt = stmt.where(AuctionPlayerEntry.player_id.in_(player_ids))

        rows = db.execute(
            stmt.order_by(Player.full_name.asc(), AuctionEvent.auction_year.desc())
        ).all()

        # Verify explicit player_ids actually have an auction registration in mode pool (never invent).
        if player_ids:
            found_mode_pids = {row[2].id for row in rows}
            missing = [str(pid) for pid in player_ids if pid not in found_mode_pids]
            if missing:
                raise RuleEngineError(
                    f"Players have no auction registration in {mode.display_name}: {', '.join(missing)}"
                )

        added_from_pool = 0
        for entry, _event, player in rows:
            if player.id in retained_player_ids or player.id in seen_player_ids:
                continue
            bp = entry.base_price_inr if entry.base_price_inr is not None else default_base_price_inr
            lot = SimulationAuctionLot(
                room_config_id=room.id,
                player_id=player.id,
                source_auction_entry_id=entry.id,
                pool_origin="historical_mode_pool",
                is_overseas=bool(
                    player.nationality_code and player.nationality_code.upper() != "IN"
                ),
                player_role=entry.player_category,
                sequence_number=next_seq,
                base_price_inr=bp,
                lot_status="PENDING",
            )
            db.add(lot)
            created_lots.append(lot)
            seen_player_ids.add(player.id)
            next_seq += 1
            added_from_pool += 1
            if limit is not None and added_from_pool >= limit:
                break

    if not created_lots and not existing_lot_player_ids:
        raise RuleEngineError(
            "No eligible auction lots could be generated for the selected room configuration."
        )

    db.flush()
    created_ids = [l.id for l in created_lots]
    if idem_norm is not None:
        db.add(
            SimulationLotGenerationReceipt(
                room_config_id=room.id,
                idempotency_key=idem_norm,
                request_hash=req_hash,
                created_lot_ids=[str(lid) for lid in created_ids],
            )
        )

    pending_events.append(
        append_room_event(
            db,
            room_id=room.id,
            event_type="LOTS_GENERATED",
            from_state=room.status,
            to_state=room.status,
            actor_id=actor_id,
            actor_role=actor_role,
            reason=f"Generated {len(created_lots)} auction lot(s).",
            metadata_json={"lots_created": len(created_lots)},
        )
    )
    db.commit()
    publish_committed_room_events(pending_events)

    if not created_ids:
        return []
    return list(
        db.scalars(
            select(SimulationAuctionLot)
            .options(
                joinedload(SimulationAuctionLot.player),
                joinedload(SimulationAuctionLot.source_auction_entry),
                joinedload(SimulationAuctionLot.current_highest_franchise),
                joinedload(SimulationAuctionLot.winning_franchise),
            )
            .where(SimulationAuctionLot.id.in_(created_ids))
            .order_by(SimulationAuctionLot.sequence_number.asc())
        )
        .unique()
        .all()
    )


def transition_room_state(
    db: Session,
    *,
    room_id: uuid.UUID,
    target_state: str,
    actor_id: str,
    actor_role: str,
    reason: str,
    now_override: datetime | None = None,
) -> SimulationRoomConfig:
    """Enforce server-side room state machine, rule lock, timer pause/resume, and audit logs."""
    target = target_state.strip().upper()
    if target not in ALLOWED_ROOM_TRANSITIONS:
        raise RuleEngineError(f"Unknown room state '{target_state}'.")

    room = db.scalar(
        select(SimulationRoomConfig)
        .where(SimulationRoomConfig.id == room_id)
        .with_for_update()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")
    _assert_controller(room, actor_id, actor_role)

    current = room.status
    if target not in ALLOWED_ROOM_TRANSITIONS[current]:
        raise RuleConflictError(f"Invalid room state transition: {current} -> {target}.")

    rule_profile = db.scalar(select(RuleProfile).where(RuleProfile.id == room.rule_profile_id))
    assert rule_profile is not None
    now = _now_utc(now_override)
    metadata: dict = {}

    if target == "WAITING":
        _assert_rule_profile_usable(room, rule_profile)
        resolve_room_bid_increment_config(room, rule_profile)

    elif target == "READY":
        # Serialize against any concurrent rule-profile / retention-slab mutation before setting rule_locked_at.
        rule_profile = db.scalar(
            select(RuleProfile)
            .where(RuleProfile.id == room.rule_profile_id)
            .with_for_update()
        )
        assert rule_profile is not None
        _assert_rule_profile_usable(room, rule_profile)
        resolve_room_bid_increment_config(room, rule_profile)
        pending_events_ready = _lock_retentions_in_tx(
            db,
            room=room,
            rule_profile=rule_profile,
            actor_id=actor_id,
            actor_role=actor_role,
            now=now,
        )
        lot_count = (
            db.scalar(
                select(func.count(SimulationAuctionLot.id)).where(
                    SimulationAuctionLot.room_config_id == room.id
                )
            )
            or 0
        )
        if lot_count == 0:
            raise RuleConflictError(
                "Room cannot become READY without at least one generated auction lot."
            )
        if room.rule_locked_at is None:
            room.rule_locked_at = now
        metadata["lot_count"] = int(lot_count)

    elif target == "LIVE":
        _assert_rule_profile_usable(room, rule_profile)
        if not room.retentions_locked or room.rule_locked_at is None:
            raise RuleConflictError("Room cannot go LIVE before retentions and rules are locked.")
        if current == "READY":
            room.started_at = room.started_at or now
        elif current == "PAUSED":
            paused_lot = db.scalar(
                select(SimulationAuctionLot)
                .where(
                    SimulationAuctionLot.room_config_id == room.id,
                    SimulationAuctionLot.lot_status == "PAUSED",
                )
                .with_for_update()
            )
            if paused_lot is not None:
                rem_ms = paused_lot.paused_remaining_ms if paused_lot.paused_remaining_ms is not None else 0
                paused_lot.timer_deadline_at = now + timedelta(milliseconds=rem_ms)
                paused_lot.paused_remaining_ms = None
                paused_lot.lot_status = "OPEN"
                metadata["resumed_lot_id"] = str(paused_lot.id)
                metadata["restored_remaining_ms"] = rem_ms
                metadata["timer_resumed_event"] = {
                    "lot_id": str(paused_lot.id),
                    "restored_remaining_ms": rem_ms,
                    "timer_deadline_at": paused_lot.timer_deadline_at.isoformat(),
                }

    elif target == "PAUSED":
        open_lot = db.scalar(
            select(SimulationAuctionLot)
            .where(
                SimulationAuctionLot.room_config_id == room.id,
                SimulationAuctionLot.lot_status == "OPEN",
            )
            .with_for_update()
        )
        if open_lot is not None:
            if open_lot.timer_deadline_at is not None:
                rem_ms = max(0, int((open_lot.timer_deadline_at - now).total_seconds() * 1000))
            else:
                rem_ms = 0
            open_lot.paused_remaining_ms = rem_ms
            open_lot.timer_deadline_at = None
            open_lot.lot_status = "PAUSED"
            metadata["paused_lot_id"] = str(open_lot.id)
            metadata["paused_remaining_ms"] = rem_ms
            metadata["timer_paused_event"] = {
                "lot_id": str(open_lot.id),
                "paused_remaining_ms": rem_ms,
            }

    elif target == "COMPLETED":
        active_lot = db.scalar(
            select(SimulationAuctionLot.id).where(
                SimulationAuctionLot.room_config_id == room.id,
                SimulationAuctionLot.lot_status.in_(("OPEN", "PAUSED")),
            )
        )
        if active_lot is not None:
            raise RuleConflictError(
                "Finalize or close the active OPEN/PAUSED lot before marking room COMPLETED."
            )
        if room.strict_completion_checks:
            pending_count = (
                db.scalar(
                    select(func.count(SimulationAuctionLot.id)).where(
                        SimulationAuctionLot.room_config_id == room.id,
                        SimulationAuctionLot.lot_status == "PENDING",
                    )
                )
                or 0
            )
            if pending_count > 0:
                raise RuleConflictError(
                    f"Cannot complete auction while {pending_count} PENDING lot(s) remain unprocessed."
                )
            states = db.scalars(
                select(SimulationFranchiseState)
                .options(joinedload(SimulationFranchiseState.franchise))
                .where(SimulationFranchiseState.room_config_id == room.id)
            ).unique().all()
            under_min = [
                f"{st.franchise.code} ({st.squad_size}/{rule_profile.min_squad_size})"
                for st in states
                if st.squad_size < rule_profile.min_squad_size
            ]
            if under_min:
                raise RuleConflictError(
                    f"Cannot complete auction cleanly: franchises below min_squad_size ({rule_profile.min_squad_size}): {', '.join(under_min)}."
                )
        room.completed_at = now

    elif target == "CANCELLED":
        unfinished = db.scalars(
            select(SimulationAuctionLot)
            .where(
                SimulationAuctionLot.room_config_id == room.id,
                SimulationAuctionLot.lot_status.in_(("PENDING", "OPEN", "PAUSED")),
            )
            .with_for_update()
        ).all()
        for lot in unfinished:
            lot.lot_status = "WITHDRAWN"
            lot.paused_remaining_ms = None
            lot.closed_at = now
        room.cancelled_at = now
        metadata["withdrawn_lots"] = len(unfinished)
        metadata["cancellation_policy"] = room.cancellation_policy

    room.status = target
    transition_events: list[SimulationRoomEvent] = []
    if target == "READY":
        transition_events.extend(pending_events_ready)  # type: ignore[name-defined]
    if "timer_resumed_event" in metadata:
        res_meta = metadata.pop("timer_resumed_event")
        transition_events.append(
            append_room_event(
                db,
                room_id=room.id,
                event_type="TIMER_RESUMED",
                from_state="PAUSED",
                to_state="OPEN",
                actor_id=actor_id,
                actor_role=actor_role,
                reason=reason.strip() or "Resumed auction lot timer.",
                metadata_json=res_meta,
            )
        )
    if "timer_paused_event" in metadata:
        p_meta = metadata.pop("timer_paused_event")
        transition_events.append(
            append_room_event(
                db,
                room_id=room.id,
                event_type="TIMER_PAUSED",
                from_state="OPEN",
                to_state="PAUSED",
                actor_id=actor_id,
                actor_role=actor_role,
                reason=reason.strip() or "Paused active auction lot timer.",
                metadata_json=p_meta,
            )
        )
    ev_reason = reason.strip() or f"Transitioned {current} -> {target}"
    transition_events.append(
        append_room_event(
            db,
            room_id=room.id,
            event_type="ROOM_STATE_CHANGED",
            from_state=current,
            to_state=target,
            actor_id=actor_id,
            actor_role=actor_role,
            reason=ev_reason,
            metadata_json=metadata,
        )
    )
    if target == "COMPLETED":
        from app.services.auction_analysis import (
            enqueue_completion_analysis_run,
            notify_analysis_worker,
        )

        completed_ev = append_room_event(
            db,
            room_id=room.id,
            event_type="AUCTION_COMPLETED",
            from_state=current,
            to_state=target,
            actor_id=actor_id,
            actor_role=actor_role,
            reason=ev_reason,
            metadata_json=metadata,
        )
        transition_events.append(completed_ev)
        _, analysis_started_ev = enqueue_completion_analysis_run(
            db,
            room=room,
            trigger_event=completed_ev,
            actor_id=actor_id,
        )
        if analysis_started_ev is not None:
            transition_events.append(analysis_started_ev)
    elif target == "CANCELLED":
        transition_events.append(
            append_room_event(
                db,
                room_id=room.id,
                event_type="AUCTION_CANCELLED",
                from_state=current,
                to_state=target,
                actor_id=actor_id,
                actor_role=actor_role,
                reason=ev_reason,
                metadata_json=metadata,
            )
        )
    db.commit()
    publish_committed_room_events(transition_events)
    if target == "COMPLETED":
        notify_analysis_worker()
    return db.scalar(
        select(SimulationRoomConfig)
        .options(
            joinedload(SimulationRoomConfig.rule_profile).joinedload(RuleProfile.retention_slabs),
            joinedload(SimulationRoomConfig.franchise_states).joinedload(
                SimulationFranchiseState.franchise
            ),
        )
        .where(SimulationRoomConfig.id == room.id)
    )  # type: ignore[return-value]


def open_auction_lot(
    db: Session,
    *,
    room_id: uuid.UUID,
    actor_id: str,
    actor_role: str,
    lot_id: uuid.UUID | None = None,
    now_override: datetime | None = None,
) -> SimulationAuctionLot:
    """Open the specified or next PENDING lot while room is LIVE and start persisted countdown."""
    room = db.scalar(
        select(SimulationRoomConfig)
        .where(SimulationRoomConfig.id == room_id)
        .with_for_update()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")
    _assert_controller(room, actor_id, actor_role)
    if room.status != "LIVE":
        raise RuleConflictError(f"Lots can only be opened when room is LIVE (current: {room.status}).")

    existing_active = db.scalar(
        select(SimulationAuctionLot.id).where(
            SimulationAuctionLot.room_config_id == room.id,
            SimulationAuctionLot.lot_status.in_(("OPEN", "PAUSED")),
        )
    )
    if existing_active is not None:
        raise RuleConflictError("Another auction lot is already OPEN or PAUSED in this room.")

    if lot_id is not None:
        lot = db.scalar(
            select(SimulationAuctionLot)
            .where(
                SimulationAuctionLot.id == lot_id,
                SimulationAuctionLot.room_config_id == room.id,
            )
            .with_for_update()
        )
    else:
        lot = db.scalar(
            select(SimulationAuctionLot)
            .where(
                SimulationAuctionLot.room_config_id == room.id,
                SimulationAuctionLot.lot_status == "PENDING",
            )
            .order_by(SimulationAuctionLot.sequence_number.asc())
            .with_for_update()
        )

    if lot is None:
        raise RuleNotFoundError("No PENDING auction lot available to open.")
    if lot.lot_status != "PENDING":
        raise RuleConflictError(f"Lot cannot be opened from status '{lot.lot_status}'.")

    now = _now_utc(now_override)
    deadline = now + timedelta(seconds=room.timer_duration_seconds)
    lot.lot_status = "OPEN"
    lot.opened_at = now
    lot.timer_deadline_at = deadline
    lot.paused_remaining_ms = None

    ev = append_room_event(
        db,
        room_id=room.id,
        event_type="LOT_OPENED",
        from_state="PENDING",
        to_state="OPEN",
        actor_id=actor_id,
        actor_role=actor_role,
        reason=f"Opened lot #{lot.sequence_number} with {room.timer_duration_seconds}s timer.",
        metadata_json={
            "lot_id": str(lot.id),
            "sequence_number": lot.sequence_number,
            "base_price_inr": lot.base_price_inr,
            "timer_deadline_at": deadline.isoformat(),
        },
    )
    db.commit()
    publish_committed_room_events([ev])
    return db.scalar(
        select(SimulationAuctionLot)
        .options(
            joinedload(SimulationAuctionLot.player),
            joinedload(SimulationAuctionLot.source_auction_entry),
            joinedload(SimulationAuctionLot.current_highest_franchise),
            joinedload(SimulationAuctionLot.winning_franchise),
        )
        .where(SimulationAuctionLot.id == lot.id)
    )  # type: ignore[return-value]


def _record_rejected_bid(
    db: Session,
    *,
    room: SimulationRoomConfig,
    lot: SimulationAuctionLot,
    franchise: Franchise,
    f_state: SimulationFranchiseState,
    bid_amount_inr: int,
    actor_id: str,
    idempotency_key: str,
    reason: str,
) -> None:
    """Persist rejected bid audit entry without mutating purse, lot highest bid, or timer."""
    db.add(
        SimulationBid(
            room_config_id=room.id,
            lot_id=lot.id,
            franchise_id=franchise.id,
            franchise_state_id=f_state.id,
            bid_amount_inr=max(0, bid_amount_inr),
            sequence_in_lot=None,
            bid_status="REJECTED",
            rejection_reason=reason,
            actor_id=actor_id,
            idempotency_key=idempotency_key,
        )
    )
    db.commit()


def place_bid(
    db: Session,
    *,
    room_id: uuid.UUID,
    lot_id: uuid.UUID,
    franchise_code: str,
    bid_amount_inr: int,
    actor_id: str,
    actor_role: str,
    idempotency_key: str,
    now_override: datetime | None = None,
) -> SimulationBid:
    """Transactionally validate and accept a bid using consistent Room -> Lot -> Franchise locking."""
    idem_norm = idempotency_key.strip()
    if not idem_norm:
        raise RuleEngineError("idempotency_key is required for all bid submissions.")
    if bid_amount_inr < 0:
        raise RuleEngineError("bid_amount_inr cannot be negative.")

    # Canonical lock order: Room -> Lot -> FranchiseState.
    room = db.scalar(
        select(SimulationRoomConfig)
        .where(SimulationRoomConfig.id == room_id)
        .with_for_update()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")

    # Re-check idempotency key after room lock so concurrent duplicates serialize cleanly.
    existing_bid = db.scalar(
        select(SimulationBid)
        .options(joinedload(SimulationBid.franchise))
        .where(SimulationBid.idempotency_key == idem_norm)
    )
    if existing_bid is not None:
        if existing_bid.room_config_id != room.id or existing_bid.lot_id != lot_id:
            raise RuleConflictError("idempotency_key already belongs to a different lot or room.")
        if existing_bid.bid_status == "REJECTED":
            raise RuleEngineError(existing_bid.rejection_reason or "Bid was rejected.")
        return existing_bid

    lot = db.scalar(
        select(SimulationAuctionLot)
        .where(
            SimulationAuctionLot.id == lot_id,
            SimulationAuctionLot.room_config_id == room.id,
        )
        .with_for_update()
    )
    if lot is None:
        raise RuleNotFoundError("Auction lot not found in this room.")

    franchise = db.scalar(
        select(Franchise).where(Franchise.code == franchise_code.strip().upper())
    )
    if franchise is None:
        raise RuleNotFoundError(f"Franchise '{franchise_code}' not found.")

    f_state = db.scalar(
        select(SimulationFranchiseState)
        .where(
            SimulationFranchiseState.room_config_id == room.id,
            SimulationFranchiseState.franchise_id == franchise.id,
        )
        .with_for_update()
    )
    if f_state is None:
        raise RuleForbiddenError("Franchise is not an active participant in this room.")

    _assert_franchise_bidder(f_state, actor_id, actor_role)

    if room.status != "LIVE":
        raise RuleConflictError(f"Room is '{room.status}', not LIVE.")
    if lot.lot_status != "OPEN":
        raise RuleConflictError(f"Lot is '{lot.lot_status}', not OPEN.")

    rule_profile = db.scalar(select(RuleProfile).where(RuleProfile.id == room.rule_profile_id))
    mode = db.scalar(select(AuctionMode).where(AuctionMode.id == room.mode_id))
    assert rule_profile is not None and mode is not None

    now = _now_utc(now_override)
    rejection: str | None = None
    conflict = False

    if lot.timer_deadline_at is not None and now > lot.timer_deadline_at:
        rejection = "Bidding deadline for this lot has expired."
        conflict = True
    elif lot.current_highest_franchise_id == franchise.id:
        rejection = "Franchise already holds the current highest bid."
        conflict = True
    elif db.scalar(
        select(RetentionChoice.id).where(
            RetentionChoice.room_config_id == room.id,
            RetentionChoice.player_id == lot.player_id,
        )
    ):
        rejection = "Retained players are ineligible for auction bidding."
    elif lot.pool_origin == "historical_mode_pool" and not db.scalar(
        select(AuctionPlayerEntry.id)
        .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
        .where(
            AuctionPlayerEntry.player_id == lot.player_id,
            AuctionEvent.auction_year >= mode.pool_start_year,
            AuctionEvent.auction_year <= mode.pool_end_year,
        )
    ):
        rejection = f"Player lacks auction registration in {mode.display_name}."
    elif f_state.squad_size >= rule_profile.max_squad_size:
        rejection = f"Franchise has reached max_squad_size ({rule_profile.max_squad_size})."
    elif lot.is_overseas and f_state.overseas_count >= rule_profile.max_overseas_players:
        rejection = f"Franchise has reached max_overseas_players ({rule_profile.max_overseas_players})."
    elif bid_amount_inr > f_state.remaining_purse_inr:
        rejection = (
            f"Bid {bid_amount_inr} INR exceeds remaining purse ({f_state.remaining_purse_inr} INR)."
        )
    else:
        inc_config = resolve_room_bid_increment_config(room, rule_profile)
        min_required = compute_minimum_next_bid(lot, inc_config)
        ref_base = (
            lot.current_highest_bid_inr
            if lot.current_highest_bid_inr is not None
            else lot.base_price_inr
        )
        active_step = _resolve_active_increment(ref_base, inc_config)
        if bid_amount_inr < min_required:
            rejection = (
                f"Bid {bid_amount_inr} INR is below minimum allowed bid {min_required} INR."
            )
        elif (bid_amount_inr - ref_base) % active_step != 0:
            rejection = (
                f"Bid {bid_amount_inr} INR is not aligned to increment step {active_step} INR above {ref_base} INR."
            )

    if rejection is not None:
        _record_rejected_bid(
            db,
            room=room,
            lot=lot,
            franchise=franchise,
            f_state=f_state,
            bid_amount_inr=bid_amount_inr,
            actor_id=actor_id,
            idempotency_key=idem_norm,
            reason=rejection,
        )
        if conflict:
            raise RuleConflictError(rejection)
        raise RuleEngineError(rejection)

    # Server-authoritative acceptance and persistence prior to acknowledgment.
    lot.bid_count += 1
    lot.current_highest_bid_inr = bid_amount_inr
    lot.current_highest_franchise_id = franchise.id
    timer_extended = False
    if room.bid_reset_seconds > 0 and lot.timer_deadline_at is not None:
        reset_target = now + timedelta(seconds=room.bid_reset_seconds)
        if reset_target > lot.timer_deadline_at:
            lot.timer_deadline_at = reset_target
            timer_extended = True

    accepted_bid = SimulationBid(
        room_config_id=room.id,
        lot_id=lot.id,
        franchise_id=franchise.id,
        franchise_state_id=f_state.id,
        bid_amount_inr=bid_amount_inr,
        sequence_in_lot=lot.bid_count,
        bid_status="ACCEPTED",
        rejection_reason=None,
        actor_id=actor_id,
        idempotency_key=idem_norm,
    )
    db.add(accepted_bid)
    db.flush()

    inc_config_post = resolve_room_bid_increment_config(room, rule_profile)
    pending_events: list[SimulationRoomEvent] = [
        append_room_event(
            db,
            room_id=room.id,
            event_type="BID_ACCEPTED",
            from_state="OPEN",
            to_state="OPEN",
            actor_id=actor_id,
            actor_role=actor_role,
            reason=f"{franchise.code} bid {bid_amount_inr} INR on lot #{lot.sequence_number}.",
            metadata_json={
                "lot_id": str(lot.id),
                "bid_id": str(accepted_bid.id),
                "franchise_code": franchise.code,
                "bid_amount_inr": bid_amount_inr,
                "bid_count": lot.bid_count,
                "sequence_in_lot": lot.bid_count,
                "min_next_bid_inr": compute_minimum_next_bid(lot, inc_config_post),
                "timer_deadline_at": lot.timer_deadline_at.isoformat() if lot.timer_deadline_at else None,
            },
        )
    ]
    if timer_extended and lot.timer_deadline_at is not None:
        pending_events.append(
            append_room_event(
                db,
                room_id=room.id,
                event_type="TIMER_UPDATED",
                from_state="OPEN",
                to_state="OPEN",
                actor_id=actor_id,
                actor_role="system",
                reason=f"Lot #{lot.sequence_number} countdown reset after late bid.",
                metadata_json={
                    "lot_id": str(lot.id),
                    "timer_deadline_at": lot.timer_deadline_at.isoformat(),
                    "update_reason": "bid_reset_extension",
                },
            )
        )
    db.commit()
    publish_committed_room_events(pending_events)
    return db.scalar(
        select(SimulationBid)
        .options(joinedload(SimulationBid.franchise))
        .where(SimulationBid.id == accepted_bid.id)
    )  # type: ignore[return-value]


def _finalize_lot_in_tx(
    db: Session,
    *,
    room: SimulationRoomConfig,
    lot: SimulationAuctionLot,
    rule_profile: RuleProfile,
    outcome: str,
    actor_id: str,
    actor_role: str,
    reason: str,
    now: datetime,
) -> SimulationRoomEvent:
    """Atomically finalize an OPEN lot as SOLD (with ledger purchase) or UNSOLD."""
    if lot.lot_status != "OPEN":
        raise RuleConflictError(f"Lot is already in status '{lot.lot_status}' and cannot be finalized.")

    if outcome == "SOLD":
        if lot.current_highest_bid_inr is None or lot.current_highest_franchise_id is None:
            raise RuleConflictError("Cannot finalize lot as SOLD without an accepted highest bid.")
        sold_price = lot.current_highest_bid_inr
        f_state = db.scalar(
            select(SimulationFranchiseState)
            .where(
                SimulationFranchiseState.room_config_id == room.id,
                SimulationFranchiseState.franchise_id == lot.current_highest_franchise_id,
            )
            .with_for_update()
        )
        franchise = db.scalar(
            select(Franchise).where(Franchise.id == lot.current_highest_franchise_id)
        )
        player = db.scalar(select(Player).where(Player.id == lot.player_id))
        assert f_state is not None and franchise is not None and player is not None

        _, _, ok = reconcile_franchise_purse(
            db, room_id=room.id, franchise_code=franchise.code
        )
        if not ok:
            raise RuleConflictError("Franchise purse ledger reconciliation failed before purchase.")
        if sold_price > f_state.remaining_purse_inr:
            raise RuleEngineError(
                f"Winning franchise {franchise.code} lacks purse ({f_state.remaining_purse_inr} INR < {sold_price} INR)."
            )
        if f_state.squad_size >= rule_profile.max_squad_size:
            raise RuleEngineError(f"Winning franchise {franchise.code} reached max_squad_size.")
        if lot.is_overseas and f_state.overseas_count >= rule_profile.max_overseas_players:
            raise RuleEngineError(
                f"Winning franchise {franchise.code} reached max_overseas_players."
            )

        f_state.remaining_purse_inr -= sold_price
        f_state.squad_size += 1
        if lot.is_overseas:
            f_state.overseas_count += 1

        lot.lot_status = "SOLD"
        lot.sold_price_inr = sold_price
        lot.winning_franchise_id = franchise.id
        lot.paused_remaining_ms = None
        lot.closed_at = now

        db.add(
            FranchisePurseLedger(
                room_config_id=room.id,
                franchise_state_id=f_state.id,
                entry_type="AUCTION_PURCHASE",
                amount_inr=-sold_price,
                balance_after_inr=f_state.remaining_purse_inr,
                reference_id=lot.id,
                description=f"Lot #{lot.sequence_number} SOLD: {player.full_name} to {franchise.code}",
                idempotency_key=f"purchase:{room.id}:{lot.id}",
            )
        )
        final_ev = append_room_event(
            db,
            room_id=room.id,
            event_type="LOT_SOLD",
            from_state="OPEN",
            to_state="SOLD",
            actor_id=actor_id,
            actor_role=actor_role,
            reason=reason.strip() or f"Lot #{lot.sequence_number} sold to {franchise.code}.",
            metadata_json={
                "lot_id": str(lot.id),
                "winning_franchise_code": franchise.code,
                "sold_price_inr": sold_price,
            },
        )
    elif outcome == "UNSOLD":
        if lot.current_highest_bid_inr is not None:
            raise RuleConflictError(
                "Lot with an accepted highest bid cannot be finalized as UNSOLD."
            )
        lot.lot_status = "UNSOLD"
        lot.sold_price_inr = None
        lot.winning_franchise_id = None
        lot.paused_remaining_ms = None
        lot.closed_at = now
        final_ev = append_room_event(
            db,
            room_id=room.id,
            event_type="LOT_UNSOLD",
            from_state="OPEN",
            to_state="UNSOLD",
            actor_id=actor_id,
            actor_role=actor_role,
            reason=reason.strip() or f"Lot #{lot.sequence_number} marked UNSOLD.",
            metadata_json={"lot_id": str(lot.id)},
        )
    else:
        raise RuleEngineError(f"Unsupported lot finalization outcome '{outcome}'.")

    return final_ev


def finalize_auction_lot(
    db: Session,
    *,
    room_id: uuid.UUID,
    lot_id: uuid.UUID,
    outcome: str,
    actor_id: str,
    actor_role: str,
    reason: str = "",
    now_override: datetime | None = None,
) -> SimulationAuctionLot:
    """Authorized controller transition finalizing an OPEN lot as SOLD or UNSOLD."""
    room = db.scalar(
        select(SimulationRoomConfig)
        .where(SimulationRoomConfig.id == room_id)
        .with_for_update()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")
    _assert_controller(room, actor_id, actor_role)
    if room.status != "LIVE":
        raise RuleConflictError(f"Lots can only be finalized while room is LIVE (current: {room.status}).")

    lot = db.scalar(
        select(SimulationAuctionLot)
        .where(
            SimulationAuctionLot.id == lot_id,
            SimulationAuctionLot.room_config_id == room.id,
        )
        .with_for_update()
    )
    if lot is None:
        raise RuleNotFoundError("Auction lot not found in this room.")

    rule_profile = db.scalar(select(RuleProfile).where(RuleProfile.id == room.rule_profile_id))
    assert rule_profile is not None

    final_ev = _finalize_lot_in_tx(
        db,
        room=room,
        lot=lot,
        rule_profile=rule_profile,
        outcome=outcome.strip().upper(),
        actor_id=actor_id,
        actor_role=actor_role,
        reason=reason,
        now=_now_utc(now_override),
    )
    db.commit()
    publish_committed_room_events([final_ev])
    return db.scalar(
        select(SimulationAuctionLot)
        .options(
            joinedload(SimulationAuctionLot.player),
            joinedload(SimulationAuctionLot.source_auction_entry),
            joinedload(SimulationAuctionLot.current_highest_franchise),
            joinedload(SimulationAuctionLot.winning_franchise),
        )
        .where(SimulationAuctionLot.id == lot.id)
    )  # type: ignore[return-value]


def process_lot_timeout(
    db: Session,
    *,
    room_id: uuid.UUID,
    lot_id: uuid.UUID,
    actor_id: str,
    actor_role: str,
    now_override: datetime | None = None,
) -> SimulationAuctionLot:
    """Process persisted server deadline expiry into SOLD (if bids exist) or UNSOLD."""
    room = db.scalar(
        select(SimulationRoomConfig)
        .where(SimulationRoomConfig.id == room_id)
        .with_for_update()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")
    _assert_controller(room, actor_id, actor_role)
    if room.status != "LIVE":
        raise RuleConflictError(f"Timeout cannot process while room is '{room.status}'.")

    lot = db.scalar(
        select(SimulationAuctionLot)
        .where(
            SimulationAuctionLot.id == lot_id,
            SimulationAuctionLot.room_config_id == room.id,
        )
        .with_for_update()
    )
    if lot is None:
        raise RuleNotFoundError("Auction lot not found in this room.")
    if lot.lot_status != "OPEN":
        raise RuleConflictError(f"Lot is already in status '{lot.lot_status}'.")

    now = _now_utc(now_override)
    if lot.timer_deadline_at is None or now < lot.timer_deadline_at:
        raise RuleConflictError("Lot timer deadline has not elapsed yet.")

    rule_profile = db.scalar(select(RuleProfile).where(RuleProfile.id == room.rule_profile_id))
    assert rule_profile is not None

    timeout_ev = append_room_event(
        db,
        room_id=room.id,
        event_type="LOT_TIMEOUT",
        from_state="OPEN",
        to_state="OPEN",
        actor_id=actor_id,
        actor_role=actor_role,
        reason=f"Timer expired on lot #{lot.sequence_number}.",
        metadata_json={
            "lot_id": str(lot.id),
            "deadline": lot.timer_deadline_at.isoformat(),
            "processed_at": now.isoformat(),
        },
    )
    outcome = "SOLD" if lot.current_highest_bid_inr is not None else "UNSOLD"
    final_ev = _finalize_lot_in_tx(
        db,
        room=room,
        lot=lot,
        rule_profile=rule_profile,
        outcome=outcome,
        actor_id=actor_id,
        actor_role=actor_role,
        reason=f"Timeout finalization ({outcome})",
        now=now,
    )
    db.commit()
    publish_committed_room_events([timeout_ev, final_ev])
    return db.scalar(
        select(SimulationAuctionLot)
        .options(
            joinedload(SimulationAuctionLot.player),
            joinedload(SimulationAuctionLot.source_auction_entry),
            joinedload(SimulationAuctionLot.current_highest_franchise),
            joinedload(SimulationAuctionLot.winning_franchise),
        )
        .where(SimulationAuctionLot.id == lot.id)
    )  # type: ignore[return-value]


def recover_auction_lot(
    db: Session,
    *,
    room_id: uuid.UUID,
    lot_id: uuid.UUID,
    action: str,
    actor_id: str,
    actor_role: str = "controller",
    reason: str = "",
    now_override: datetime | None = None,
) -> SimulationAuctionLot:
    """Safely recover an unfinalizable OPEN/PAUSED lot with a winning bid without converting to UNSOLD."""
    action_norm = action.strip().upper()
    if action_norm not in ("REOPEN_PENDING", "WITHDRAW"):
        raise RuleEngineError("Recovery action must be 'REOPEN_PENDING' or 'WITHDRAW'.")
    if not reason.strip():
        raise RuleEngineError("Recovery reason is required for audit trail.")

    room = db.scalar(
        select(SimulationRoomConfig)
        .where(SimulationRoomConfig.id == room_id)
        .with_for_update()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")
    _assert_controller(room, actor_id, actor_role)
    if room.status not in ("LIVE", "PAUSED"):
        raise RuleConflictError(f"Recovery only applies when room is LIVE or PAUSED (current: {room.status}).")

    lot = db.scalar(
        select(SimulationAuctionLot)
        .where(
            SimulationAuctionLot.id == lot_id,
            SimulationAuctionLot.room_config_id == room.id,
        )
        .with_for_update()
    )
    if lot is None:
        raise RuleNotFoundError("Auction lot not found in this room.")
    if lot.lot_status not in ("OPEN", "PAUSED"):
        raise RuleConflictError(f"Lot status '{lot.lot_status}' cannot be recovered.")
    if lot.current_highest_bid_inr is None or lot.current_highest_franchise_id is None:
        raise RuleConflictError(
            "Lot has no winning bid; finalize as UNSOLD cleanly instead of recovery."
        )

    rule_profile = db.scalar(select(RuleProfile).where(RuleProfile.id == room.rule_profile_id))
    winner_state = db.scalar(
        select(SimulationFranchiseState)
        .where(
            SimulationFranchiseState.room_config_id == room.id,
            SimulationFranchiseState.franchise_id == lot.current_highest_franchise_id,
        )
        .with_for_update()
    )
    winner_franchise = db.scalar(
        select(Franchise).where(Franchise.id == lot.current_highest_franchise_id)
    )
    assert rule_profile is not None and winner_state is not None and winner_franchise is not None

    _, _, ok = reconcile_franchise_purse(
        db, room_id=room.id, franchise_code=winner_franchise.code
    )
    is_finalizable = (
        ok
        and lot.current_highest_bid_inr <= winner_state.remaining_purse_inr
        and winner_state.squad_size < rule_profile.max_squad_size
        and (not lot.is_overseas or winner_state.overseas_count < rule_profile.max_overseas_players)
    )
    if is_finalizable:
        raise RuleConflictError(
            "Winning bid satisfies all financial and squad constraints; finalize as SOLD instead of voiding."
        )

    now = _now_utc(now_override)
    prev_state = lot.lot_status
    prev_bid = lot.current_highest_bid_inr
    prev_fcode = winner_franchise.code

    lot.current_highest_bid_inr = None
    lot.current_highest_franchise_id = None
    lot.timer_deadline_at = None
    lot.paused_remaining_ms = None
    if action_norm == "WITHDRAW":
        lot.lot_status = "WITHDRAWN"
        lot.closed_at = now
    else:
        lot.lot_status = "PENDING"
        lot.opened_at = None

    rec_ev = append_room_event(
        db,
        room_id=room.id,
        event_type="LOT_RECOVERED",
        from_state=prev_state,
        to_state=lot.lot_status,
        actor_id=actor_id,
        actor_role=actor_role,
        reason=reason.strip(),
        metadata_json={
            "lot_id": str(lot.id),
            "action": action_norm,
            "previous_highest_bid_inr": prev_bid,
            "previous_highest_franchise_code": prev_fcode,
        },
    )
    db.commit()
    publish_committed_room_events([rec_ev])
    return db.scalar(
        select(SimulationAuctionLot)
        .options(
            joinedload(SimulationAuctionLot.player),
            joinedload(SimulationAuctionLot.source_auction_entry),
            joinedload(SimulationAuctionLot.current_highest_franchise),
            joinedload(SimulationAuctionLot.winning_franchise),
        )
        .where(SimulationAuctionLot.id == lot.id)
    )  # type: ignore[return-value]


def process_due_lot_timeouts(
    db: Session,
    *,
    now_override: datetime | None = None,
    batch_limit: int = 25,
) -> list[uuid.UUID]:
    """Poll expired OPEN lots in LIVE rooms using FOR UPDATE SKIP LOCKED while preserving Room->Lot order."""
    now = _now_utc(now_override)
    candidates = db.execute(
        select(SimulationAuctionLot.id, SimulationAuctionLot.room_config_id)
        .join(SimulationRoomConfig, SimulationRoomConfig.id == SimulationAuctionLot.room_config_id)
        .where(
            SimulationRoomConfig.status == "LIVE",
            SimulationAuctionLot.lot_status == "OPEN",
            SimulationAuctionLot.timer_deadline_at.is_not(None),
            SimulationAuctionLot.timer_deadline_at <= now,
        )
        .order_by(SimulationAuctionLot.timer_deadline_at.asc())
        .limit(batch_limit)
    ).all()

    finalized_ids: list[uuid.UUID] = []
    for cand_lot_id, cand_room_id in candidates:
        # Canonical lock order: Room (SKIP LOCKED so concurrent workers don't block) -> Lot -> FranchiseState.
        room = db.scalar(
            select(SimulationRoomConfig)
            .where(SimulationRoomConfig.id == cand_room_id)
            .with_for_update(skip_locked=True)
        )
        if room is None or room.status != "LIVE":
            db.rollback()
            continue

        lot = db.scalar(
            select(SimulationAuctionLot)
            .where(
                SimulationAuctionLot.id == cand_lot_id,
                SimulationAuctionLot.room_config_id == room.id,
            )
            .with_for_update(skip_locked=True)
        )
        if (
            lot is None
            or lot.lot_status != "OPEN"
            or lot.timer_deadline_at is None
            or now < lot.timer_deadline_at
        ):
            db.rollback()
            continue

        rule_profile = db.scalar(select(RuleProfile).where(RuleProfile.id == room.rule_profile_id))
        assert rule_profile is not None
        timeout_ev = append_room_event(
            db,
            room_id=room.id,
            event_type="LOT_TIMEOUT",
            from_state="OPEN",
            to_state="OPEN",
            actor_id="system:timeout-worker",
            actor_role="system",
            reason=f"Automated timeout sweep expired lot #{lot.sequence_number}.",
            metadata_json={
                "lot_id": str(lot.id),
                "deadline": lot.timer_deadline_at.isoformat(),
                "processed_at": now.isoformat(),
            },
        )
        outcome = "SOLD" if lot.current_highest_bid_inr is not None else "UNSOLD"
        final_ev = _finalize_lot_in_tx(
            db,
            room=room,
            lot=lot,
            rule_profile=rule_profile,
            outcome=outcome,
            actor_id="system:timeout-worker",
            actor_role="system",
            reason=f"Automated timeout finalization ({outcome})",
            now=now,
        )
        db.commit()
        publish_committed_room_events([timeout_ev, final_ev])
        finalized_ids.append(lot.id)

    return finalized_ids
