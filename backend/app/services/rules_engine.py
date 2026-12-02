from datetime import datetime, timezone
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.models import (
    AuctionEvent,
    AuctionMode,
    AuctionModeFranchise,
    AuctionPlayerEntry,
    Franchise,
    FranchisePurseLedger,
    Player,
    RetentionChoice,
    RetentionSlab,
    RuleProfile,
    Season,
    SimulationAuctionLot,
    SimulationFranchiseState,
    SimulationRoomConfig,
    SimulationRoomEvent,
    SimulationRoomMembership,
)
from app.realtime.publisher import append_room_event, publish_committed_room_events


DEFAULT_SIMULATION_BID_INCREMENT_CONFIG: dict = {
    "schedule_origin": "configurable_simulation_default",
    "historical_accuracy_claimed": False,
    "tiers": [
        {"up_to_inr": 10_000_000, "increment_inr": 500_000},
        {"up_to_inr": 50_000_000, "increment_inr": 2_500_000},
        {"up_to_inr": None, "increment_inr": 5_000_000},
    ],
}


class RuleEngineError(ValueError):
    """Base error for Phase 3/4 rule validation, room state, and bidding operations."""


class RuleNotFoundError(RuleEngineError):
    """Raised when a requested season, mode, rule profile, room, lot, or player does not exist."""


class RuleConflictError(RuleEngineError):
    """Raised on duplicate entities, invalid state transitions, or locked states."""


class RuleForbiddenError(RuleEngineError):
    """Raised when an unauthorized actor attempts a controller or franchise action."""


class RuleUnauthorizedError(RuleEngineError):
    """Raised when unauthenticated access is attempted on a protected resource."""


def validate_bid_increment_config(config: dict) -> dict:
    """Validate configurable auction bid increment tiers using exact integer INR."""
    tiers = config.get("tiers")
    if not isinstance(tiers, list) or not tiers:
        raise RuleEngineError("bid_increment_config.tiers must be a non-empty list.")

    normalized_tiers: list[dict] = []
    prev_cap = 0
    saw_open_top = False
    for idx, tier in enumerate(tiers):
        if not isinstance(tier, dict):
            raise RuleEngineError("Each bid increment tier must be an object.")
        inc = tier.get("increment_inr")
        up_to = tier.get("up_to_inr")
        if not isinstance(inc, int) or isinstance(inc, bool) or inc <= 0:
            raise RuleEngineError(f"Tier {idx + 1} increment_inr must be a positive integer.")
        if saw_open_top:
            raise RuleEngineError("Open-ended tier (up_to_inr=null) must be the final tier.")
        if up_to is None:
            saw_open_top = True
        else:
            if not isinstance(up_to, int) or isinstance(up_to, bool) or up_to <= 0:
                raise RuleEngineError(f"Tier {idx + 1} up_to_inr must be a positive integer or null.")
            if up_to <= prev_cap:
                raise RuleEngineError("Bid increment tier up_to_inr thresholds must strictly increase.")
            prev_cap = up_to
        normalized_tiers.append({"up_to_inr": up_to, "increment_inr": inc})

    if not saw_open_top:
        raise RuleEngineError("Final bid increment tier must specify up_to_inr=null.")

    return {
        "schedule_origin": str(config.get("schedule_origin") or "custom_simulation_schedule"),
        "historical_accuracy_claimed": bool(config.get("historical_accuracy_claimed", False)),
        "tiers": normalized_tiers,
    }


def validate_rule_configuration(
    season: Season,
    purse_cap_inr: int,
    min_squad_size: int,
    max_squad_size: int,
    max_overseas_players: int,
    playing_xi_size: int,
    max_overseas_in_xi: int,
    max_retentions: int,
    max_capped_retentions: int | None,
    max_uncapped_retentions: int | None,
    max_overseas_retentions: int | None,
    max_rtm_cards: int,
    rtm_enabled: bool,
    status: str,
    source_status: str,
    slabs: list[dict],
) -> None:
    """Validate season rule profile constraints, provisional 2027 rules, and integer INR slabs."""
    if purse_cap_inr <= 0:
        raise RuleEngineError("purse_cap_inr must be positive integer INR.")
    if min_squad_size < 11:
        raise RuleEngineError("min_squad_size must be at least 11.")
    if max_squad_size < min_squad_size:
        raise RuleEngineError("max_squad_size must be >= min_squad_size.")
    if max_overseas_players < 0 or max_overseas_players > max_squad_size:
        raise RuleEngineError("max_overseas_players must be between 0 and max_squad_size.")
    if playing_xi_size != 11:
        raise RuleEngineError("playing_xi_size must equal 11.")
    if max_overseas_in_xi < 0 or max_overseas_in_xi > playing_xi_size:
        raise RuleEngineError("max_overseas_in_xi must be between 0 and playing_xi_size.")
    if max_retentions < 0 or max_retentions > max_squad_size:
        raise RuleEngineError("max_retentions must be between 0 and max_squad_size.")
    if max_rtm_cards < 0 or (not rtm_enabled and max_rtm_cards > 0):
        raise RuleEngineError("max_rtm_cards must be 0 when rtm_enabled is false.")
    for cap_name, cap_val in [
        ("max_capped_retentions", max_capped_retentions),
        ("max_uncapped_retentions", max_uncapped_retentions),
        ("max_overseas_retentions", max_overseas_retentions),
    ]:
        if cap_val is not None and (cap_val < 0 or cap_val > max_retentions):
            raise RuleEngineError(f"{cap_name} must be between 0 and max_retentions.")

    if season.status == "provisional":
        if status == "published" or source_status == "VERIFIED":
            raise RuleEngineError(
                "Provisional 2027 season rules cannot be marked published or VERIFIED."
            )

    seen_slots: set[tuple[int, str]] = set()
    slot_min_costs: dict[int, int] = {}
    for slab in slabs:
        slot = int(slab["slot_order"])
        cat = str(slab.get("player_category", "any")).lower()
        deduction = int(slab["deduction_inr"])
        if slot < 1 or (max_retentions > 0 and slot > max_retentions):
            raise RuleEngineError(f"Retention slab slot_order {slot} exceeds max_retentions.")
        if max_retentions == 0:
            raise RuleEngineError("Cannot configure retention slabs when max_retentions is 0.")
        if deduction < 0:
            raise RuleEngineError("Retention slab deduction_inr cannot be negative.")
        if (slot, cat) in seen_slots:
            raise RuleConflictError(f"Duplicate retention slab for slot {slot}, category {cat}.")
        seen_slots.add((slot, cat))
        if slot not in slot_min_costs or deduction < slot_min_costs[slot]:
            slot_min_costs[slot] = deduction

    if sum(slot_min_costs.values()) > purse_cap_inr:
        raise RuleEngineError(
            "Combined minimum retention slab deductions exceed purse_cap_inr."
        )


def create_rule_profile_version(
    db: Session,
    *,
    season_id: uuid.UUID,
    mode_code: str | None,
    name: str,
    is_simulation_preset: bool,
    purse_cap_inr: int,
    min_squad_size: int,
    max_squad_size: int,
    max_overseas_players: int,
    playing_xi_size: int,
    max_overseas_in_xi: int,
    max_retentions: int,
    max_capped_retentions: int | None,
    max_uncapped_retentions: int | None,
    max_overseas_retentions: int | None,
    max_rtm_cards: int,
    rtm_enabled: bool,
    status: str,
    source_status: str,
    config_json: dict,
    slabs: list[dict],
) -> RuleProfile:
    """Create a new versioned RuleProfile with validated constraints and retention slabs."""
    season = db.scalar(select(Season).where(Season.id == season_id))
    if season is None:
        raise RuleNotFoundError("Season not found.")

    mode = None
    if mode_code is not None:
        mode = db.scalar(select(AuctionMode).where(AuctionMode.code == mode_code.strip().lower()))
        if mode is None:
            raise RuleNotFoundError(f"Auction mode '{mode_code}' not found.")

    validate_rule_configuration(
        season=season,
        purse_cap_inr=purse_cap_inr,
        min_squad_size=min_squad_size,
        max_squad_size=max_squad_size,
        max_overseas_players=max_overseas_players,
        playing_xi_size=playing_xi_size,
        max_overseas_in_xi=max_overseas_in_xi,
        max_retentions=max_retentions,
        max_capped_retentions=max_capped_retentions,
        max_uncapped_retentions=max_uncapped_retentions,
        max_overseas_retentions=max_overseas_retentions,
        max_rtm_cards=max_rtm_cards,
        rtm_enabled=rtm_enabled,
        status=status,
        source_status=source_status,
        slabs=slabs,
    )

    max_ver = db.scalar(
        select(func.max(RuleProfile.version)).where(RuleProfile.season_id == season.id)
    )
    next_version = int(max_ver or 0) + 1

    profile = RuleProfile(
        season_id=season.id,
        mode_id=mode.id if mode else None,
        version=next_version,
        name=name.strip(),
        is_simulation_preset=is_simulation_preset,
        purse_cap_inr=purse_cap_inr,
        min_squad_size=min_squad_size,
        max_squad_size=max_squad_size,
        max_overseas_players=max_overseas_players,
        playing_xi_size=playing_xi_size,
        max_overseas_in_xi=max_overseas_in_xi,
        max_retentions=max_retentions,
        max_capped_retentions=max_capped_retentions,
        max_uncapped_retentions=max_uncapped_retentions,
        max_overseas_retentions=max_overseas_retentions,
        max_rtm_cards=max_rtm_cards,
        rtm_enabled=rtm_enabled,
        config_json=config_json,
        # Insert as draft until child retention slabs are flushed, then mark published.
        status="draft" if status == "published" else status,
        source_status=source_status,
        published_at=None,
    )
    db.add(profile)
    db.flush()

    for slab in slabs:
        db.add(
            RetentionSlab(
                rule_profile_id=profile.id,
                slot_order=int(slab["slot_order"]),
                player_category=str(slab.get("player_category", "any")).lower(),
                deduction_inr=int(slab["deduction_inr"]),
                min_priority=int(slab.get("min_priority", 1)),
            )
        )
    db.flush()

    if status == "published":
        profile.status = "published"
        profile.published_at = datetime.now(timezone.utc)

    db.commit()
    return db.scalar(
        select(RuleProfile)
        .options(joinedload(RuleProfile.retention_slabs))
        .where(RuleProfile.id == profile.id)
    )  # type: ignore[return-value]


def create_simulation_room_config(
    db: Session,
    *,
    room_code: str,
    name: str,
    mode_code: str,
    rule_profile_id: uuid.UUID,
    controller_id: str = "host-controller",
    is_private: bool = False,
    strict_completion_checks: bool = True,
    cancellation_policy: str = "settle_executed_withdraw_pending",
    allow_provisional_rules: bool = False,
    timer_duration_seconds: int = 30,
    bid_reset_seconds: int = 10,
    bid_increment_config: dict | None = None,
    franchise_assignments: dict[str, str] | None = None,
    scoring_profile_name: str | None = None,
    scoring_profile_version: int | None = None,
) -> SimulationRoomConfig:
    """Bind a mode and rule profile version to a simulation room and credit initial franchise purses."""
    normalized_code = room_code.strip().upper()
    if db.scalar(select(SimulationRoomConfig.id).where(SimulationRoomConfig.room_code == normalized_code)):
        raise RuleConflictError(f"Simulation room '{normalized_code}' already exists.")

    if timer_duration_seconds < 5:
        raise RuleEngineError("timer_duration_seconds must be at least 5 seconds.")
    if bid_reset_seconds < 0:
        raise RuleEngineError("bid_reset_seconds cannot be negative.")

    validated_increments = (
        validate_bid_increment_config(bid_increment_config)
        if bid_increment_config is not None
        else None
    )

    mode = db.scalar(select(AuctionMode).where(AuctionMode.code == mode_code.strip().lower()))
    if mode is None:
        raise RuleNotFoundError(f"Auction mode '{mode_code}' not found.")

    rule_profile = db.scalar(select(RuleProfile).where(RuleProfile.id == rule_profile_id))
    if rule_profile is None:
        raise RuleNotFoundError("RuleProfile not found.")
    if rule_profile.status == "archived":
        raise RuleEngineError("Archived rule profile cannot be selected for a new room.")

    from app.services.auction_analysis import resolve_scoring_profile

    scoring_profile = resolve_scoring_profile(
        db,
        profile_name=scoring_profile_name,
        profile_version=scoring_profile_version,
    )

    mode_franchises = db.scalars(
        select(AuctionModeFranchise)
        .options(joinedload(AuctionModeFranchise.franchise))
        .where(
            AuctionModeFranchise.mode_id == mode.id,
            AuctionModeFranchise.is_active.is_(True),
        )
        .order_by(AuctionModeFranchise.display_order.asc())
    ).all()
    if len(mode_franchises) != 10:
        raise RuleEngineError(f"Mode '{mode.code}' must have 10 active simulation franchises.")

    assignments = {
        str(k).strip().upper(): str(v).strip()
        for k, v in (franchise_assignments or {}).items()
        if str(v).strip()
    }
    norm_controller = controller_id.strip() or "host-controller"

    room = SimulationRoomConfig(
        room_code=normalized_code,
        name=name.strip(),
        mode_id=mode.id,
        rule_profile_id=rule_profile.id,
        scoring_profile_id=scoring_profile.id,
        status="DRAFT",
        controller_id=norm_controller,
        is_private=is_private,
        strict_completion_checks=strict_completion_checks,
        cancellation_policy=cancellation_policy.strip() or "settle_executed_withdraw_pending",
        allow_provisional_rules=allow_provisional_rules,
        retentions_locked=False,
        timer_duration_seconds=timer_duration_seconds,
        bid_reset_seconds=bid_reset_seconds,
        bid_increment_config=validated_increments,
    )
    db.add(room)
    db.flush()

    db.add(
        SimulationRoomMembership(
            room_config_id=room.id,
            user_id=norm_controller,
            member_role="controller",
            franchise_id=None,
            invited_by=norm_controller,
        )
    )
    registered_members: set[str] = {norm_controller}

    initial_rtm = rule_profile.max_rtm_cards if rule_profile.rtm_enabled else 0
    for mf in mode_franchises:
        f_code = mf.franchise.code
        actor_id = assignments.get(f_code, f"franchise:{f_code}")
        f_state = SimulationFranchiseState(
            room_config_id=room.id,
            franchise_id=mf.franchise_id,
            authorized_actor_id=actor_id,
            initial_purse_inr=rule_profile.purse_cap_inr,
            remaining_purse_inr=rule_profile.purse_cap_inr,
            retentions_used=0,
            squad_size=0,
            overseas_count=0,
            rtm_cards_remaining=initial_rtm,
        )
        db.add(f_state)
        db.flush()

        if f_code in assignments and actor_id not in registered_members:
            db.add(
                SimulationRoomMembership(
                    room_config_id=room.id,
                    user_id=actor_id,
                    member_role="participant",
                    franchise_id=mf.franchise_id,
                    invited_by=norm_controller,
                )
            )
            registered_members.add(actor_id)

        db.add(
            FranchisePurseLedger(
                room_config_id=room.id,
                franchise_state_id=f_state.id,
                entry_type="INITIAL_PURSE_CREDIT",
                amount_inr=rule_profile.purse_cap_inr,
                balance_after_inr=rule_profile.purse_cap_inr,
                reference_id=rule_profile.id,
                description=f"Initial purse allocation under {rule_profile.name} v{rule_profile.version}",
                idempotency_key=f"init:{room.id}:{mf.franchise_id}",
            )
        )

    created_ev = append_room_event(
        db,
        room_id=room.id,
        event_type="ROOM_CREATED",
        from_state=None,
        to_state="DRAFT",
        actor_id=norm_controller,
        actor_role="controller",
        reason="Simulation room initialized in DRAFT state.",
        metadata_json={"rule_profile_id": str(rule_profile.id), "mode_code": mode.code},
    )

    db.commit()
    publish_committed_room_events([created_ev])
    return db.scalar(
        select(SimulationRoomConfig)
        .options(
            joinedload(SimulationRoomConfig.mode),
            joinedload(SimulationRoomConfig.rule_profile).joinedload(RuleProfile.retention_slabs),
            joinedload(SimulationRoomConfig.franchise_states).joinedload(
                SimulationFranchiseState.franchise
            ),
        )
        .where(SimulationRoomConfig.id == room.id)
    )  # type: ignore[return-value]


def _resolve_retention_cost(
    db: Session,
    rule_profile: RuleProfile,
    slot_order: int,
    player_category: str,
    custom_deduction_inr: int | None,
) -> int:
    if custom_deduction_inr is not None:
        if custom_deduction_inr < 0:
            raise RuleEngineError("deduction_inr cannot be negative.")
        return custom_deduction_inr

    slabs = db.scalars(
        select(RetentionSlab).where(
            RetentionSlab.rule_profile_id == rule_profile.id,
            RetentionSlab.slot_order == slot_order,
        )
    ).all()
    by_cat = {s.player_category: s for s in slabs}
    matched = by_cat.get(player_category) or by_cat.get("any")
    if matched is not None:
        return matched.deduction_inr

    # Fallback: use uncapped/any slot 1 slab if defined for multiple uncapped slots
    if player_category == "uncapped":
        uncapped_slabs = db.scalars(
            select(RetentionSlab)
            .where(
                RetentionSlab.rule_profile_id == rule_profile.id,
                RetentionSlab.player_category == "uncapped",
            )
            .order_by(RetentionSlab.slot_order.asc())
        ).all()
        if uncapped_slabs:
            return uncapped_slabs[-1].deduction_inr

    raise RuleEngineError(
        f"No retention price slab configured for slot {slot_order} ({player_category}); supply custom_deduction_inr."
    )


def apply_retention_choice(
    db: Session,
    *,
    room_id: uuid.UUID,
    franchise_code: str,
    player_id: uuid.UUID,
    slot_order: int,
    retention_priority: int = 1,
    player_category: str = "any",
    is_overseas: bool = False,
    custom_deduction_inr: int | None = None,
    idempotency_key: str | None = None,
    notes: str | None = None,
    actor_id: str | None = None,
) -> RetentionChoice:
    """Transactionally validate and apply a retention choice, writing an immutable ledger entry."""
    effective_key = idempotency_key.strip() if idempotency_key and idempotency_key.strip() else None
    if effective_key:
        existing_ledger = db.scalar(
            select(FranchisePurseLedger).where(
                FranchisePurseLedger.idempotency_key == effective_key
            )
        )
        if existing_ledger and existing_ledger.reference_id:
            existing_choice = db.scalar(
                select(RetentionChoice).where(RetentionChoice.id == existing_ledger.reference_id)
            )
            if existing_choice is not None:
                return existing_choice

    # Serialize writes across franchises inside this room before reading state or slot availability.
    room = db.scalar(
        select(SimulationRoomConfig)
        .where(SimulationRoomConfig.id == room_id)
        .with_for_update()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")
    if room.status not in ("DRAFT", "WAITING") or room.retentions_locked:
        raise RuleConflictError(
            f"Retentions cannot be modified when room status is '{room.status}' (retentions_locked={room.retentions_locked})."
        )

    rule_profile = db.scalar(select(RuleProfile).where(RuleProfile.id == room.rule_profile_id))
    assert rule_profile is not None

    # Re-check idempotency key after acquiring the room row lock so concurrent duplicates return cleanly.
    if effective_key:
        existing_ledger = db.scalar(
            select(FranchisePurseLedger).where(
                FranchisePurseLedger.idempotency_key == effective_key
            )
        )
        if existing_ledger:
            if existing_ledger.reference_id:
                existing_choice = db.scalar(
                    select(RetentionChoice).where(RetentionChoice.id == existing_ledger.reference_id)
                )
                if existing_choice is not None:
                    return existing_choice
            raise RuleConflictError(
                "Idempotency key already used for a retention transaction that was subsequently released."
            )

    franchise = db.scalar(
        select(Franchise).where(Franchise.code == franchise_code.strip().upper())
    )
    if franchise is None:
        raise RuleNotFoundError(f"Franchise '{franchise_code}' not found.")

    player = db.scalar(select(Player).where(Player.id == player_id))
    if player is None:
        raise RuleNotFoundError("Player not found.")

    f_state = db.scalar(
        select(SimulationFranchiseState)
        .where(
            SimulationFranchiseState.room_config_id == room.id,
            SimulationFranchiseState.franchise_id == franchise.id,
        )
        .with_for_update()
    )
    if f_state is None:
        raise RuleNotFoundError("Franchise is not active in this simulation room.")

    if actor_id is not None and actor_id.strip() not in (
        room.controller_id,
        f_state.authorized_actor_id,
    ):
        raise RuleForbiddenError(
            "Only the room controller or assigned franchise participant may retain players for this franchise."
        )

    cat_norm = player_category.strip().lower()
    if cat_norm not in {"any", "capped", "uncapped", "overseas", "indian"}:
        raise RuleEngineError(f"Invalid player_category '{player_category}'.")
    if cat_norm == "indian" and is_overseas:
        raise RuleEngineError("Overseas player cannot use the 'indian' retention category.")
    if cat_norm == "overseas" and not is_overseas:
        raise RuleEngineError("Player using the 'overseas' retention category must set is_overseas=true.")

    if slot_order < 1 or slot_order > rule_profile.max_retentions:
        raise RuleEngineError(
            f"slot_order {slot_order} exceeds max_retentions ({rule_profile.max_retentions})."
        )
    if f_state.retentions_used >= rule_profile.max_retentions:
        raise RuleConflictError("Franchise has exhausted its max_retentions limit.")

    if db.scalar(
        select(RetentionChoice.id).where(
            RetentionChoice.room_config_id == room.id,
            RetentionChoice.player_id == player.id,
        )
    ):
        raise RuleConflictError("Player is already retained in this simulation room.")

    if db.scalar(
        select(RetentionChoice.id).where(
            RetentionChoice.franchise_state_id == f_state.id,
            RetentionChoice.slot_order == slot_order,
        )
    ):
        raise RuleConflictError(f"Retention slot {slot_order} is already occupied.")

    existing_choices = db.scalars(
        select(RetentionChoice).where(RetentionChoice.franchise_state_id == f_state.id)
    ).all()
    if rule_profile.max_capped_retentions is not None and cat_norm == "capped":
        capped_count = sum(1 for c in existing_choices if c.player_category == "capped")
        if capped_count >= rule_profile.max_capped_retentions:
            raise RuleConflictError("Maximum capped retentions limit reached.")
    if rule_profile.max_uncapped_retentions is not None and cat_norm == "uncapped":
        uncapped_count = sum(1 for c in existing_choices if c.player_category == "uncapped")
        if uncapped_count >= rule_profile.max_uncapped_retentions:
            raise RuleConflictError("Maximum uncapped retentions limit reached.")
    if is_overseas:
        overseas_count = sum(1 for c in existing_choices if c.is_overseas)
        if (
            rule_profile.max_overseas_retentions is not None
            and overseas_count >= rule_profile.max_overseas_retentions
        ):
            raise RuleConflictError("Maximum overseas retentions limit reached.")
        if overseas_count >= rule_profile.max_overseas_players:
            raise RuleConflictError("Retention would exceed max_overseas_players squad limit.")

    deduction_inr = _resolve_retention_cost(
        db, rule_profile, slot_order, cat_norm, custom_deduction_inr
    )
    if deduction_inr > f_state.remaining_purse_inr:
        raise RuleEngineError(
            f"Insufficient purse: deduction {deduction_inr} INR exceeds remaining {f_state.remaining_purse_inr} INR."
        )

    f_state.remaining_purse_inr -= deduction_inr
    f_state.retentions_used += 1
    f_state.squad_size += 1
    if is_overseas:
        f_state.overseas_count += 1
    combined_cap = (rule_profile.config_json or {}).get("combined_retention_rtm_cap")
    if combined_cap is not None and rule_profile.rtm_enabled:
        f_state.rtm_cards_remaining = max(
            0, min(rule_profile.max_rtm_cards, int(combined_cap) - f_state.retentions_used)
        )

    choice = RetentionChoice(
        room_config_id=room.id,
        franchise_state_id=f_state.id,
        rule_profile_id=rule_profile.id,
        player_id=player.id,
        slot_order=slot_order,
        retention_priority=retention_priority,
        player_category=cat_norm,
        is_overseas=is_overseas,
        deduction_inr=deduction_inr,
        is_rtm_eligible_pool=False,
        source_status="UNVERIFIED",
        notes=notes,
    )
    db.add(choice)
    db.flush()

    ledger_key = effective_key or f"retain:{room.id}:{choice.id}"
    db.add(
        FranchisePurseLedger(
            room_config_id=room.id,
            franchise_state_id=f_state.id,
            entry_type="RETENTION_DEDUCTION",
            amount_inr=-deduction_inr,
            balance_after_inr=f_state.remaining_purse_inr,
            reference_id=choice.id,
            description=f"Retention slot {slot_order} ({player.full_name})",
            idempotency_key=ledger_key,
        )
    )
    ret_ev = append_room_event(
        db,
        room_id=room.id,
        event_type="RETENTION_APPLIED",
        from_state=room.status,
        to_state=room.status,
        actor_id=actor_id or f_state.authorized_actor_id,
        actor_role="participant" if actor_id != room.controller_id else "controller",
        reason=f"{franchise.code} retained player in slot {slot_order}.",
        metadata_json={
            "franchise_code": franchise.code,
            "slot_order": slot_order,
            "deduction_inr": deduction_inr,
        },
    )
    db.commit()
    publish_committed_room_events([ret_ev])
    db.refresh(choice)
    return choice


def release_retention_choice(
    db: Session,
    *,
    room_id: uuid.UUID,
    retention_id: uuid.UUID,
    idempotency_key: str | None = None,
    actor_id: str | None = None,
) -> FranchisePurseLedger:
    """Release a retention choice and append a compensating refund entry to the immutable ledger."""
    effective_key = idempotency_key.strip() if idempotency_key and idempotency_key.strip() else None

    room = db.scalar(
        select(SimulationRoomConfig)
        .where(SimulationRoomConfig.id == room_id)
        .with_for_update()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")
    if room.status not in ("DRAFT", "WAITING") or room.retentions_locked:
        raise RuleConflictError("Retentions cannot be released once locked.")

    if effective_key:
        existing_refund = db.scalar(
            select(FranchisePurseLedger).where(
                FranchisePurseLedger.idempotency_key == effective_key,
                FranchisePurseLedger.entry_type == "RETENTION_RELEASE_REFUND",
            )
        )
        if existing_refund is not None:
            return existing_refund

    choice = db.scalar(
        select(RetentionChoice)
        .where(
            RetentionChoice.id == retention_id,
            RetentionChoice.room_config_id == room_id,
        )
        .with_for_update()
    )
    if choice is None:
        raise RuleNotFoundError("Retention choice not found.")

    rule_profile = db.scalar(select(RuleProfile).where(RuleProfile.id == room.rule_profile_id))
    player = db.scalar(select(Player).where(Player.id == choice.player_id))
    assert rule_profile is not None and player is not None

    f_state = db.scalar(
        select(SimulationFranchiseState)
        .where(SimulationFranchiseState.id == choice.franchise_state_id)
        .with_for_update()
    )
    assert f_state is not None

    if actor_id is not None and actor_id.strip() not in (
        room.controller_id,
        f_state.authorized_actor_id,
    ):
        raise RuleForbiddenError(
            "Only the room controller or assigned franchise participant may release retentions for this franchise."
        )

    refund = choice.deduction_inr
    player_name = player.full_name
    slot_num = choice.slot_order

    f_state.remaining_purse_inr += refund
    f_state.retentions_used = max(0, f_state.retentions_used - 1)
    f_state.squad_size = max(0, f_state.squad_size - 1)
    if choice.is_overseas:
        f_state.overseas_count = max(0, f_state.overseas_count - 1)
    combined_cap = (rule_profile.config_json or {}).get("combined_retention_rtm_cap")
    if combined_cap is not None and rule_profile.rtm_enabled:
        f_state.rtm_cards_remaining = max(
            0, min(rule_profile.max_rtm_cards, int(combined_cap) - f_state.retentions_used)
        )

    ledger_key = effective_key or f"release:{room.id}:{choice.id}"
    ledger_entry = FranchisePurseLedger(
        room_config_id=room.id,
        franchise_state_id=f_state.id,
        entry_type="RETENTION_RELEASE_REFUND",
        amount_inr=refund,
        balance_after_inr=f_state.remaining_purse_inr,
        reference_id=choice.id,
        description=f"Released retention slot {slot_num} ({player_name})",
        idempotency_key=ledger_key,
    )
    db.add(ledger_entry)
    db.delete(choice)
    rel_franchise = db.scalar(select(Franchise).where(Franchise.id == f_state.franchise_id))
    rel_code = rel_franchise.code if rel_franchise else ""
    rel_ev = append_room_event(
        db,
        room_id=room.id,
        event_type="RETENTION_RELEASED",
        from_state=room.status,
        to_state=room.status,
        actor_id=actor_id or f_state.authorized_actor_id,
        actor_role="participant" if actor_id != room.controller_id else "controller",
        reason=f"{rel_code} released retention slot {slot_num}.",
        metadata_json={
            "franchise_code": rel_code,
            "slot_order": slot_num,
            "refund_inr": refund,
        },
    )
    db.commit()
    publish_committed_room_events([rel_ev])
    db.refresh(ledger_entry)
    return ledger_entry


def reconcile_franchise_purse(
    db: Session,
    *,
    room_id: uuid.UUID,
    franchise_code: str,
) -> tuple[int, int, bool]:
    """Verify franchise remaining_purse_inr strictly equals SUM(franchise_purse_ledger.amount_inr)."""
    franchise = db.scalar(
        select(Franchise).where(Franchise.code == franchise_code.strip().upper())
    )
    if franchise is None:
        raise RuleNotFoundError(f"Franchise '{franchise_code}' not found.")

    f_state = db.scalar(
        select(SimulationFranchiseState).where(
            SimulationFranchiseState.room_config_id == room_id,
            SimulationFranchiseState.franchise_id == franchise.id,
        )
    )
    if f_state is None:
        raise RuleNotFoundError("Franchise state not found in room.")

    ledger_sum = db.scalar(
        select(func.coalesce(func.sum(FranchisePurseLedger.amount_inr), 0)).where(
            FranchisePurseLedger.franchise_state_id == f_state.id
        )
    )
    ledger_total = int(ledger_sum or 0)
    return f_state.remaining_purse_inr, ledger_total, f_state.remaining_purse_inr == ledger_total


def reconcile_room_franchises_purses(
    db: Session,
    *,
    room_id: uuid.UUID,
) -> dict[uuid.UUID, tuple[int, int, bool]]:
    """Batch-reconcile all franchises in a room against SUM(franchise_purse_ledger.amount_inr)."""
    rows = db.execute(
        select(
            SimulationFranchiseState.id,
            SimulationFranchiseState.remaining_purse_inr,
            func.coalesce(func.sum(FranchisePurseLedger.amount_inr), 0),
        )
        .outerjoin(
            FranchisePurseLedger,
            FranchisePurseLedger.franchise_state_id == SimulationFranchiseState.id,
        )
        .where(SimulationFranchiseState.room_config_id == room_id)
        .group_by(
            SimulationFranchiseState.id,
            SimulationFranchiseState.remaining_purse_inr,
        )
    ).all()
    return {
        fs_id: (int(rem), int(ledger_sum or 0), int(rem) == int(ledger_sum or 0))
        for fs_id, rem, ledger_sum in rows
    }


def validate_player_auction_eligibility(
    db: Session,
    *,
    room_id: uuid.UUID,
    player_id: uuid.UUID,
    franchise_code: str | None = None,
    current_squad_count: int = 0,
    current_overseas_count: int = 0,
    is_overseas: bool = False,
    bid_amount_inr: int = 0,
) -> tuple[bool, list[str]]:
    """Validate player eligibility for auction under the room's mode pool and rule profile."""
    room = db.scalar(
        select(SimulationRoomConfig)
        .options(
            joinedload(SimulationRoomConfig.mode),
            joinedload(SimulationRoomConfig.rule_profile),
        )
        .where(SimulationRoomConfig.id == room_id)
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")

    player = db.scalar(select(Player).where(Player.id == player_id))
    if player is None:
        raise RuleNotFoundError("Player not found.")

    reasons: list[str] = []
    mode = room.mode
    rules = room.rule_profile

    # Must have an auction registration inside the configured mode year range.
    in_mode_pool = db.scalar(
        select(AuctionPlayerEntry.id)
        .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
        .where(
            AuctionPlayerEntry.player_id == player.id,
            AuctionEvent.auction_year >= mode.pool_start_year,
            AuctionEvent.auction_year <= mode.pool_end_year,
        )
    )
    if in_mode_pool is None:
        reasons.append(
            f"Player has no auction registration in {mode.display_name} ({mode.pool_start_year}-{mode.pool_end_year})."
        )

    # Retained players are excluded from auction bidding.
    retained = db.scalar(
        select(RetentionChoice.id).where(
            RetentionChoice.room_config_id == room.id,
            RetentionChoice.player_id == player.id,
        )
    )
    if retained is not None:
        reasons.append("Player is already retained in this simulation room.")

    already_sold = db.scalar(
        select(SimulationAuctionLot.id).where(
            SimulationAuctionLot.room_config_id == room.id,
            SimulationAuctionLot.player_id == player.id,
            SimulationAuctionLot.lot_status == "SOLD",
        )
    )
    if already_sold is not None:
        reasons.append("Player has already been SOLD in this simulation room.")

    if franchise_code is not None:
        franchise = db.scalar(
            select(Franchise).where(Franchise.code == franchise_code.strip().upper())
        )
        if franchise is None:
            raise RuleNotFoundError(f"Franchise '{franchise_code}' not found.")
        f_state = db.scalar(
            select(SimulationFranchiseState).where(
                SimulationFranchiseState.room_config_id == room.id,
                SimulationFranchiseState.franchise_id == franchise.id,
            )
        )
        if f_state is None:
            reasons.append("Franchise is not configured in this simulation room.")
        else:
            effective_squad = max(f_state.squad_size, current_squad_count + f_state.retentions_used)
            effective_overseas = max(f_state.overseas_count, current_overseas_count)
            if effective_squad >= rules.max_squad_size:
                reasons.append(
                    f"Franchise has reached max_squad_size ({rules.max_squad_size})."
                )
            if bid_amount_inr > f_state.remaining_purse_inr:
                reasons.append(
                    f"Bid {bid_amount_inr} INR exceeds remaining purse ({f_state.remaining_purse_inr} INR)."
                )
            if is_overseas and effective_overseas >= rules.max_overseas_players:
                reasons.append(
                    f"Franchise has reached max_overseas_players ({rules.max_overseas_players})."
                )
    elif is_overseas and current_overseas_count >= rules.max_overseas_players:
        reasons.append(
            f"Franchise has reached max_overseas_players ({rules.max_overseas_players})."
        )

    return len(reasons) == 0, reasons


def validate_rtm_eligibility(
    db: Session,
    *,
    room_id: uuid.UUID,
    franchise_code: str,
    player_id: uuid.UUID,
    current_squad_count: int = 0,
    current_overseas_count: int = 0,
    is_overseas: bool = False,
    match_bid_inr: int = 0,
) -> tuple[bool, list[str]]:
    """Validate whether a simulation franchise can exercise an RTM card on a player."""
    eligible, reasons = validate_player_auction_eligibility(
        db,
        room_id=room_id,
        player_id=player_id,
        franchise_code=franchise_code,
        current_squad_count=current_squad_count,
        current_overseas_count=current_overseas_count,
        is_overseas=is_overseas,
        bid_amount_inr=match_bid_inr,
    )
    room = db.scalar(
        select(SimulationRoomConfig)
        .options(joinedload(SimulationRoomConfig.rule_profile))
        .where(SimulationRoomConfig.id == room_id)
    )
    assert room is not None
    if not room.rule_profile.rtm_enabled:
        reasons.append("RTM is disabled in the selected rule profile.")
    else:
        franchise = db.scalar(
            select(Franchise).where(Franchise.code == franchise_code.strip().upper())
        )
        if franchise is not None:
            f_state = db.scalar(
                select(SimulationFranchiseState).where(
                    SimulationFranchiseState.room_config_id == room.id,
                    SimulationFranchiseState.franchise_id == franchise.id,
                )
            )
            if f_state is not None and f_state.rtm_cards_remaining <= 0:
                reasons.append("Franchise has no RTM cards remaining.")

    return len(reasons) == 0, reasons


def validate_squad_and_xi(
    rule_profile: RuleProfile,
    *,
    squad_player_ids: list[uuid.UUID],
    overseas_player_ids: set[uuid.UUID],
    playing_xi_ids: list[uuid.UUID] | None = None,
) -> tuple[bool, list[str]]:
    """Validate squad size, overseas cap, and optional Playing XI composition."""
    reasons: list[str] = []
    if len(set(squad_player_ids)) != len(squad_player_ids):
        reasons.append("Squad contains duplicate players.")
    if len(squad_player_ids) < rule_profile.min_squad_size:
        reasons.append(
            f"Squad size {len(squad_player_ids)} is below min_squad_size ({rule_profile.min_squad_size})."
        )
    if len(squad_player_ids) > rule_profile.max_squad_size:
        reasons.append(
            f"Squad size {len(squad_player_ids)} exceeds max_squad_size ({rule_profile.max_squad_size})."
        )
    squad_overseas = sum(1 for pid in squad_player_ids if pid in overseas_player_ids)
    if squad_overseas > rule_profile.max_overseas_players:
        reasons.append(
            f"Overseas players ({squad_overseas}) exceed max_overseas_players ({rule_profile.max_overseas_players})."
        )

    if playing_xi_ids is not None:
        if len(set(playing_xi_ids)) != len(playing_xi_ids):
            reasons.append("Playing XI contains duplicate players.")
        if len(playing_xi_ids) != rule_profile.playing_xi_size:
            reasons.append(
                f"Playing XI must contain exactly {rule_profile.playing_xi_size} players."
            )
        if not set(playing_xi_ids).issubset(set(squad_player_ids)):
            reasons.append("All Playing XI players must belong to the franchise squad.")
        xi_overseas = sum(1 for pid in playing_xi_ids if pid in overseas_player_ids)
        if xi_overseas > rule_profile.max_overseas_in_xi:
            reasons.append(
                f"Overseas players in XI ({xi_overseas}) exceed max_overseas_in_xi ({rule_profile.max_overseas_in_xi})."
            )

    return len(reasons) == 0, reasons
