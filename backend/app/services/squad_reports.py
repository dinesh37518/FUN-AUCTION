from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
import re
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.auth import AuthenticatedUser
from app.models import (
    AuctionEvent,
    AuctionPlayerEntry,
    Franchise,
    FranchisePurseLedger,
    PlayerSeason,
    PlayerSeasonStatistics,
    PlayerTeamHistory,
    RetentionChoice,
    RuleProfile,
    Season,
    SimulationAuctionLot,
    SimulationFranchiseState,
    SimulationRoomConfig,
    SimulationRoomMembership,
)
from app.schemas.arena import (
    FranchisePurseSummaryResponse,
    FranchisePurseTransactionsResponse,
    FranchiseSquadResponse,
    FranchiseSquadSummaryResponse,
    FranchiseSquadValidationResult,
    FranchiseSummary,
    PurseTransactionItem,
    SquadCompositionCounts,
    SquadPlayerHistorySummary,
    SquadPlayerItem,
)
from app.services.rules_engine import (
    RuleForbiddenError,
    RuleNotFoundError,
    RuleUnauthorizedError,
    reconcile_franchise_purse,
)

_ROLE_LABELS: dict[str, str] = {
    "wicket_keeper": "Wicketkeeper",
    "batter": "Batter",
    "all_rounder": "All-rounder",
    "bowler": "Bowler",
}

_ENTRY_LABELS: dict[str, str] = {
    "INITIAL_PURSE_CREDIT": "Initial Purse Allocation",
    "RETENTION_DEDUCTION": "Retention Deduction",
    "RETENTION_RELEASE_REFUND": "Retention Release Refund",
    "AUCTION_PURCHASE": "Auction Purchase",
    "ADJUSTMENT": "Authorized Adjustment",
}

_PAREN_PLAYER_RE = re.compile(r"\(([^()]+)\)\s*$")
_SOLD_PREFIX_RE = re.compile(r":\s*(.+?)\s+to\s+[A-Z0-9]+$", re.IGNORECASE)


def _normalize_role(raw_role: str | None) -> str | None:
    if not raw_role:
        return None
    norm = raw_role.strip().lower().replace("-", "_").replace(" ", "_")
    if norm in ("wicketkeeper", "wk", "wicket_keeper"):
        return "wicket_keeper"
    if norm in ("batsman", "batter"):
        return "batter"
    if norm in ("allrounder", "all_rounder"):
        return "all_rounder"
    if norm == "bowler":
        return "bowler"
    return None


def authorize_franchise_access(
    db: Session,
    *,
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser | None,
) -> tuple[SimulationRoomConfig, Franchise, SimulationFranchiseState]:
    """Enforce verified JWT + room controller OR franchise ownership authorization."""
    if current_user is None or not current_user.user_id.strip():
        raise RuleUnauthorizedError("Authentication required to access franchise squad or purse data.")

    room = (
        db.scalars(
            select(SimulationRoomConfig)
            .options(
                joinedload(SimulationRoomConfig.mode),
                joinedload(SimulationRoomConfig.rule_profile),
            )
            .where(SimulationRoomConfig.id == room_id)
        )
        .unique()
        .one_or_none()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")

    norm_code = franchise_code.strip().upper()
    franchise = db.scalar(select(Franchise).where(Franchise.code == norm_code))
    if franchise is None:
        raise RuleNotFoundError(f"Franchise '{franchise_code}' not found.")

    f_state = db.scalar(
        select(SimulationFranchiseState).where(
            SimulationFranchiseState.room_config_id == room.id,
            SimulationFranchiseState.franchise_id == franchise.id,
        )
    )
    if f_state is None:
        raise RuleNotFoundError(f"Franchise '{norm_code}' is not configured in this simulation room.")

    uid = current_user.user_id.strip()
    if uid == room.controller_id or uid == f_state.authorized_actor_id:
        return room, franchise, f_state

    membership = db.scalar(
        select(SimulationRoomMembership).where(
            SimulationRoomMembership.room_config_id == room.id,
            SimulationRoomMembership.user_id == uid,
            SimulationRoomMembership.franchise_id == franchise.id,
        )
    )
    if membership is not None:
        return room, franchise, f_state

    raise RuleForbiddenError(
        f"Authenticated user is not authorized to access franchise '{norm_code}' in this room."
    )


def authorize_room_member_read(
    db: Session,
    *,
    room_id: uuid.UUID,
    current_user: AuthenticatedUser | None,
) -> SimulationRoomConfig:
    """Enforce verified JWT + active membership/ownership in the simulation room."""
    if current_user is None or not current_user.user_id.strip():
        raise RuleUnauthorizedError("Authentication required to access room reports.")

    room = (
        db.scalars(
            select(SimulationRoomConfig)
            .options(
                joinedload(SimulationRoomConfig.mode),
                joinedload(SimulationRoomConfig.rule_profile),
            )
            .where(SimulationRoomConfig.id == room_id)
        )
        .unique()
        .one_or_none()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")

    uid = current_user.user_id.strip()
    if uid == room.controller_id:
        return room

    has_franchise = db.scalar(
        select(SimulationFranchiseState.id).where(
            SimulationFranchiseState.room_config_id == room.id,
            SimulationFranchiseState.authorized_actor_id == uid,
        )
    )
    if has_franchise is not None:
        return room

    has_member = db.scalar(
        select(SimulationRoomMembership.id).where(
            SimulationRoomMembership.room_config_id == room.id,
            SimulationRoomMembership.user_id == uid,
        )
    )
    if has_member is not None:
        return room

    raise RuleForbiddenError("Access denied: user is not a member of this simulation room.")


def compute_franchise_purse_summary(
    db: Session,
    *,
    room: SimulationRoomConfig,
    franchise: Franchise,
    f_state: SimulationFranchiseState,
) -> tuple[FranchisePurseSummaryResponse, list[FranchisePurseLedger]]:
    """Derive exact integer INR & Decimal spending metrics exclusively from immutable ledger."""
    rem_reconciled, ledger_sum, reconciled = reconcile_franchise_purse(
        db, room_id=room.id, franchise_code=franchise.code
    )
    entries = list(
        db.scalars(
            select(FranchisePurseLedger)
            .where(FranchisePurseLedger.franchise_state_id == f_state.id)
            .order_by(FranchisePurseLedger.created_at.asc(), FranchisePurseLedger.id.asc())
        ).all()
    )

    retention_deductions_inr = sum(
        -e.amount_inr for e in entries if e.entry_type == "RETENTION_DEDUCTION"
    )
    refunds_inr = sum(
        e.amount_inr for e in entries if e.entry_type == "RETENTION_RELEASE_REFUND"
    )
    auction_spending_inr = sum(
        -e.amount_inr for e in entries if e.entry_type == "AUCTION_PURCHASE"
    )
    adjustments_inr = sum(e.amount_inr for e in entries if e.entry_type == "ADJUSTMENT")

    initial_purse = int(f_state.initial_purse_inr)
    remaining_purse = int(rem_reconciled)
    total_spent = max(0, initial_purse - remaining_purse)
    if initial_purse > 0:
        spending_pct = (
            Decimal(total_spent) * Decimal(100) / Decimal(initial_purse)
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    else:
        spending_pct = Decimal("0.00")

    summary = FranchisePurseSummaryResponse(
        room_id=room.id,
        room_code=room.room_code,
        franchise=FranchiseSummary.model_validate(franchise),
        initial_purse_inr=initial_purse,
        retention_deductions_inr=retention_deductions_inr,
        auction_spending_inr=auction_spending_inr,
        refunds_inr=refunds_inr,
        adjustments_inr=adjustments_inr,
        total_spent_inr=total_spent,
        remaining_purse_inr=remaining_purse,
        ledger_sum_inr=int(ledger_sum),
        ledger_reconciled=reconciled,
        spending_percentage=spending_pct,
        rtm_cards_remaining=f_state.rtm_cards_remaining,
    )
    return summary, entries


def get_franchise_purse_summary(
    db: Session,
    *,
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser | None,
) -> FranchisePurseSummaryResponse:
    room, franchise, f_state = authorize_franchise_access(
        db, room_id=room_id, franchise_code=franchise_code, current_user=current_user
    )
    summary, _ = compute_franchise_purse_summary(
        db, room=room, franchise=franchise, f_state=f_state
    )
    return summary


def get_franchise_purse_transactions(
    db: Session,
    *,
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser | None,
) -> FranchisePurseTransactionsResponse:
    room, franchise, f_state = authorize_franchise_access(
        db, room_id=room_id, franchise_code=franchise_code, current_user=current_user
    )
    summary, entries = compute_franchise_purse_summary(
        db, room=room, franchise=franchise, f_state=f_state
    )

    ref_ids = [e.reference_id for e in entries if e.reference_id is not None]
    retention_player_by_id: dict[uuid.UUID, tuple[uuid.UUID, str]] = {}
    lot_player_by_id: dict[uuid.UUID, tuple[uuid.UUID, str]] = {}

    if ref_ids:
        ret_rows = (
            db.scalars(
                select(RetentionChoice)
                .options(joinedload(RetentionChoice.player))
                .where(RetentionChoice.id.in_(ref_ids))
            )
            .unique()
            .all()
        )
        for rc in ret_rows:
            if rc.player is not None:
                retention_player_by_id[rc.id] = (rc.player_id, rc.player.full_name)

        lot_rows = (
            db.scalars(
                select(SimulationAuctionLot)
                .options(joinedload(SimulationAuctionLot.player))
                .where(SimulationAuctionLot.id.in_(ref_ids))
            )
            .unique()
            .all()
        )
        for lt in lot_rows:
            if lt.player is not None:
                lot_player_by_id[lt.id] = (lt.player_id, lt.player.full_name)

    tx_items: list[PurseTransactionItem] = []
    for entry in entries:
        pid: uuid.UUID | None = None
        pname: str | None = None
        if entry.reference_id is not None:
            if entry.entry_type == "RETENTION_DEDUCTION":
                found = retention_player_by_id.get(entry.reference_id)
                if found:
                    pid, pname = found
            elif entry.entry_type == "AUCTION_PURCHASE":
                found = lot_player_by_id.get(entry.reference_id)
                if found:
                    pid, pname = found

        if pname is None:
            if entry.entry_type in ("RETENTION_DEDUCTION", "RETENTION_RELEASE_REFUND"):
                m = _PAREN_PLAYER_RE.search(entry.description)
                if m:
                    pname = m.group(1).strip()
            elif entry.entry_type == "AUCTION_PURCHASE":
                m = _SOLD_PREFIX_RE.search(entry.description)
                if m:
                    pname = m.group(1).strip()

        tx_items.append(
            PurseTransactionItem(
                id=entry.id,
                entry_type=entry.entry_type,
                category_label=_ENTRY_LABELS.get(entry.entry_type, entry.entry_type),
                player_id=pid,
                player_name=pname,
                amount_inr=entry.amount_inr,
                balance_after_inr=entry.balance_after_inr,
                reference_id=entry.reference_id,
                description=entry.description,
                idempotency_key=entry.idempotency_key,
                transaction_status="COMMITTED",
                created_at=entry.created_at,
            )
        )

    return FranchisePurseTransactionsResponse(
        purse=summary,
        total_transactions=len(tx_items),
        transactions=tx_items,
    )


def _assemble_franchise_squad_data(
    db: Session,
    *,
    room: SimulationRoomConfig,
    franchise: Franchise,
    f_state: SimulationFranchiseState,
) -> tuple[
    list[SquadPlayerItem],
    SquadCompositionCounts,
    FranchiseSquadValidationResult,
    FranchisePurseSummaryResponse,
]:
    """Assemble authoritative franchise squad, composition, validation, and purse state."""
    retentions = (
        db.scalars(
            select(RetentionChoice)
            .options(joinedload(RetentionChoice.player))
            .where(RetentionChoice.franchise_state_id == f_state.id)
            .order_by(RetentionChoice.slot_order.asc())
        )
        .unique()
        .all()
    )
    sold_lots = (
        db.scalars(
            select(SimulationAuctionLot)
            .options(
                joinedload(SimulationAuctionLot.player),
                joinedload(SimulationAuctionLot.source_auction_entry).joinedload(
                    AuctionPlayerEntry.auction_event
                ),
                joinedload(SimulationAuctionLot.source_auction_entry).joinedload(
                    AuctionPlayerEntry.source
                ),
            )
            .where(
                SimulationAuctionLot.room_config_id == room.id,
                SimulationAuctionLot.lot_status == "SOLD",
                SimulationAuctionLot.winning_franchise_id == franchise.id,
            )
            .order_by(SimulationAuctionLot.sequence_number.asc())
        )
        .unique()
        .all()
    )

    player_ids = list(
        {r.player_id for r in retentions} | {lt.player_id for lt in sold_lots}
    )

    # Batch-load PlayerSeason, AuctionPlayerEntry, PlayerTeamHistory, and PlayerSeasonStatistics cleanly.
    seasons_by_player: dict[uuid.UUID, list[PlayerSeason]] = {}
    entries_by_player: dict[uuid.UUID, list[AuctionPlayerEntry]] = {}
    history_by_player: dict[uuid.UUID, list[PlayerTeamHistory]] = {}
    appearances_by_player: dict[uuid.UUID, int] = {}

    if player_ids:
        p_seasons = (
            db.scalars(
                select(PlayerSeason)
                .options(joinedload(PlayerSeason.season))
                .where(PlayerSeason.player_id.in_(player_ids))
            )
            .unique()
            .all()
        )
        for ps in p_seasons:
            seasons_by_player.setdefault(ps.player_id, []).append(ps)

        p_entries = (
            db.scalars(
                select(AuctionPlayerEntry)
                .options(
                    joinedload(AuctionPlayerEntry.auction_event),
                    joinedload(AuctionPlayerEntry.source),
                )
                .where(AuctionPlayerEntry.player_id.in_(player_ids))
            )
            .unique()
            .all()
        )
        for pe in p_entries:
            entries_by_player.setdefault(pe.player_id, []).append(pe)

        team_hist = (
            db.scalars(
                select(PlayerTeamHistory)
                .options(
                    joinedload(PlayerTeamHistory.franchise),
                    joinedload(PlayerTeamHistory.season),
                )
                .where(PlayerTeamHistory.player_id.in_(player_ids))
            )
            .unique()
            .all()
        )
        for th in team_hist:
            history_by_player.setdefault(th.player_id, []).append(th)

        stat_rows = db.scalars(
            select(PlayerSeasonStatistics).where(PlayerSeasonStatistics.player_id.in_(player_ids))
        ).all()
        for sr in stat_rows:
            appearances_by_player[sr.player_id] = (
                appearances_by_player.get(sr.player_id, 0) + int(sr.matches_played or 0)
            )

    # Detect duplicate ownership across entire simulation room (retained + SOLD).
    all_room_ret_pids = list(
        db.scalars(
            select(RetentionChoice.player_id).where(RetentionChoice.room_config_id == room.id)
        ).all()
    )
    all_room_sold_pids = list(
        db.scalars(
            select(SimulationAuctionLot.player_id).where(
                SimulationAuctionLot.room_config_id == room.id,
                SimulationAuctionLot.lot_status == "SOLD",
            )
        ).all()
    )
    room_counts = Counter(all_room_ret_pids + all_room_sold_pids)
    squad_counts = Counter([r.player_id for r in retentions] + [lt.player_id for lt in sold_lots])
    duplicate_pids = sorted(
        {
            pid
            for pid in squad_counts
            if room_counts.get(pid, 0) > 1 or squad_counts.get(pid, 0) > 1
        },
        key=lambda item: str(item),
    )

    items: list[SquadPlayerItem] = []
    warnings: list[str] = []
    errors: list[str] = []

    wk_cnt = bat_cnt = ar_cnt = bowl_cnt = unk_cnt = 0
    retained_cnt = len(retentions)
    auction_cnt = rtm_cnt = 0
    verified_overseas = verified_domestic = unverified_nat = unverified_role = 0

    def _sorted_player_entries(pid: uuid.UUID) -> list[AuctionPlayerEntry]:
        return sorted(
            entries_by_player.get(pid, []),
            key=lambda e: (
                1
                if (e.auction_event and e.auction_event.season_id == room.rule_profile.season_id)
                else 0,
                e.auction_event.auction_year if e.auction_event else 0,
            ),
            reverse=True,
        )

    def _resolve_role_and_capped(
        pid: uuid.UUID, fallback_role: str | None
    ) -> tuple[str | None, bool | None]:
        ps_list = seasons_by_player.get(pid, [])
        ps_sorted = sorted(
            ps_list,
            key=lambda s: (
                1 if s.season_id == room.rule_profile.season_id else 0,
                s.season.year if s.season else 0,
            ),
            reverse=True,
        )
        resolved_role: str | None = None
        capped: bool | None = None
        for ps in ps_sorted:
            if resolved_role is None:
                norm = _normalize_role(ps.role)
                if norm is not None:
                    resolved_role = norm
            if capped is None and ps.is_capped is not None:
                capped = ps.is_capped
        if resolved_role is None:
            resolved_role = _normalize_role(fallback_role)
        if resolved_role is None:
            for pe in _sorted_player_entries(pid):
                norm = _normalize_role(pe.player_category)
                if norm is not None:
                    resolved_role = norm
                    break
        return resolved_role, capped

    def _build_history(
        pid: uuid.UUID, src_entry: AuctionPlayerEntry | None
    ) -> SquadPlayerHistorySummary:
        th_list = history_by_player.get(pid, [])
        labels: list[str] = []
        seen_labels: set[str] = set()
        for th in sorted(th_list, key=lambda x: x.season.year if x.season else 0):
            if th.franchise is None:
                continue
            yr = th.season.year if th.season else None
            lbl = f"{th.franchise.code} ({yr})" if yr else th.franchise.code
            if lbl not in seen_labels:
                seen_labels.add(lbl)
                labels.append(lbl)
        ev_year = src_entry.auction_event.auction_year if src_entry and src_entry.auction_event else None
        ev_name = src_entry.auction_event.event_name if src_entry and src_entry.auction_event else None
        src_name = src_entry.source.source_name if src_entry and src_entry.source else None
        return SquadPlayerHistorySummary(
            total_historical_appearances=appearances_by_player.get(pid, 0),
            historical_franchises=labels,
            auction_year=ev_year,
            event_name=ev_name,
            transaction_type=src_entry.transaction_type if src_entry else None,
            original_currency=src_entry.original_currency if src_entry else None,
            original_price_unit=src_entry.original_price_unit if src_entry else None,
            original_base_price=src_entry.original_base_price if src_entry else None,
            original_final_price=src_entry.original_final_price if src_entry else None,
            source_status=src_entry.source_status if src_entry else None,
            source_name=src_name,
        )

    for rc in retentions:
        player = rc.player
        role_code, capped_flag = _resolve_role_and_capped(player.id, None)
        if capped_flag is None:
            if rc.player_category == "capped":
                capped_flag = True
            elif rc.player_category == "uncapped":
                capped_flag = False

        nat = player.nationality_code.strip().upper() if player.nationality_code else None
        verified_os: bool | None = None
        if nat is None:
            unverified_nat += 1
        elif nat == "IN":
            verified_os = False
            verified_domestic += 1
        else:
            verified_os = True
            verified_overseas += 1

        if role_code == "wicket_keeper":
            wk_cnt += 1
        elif role_code == "batter":
            bat_cnt += 1
        elif role_code == "all_rounder":
            ar_cnt += 1
        elif role_code == "bowler":
            bowl_cnt += 1
        else:
            unk_cnt += 1
            unverified_role += 1

        p_warns: list[str] = []
        if nat is None:
            p_warns.append("Nationality unverified; domestic/overseas classification incomplete.")
        if role_code is None:
            p_warns.append("Role not verified in historical dataset.")
        if rc.source_status in ("UNVERIFIED", "MISSING"):
            p_warns.append(f"Retention verification status is {rc.source_status}.")

        ret_entries = _sorted_player_entries(player.id)
        latest_ret_entry = ret_entries[0] if ret_entries else None
        items.append(
            SquadPlayerItem(
                player_id=player.id,
                full_name=player.full_name,
                display_name=player.display_name,
                nationality_code=nat,
                image_url=None,
                role=role_code,
                role_display=_ROLE_LABELS.get(role_code or "", "Role not verified"),
                acquisition_type="retained",
                acquisition_source_id=rc.id,
                slot_order=rc.slot_order,
                lot_sequence_number=None,
                acquisition_price_inr=rc.deduction_inr,
                base_price_inr=None,
                is_overseas=verified_os,
                is_overseas_in_room=rc.is_overseas,
                is_capped=capped_flag,
                pool_origin=None,
                attributes_verified=bool(nat is not None and role_code is not None),
                verification_warnings=p_warns,
                simulation_franchise_code=franchise.code,
                simulation_franchise_name=franchise.name,
                historical_context=_build_history(player.id, latest_ret_entry),
            )
        )

    for lt in sold_lots:
        player = lt.player
        src_entry = lt.source_auction_entry
        if src_entry is not None and src_entry.transaction_type == "rtm_purchase":
            acq_type = "rtm_purchase"
            rtm_cnt += 1
        else:
            acq_type = "auction_purchase"
            auction_cnt += 1

        role_code, capped_flag = _resolve_role_and_capped(player.id, lt.player_role)
        nat = player.nationality_code.strip().upper() if player.nationality_code else None
        verified_os = None
        if nat is None:
            unverified_nat += 1
        elif nat == "IN":
            verified_os = False
            verified_domestic += 1
        else:
            verified_os = True
            verified_overseas += 1

        if role_code == "wicket_keeper":
            wk_cnt += 1
        elif role_code == "batter":
            bat_cnt += 1
        elif role_code == "all_rounder":
            ar_cnt += 1
        elif role_code == "bowler":
            bowl_cnt += 1
        else:
            unk_cnt += 1
            unverified_role += 1

        p_warns = []
        if nat is None:
            p_warns.append("Nationality unverified; domestic/overseas classification incomplete.")
        if role_code is None:
            p_warns.append("Role not verified in historical dataset.")
        if lt.pool_origin == "custom_simulation":
            p_warns.append("Acquired via custom simulation lot pool.")
        elif src_entry is not None and src_entry.source_status in ("PARTIALLY_VERIFIED", "UNVERIFIED", "MISSING"):
            p_warns.append(f"Historical auction source status: {src_entry.source_status}.")

        items.append(
            SquadPlayerItem(
                player_id=player.id,
                full_name=player.full_name,
                display_name=player.display_name,
                nationality_code=nat,
                image_url=None,
                role=role_code,
                role_display=_ROLE_LABELS.get(role_code or "", "Role not verified"),
                acquisition_type=acq_type,
                acquisition_source_id=lt.id,
                slot_order=None,
                lot_sequence_number=lt.sequence_number,
                acquisition_price_inr=int(lt.sold_price_inr or 0),
                base_price_inr=lt.base_price_inr,
                is_overseas=verified_os,
                is_overseas_in_room=lt.is_overseas,
                is_capped=capped_flag,
                pool_origin=lt.pool_origin,
                attributes_verified=bool(nat is not None and role_code is not None),
                verification_warnings=p_warns,
                simulation_franchise_code=franchise.code,
                simulation_franchise_name=franchise.name,
                historical_context=_build_history(player.id, src_entry),
            )
        )

    # Purse reconciliation using immutable ledger
    purse_summary, _ = compute_franchise_purse_summary(
        db, room=room, franchise=franchise, f_state=f_state
    )

    rules: RuleProfile = room.rule_profile
    room_overseas_count = sum(1 for item in items if item.is_overseas_in_room)
    effective_os_count = max(verified_overseas, room_overseas_count)
    total_squad = len(items)

    # Validation against room's pinned RuleProfile ONLY
    if total_squad < rules.min_squad_size:
        errors.append(
            f"Squad size ({total_squad}) is below pinned min_squad_size ({rules.min_squad_size})."
        )
    if total_squad > rules.max_squad_size:
        errors.append(
            f"Squad size ({total_squad}) exceeds pinned max_squad_size ({rules.max_squad_size})."
        )
    if effective_os_count > rules.max_overseas_players:
        errors.append(
            f"Overseas players ({effective_os_count}) exceed pinned max_overseas_players ({rules.max_overseas_players})."
        )
    if duplicate_pids:
        errors.append(
            f"Duplicate or conflicting player ownership detected for {len(duplicate_pids)} player(s)."
        )
    if not purse_summary.ledger_reconciled:
        errors.append("Franchise purse failed immutable ledger reconciliation.")
    if purse_summary.remaining_purse_inr < 0:
        errors.append("Franchise remaining purse is negative.")
    if f_state.squad_size != total_squad:
        errors.append(
            f"Franchise state squad_size ({f_state.squad_size}) conflicts with authoritative acquisitions ({total_squad})."
        )

    # Rule-profile compatibility & eligibility checks per acquired player
    for item in items:
        if item.pool_origin == "custom_simulation":
            warnings.append(
                f"{item.full_name} originated from custom_simulation pool without historical mode entry."
            )
            continue
        has_mode_entry = db.scalar(
            select(AuctionPlayerEntry.id)
            .join(AuctionEvent, AuctionEvent.id == AuctionPlayerEntry.auction_event_id)
            .where(
                AuctionPlayerEntry.player_id == item.player_id,
                AuctionEvent.auction_year >= room.mode.pool_start_year,
                AuctionEvent.auction_year <= room.mode.pool_end_year,
            )
        )
        if has_mode_entry is None:
            if item.acquisition_type == "retained":
                warnings.append(
                    f"Retained player {item.full_name} has no historical auction registration in {room.mode.display_name} ({room.mode.pool_start_year}-{room.mode.pool_end_year}); historical auction coverage may be incomplete."
                )
            else:
                errors.append(
                    f"Rule-profile/mode compatibility issue for {item.full_name}: auction purchase lacks registration in {room.mode.display_name} ({room.mode.pool_start_year}-{room.mode.pool_end_year})."
                )

    # Playing XI feasibility advisory (non-blocking unless rule explicitly requires XI)
    min_domestic_for_xi = max(0, rules.playing_xi_size - rules.max_overseas_in_xi)
    if total_squad >= rules.playing_xi_size and (verified_domestic + unverified_nat) < min_domestic_for_xi:
        warnings.append(
            f"Squad may lack enough domestic players ({verified_domestic}) to field {min_domestic_for_xi} non-overseas XI starters under max_overseas_in_xi={rules.max_overseas_in_xi}."
        )
    if unverified_nat > 0:
        warnings.append(
            f"Nationality is missing for {unverified_nat} player(s); overseas/domestic validation is incomplete."
        )
    if unverified_role > 0:
        warnings.append(
            f"Player role is unverified for {unverified_role} player(s); composition counts are partial."
        )
    if rules.status == "provisional":
        warnings.append(
            f"Pinned rule profile '{rules.name}' v{rules.version} is PROVISIONAL."
        )

    composition = SquadCompositionCounts(
        wicketkeepers=wk_cnt,
        batters=bat_cnt,
        all_rounders=ar_cnt,
        bowlers=bowl_cnt,
        unknown_unclassified=unk_cnt,
        total_players=total_squad,
        retained_count=retained_cnt,
        auction_purchased_count=auction_cnt,
        rtm_purchased_count=rtm_cnt,
        overseas_count=verified_overseas,
        domestic_count=verified_domestic,
        unverified_nationality_count=unverified_nat,
        unverified_role_count=unverified_role,
    )

    validation = FranchiseSquadValidationResult(
        valid=len(errors) == 0,
        errors=errors,
        warnings=warnings,
        squad_size=total_squad,
        min_squad_size=rules.min_squad_size,
        max_squad_size=rules.max_squad_size,
        overseas_count=effective_os_count,
        max_overseas_players=rules.max_overseas_players,
        playing_xi_size=rules.playing_xi_size,
        max_overseas_in_xi=rules.max_overseas_in_xi,
        domestic_count=verified_domestic,
        unverified_nationality_count=unverified_nat,
        unverified_role_count=unverified_role,
        remaining_purse=purse_summary.remaining_purse_inr,
        ledger_reconciled=purse_summary.ledger_reconciled,
        duplicate_player_ids=duplicate_pids,
        rule_profile_id=rules.id,
        rule_profile_name=rules.name,
        rule_profile_version=rules.version,
        rule_profile_status=rules.status,
    )
    return items, composition, validation, purse_summary


def get_franchise_squad_summary(
    db: Session,
    *,
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser | None,
) -> FranchiseSquadSummaryResponse:
    room, franchise, f_state = authorize_franchise_access(
        db, room_id=room_id, franchise_code=franchise_code, current_user=current_user
    )
    _, composition, validation, purse_summary = _assemble_franchise_squad_data(
        db, room=room, franchise=franchise, f_state=f_state
    )
    return FranchiseSquadSummaryResponse(
        room_id=room.id,
        room_code=room.room_code,
        room_status=room.status,
        mode_code=room.mode.code,
        mode_display_name=room.mode.display_name,
        rule_profile_id=room.rule_profile.id,
        rule_profile_name=room.rule_profile.name,
        rule_profile_version=room.rule_profile.version,
        rule_profile_status=room.rule_profile.status,
        franchise=FranchiseSummary.model_validate(franchise),
        composition=composition,
        purse_summary=purse_summary,
        validation=validation,
    )


def validate_franchise_squad(
    db: Session,
    *,
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser | None,
) -> FranchiseSquadValidationResult:
    room, franchise, f_state = authorize_franchise_access(
        db, room_id=room_id, franchise_code=franchise_code, current_user=current_user
    )
    _, _, validation, _ = _assemble_franchise_squad_data(
        db, room=room, franchise=franchise, f_state=f_state
    )
    return validation


def get_franchise_squad(
    db: Session,
    *,
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser | None,
    search: str | None = None,
    acquisition_type: str | None = None,
    role: str | None = None,
    nationality_filter: str | None = None,
) -> FranchiseSquadResponse:
    room, franchise, f_state = authorize_franchise_access(
        db, room_id=room_id, franchise_code=franchise_code, current_user=current_user
    )
    items, composition, validation, purse_summary = _assemble_franchise_squad_data(
        db, room=room, franchise=franchise, f_state=f_state
    )

    filtered = items
    if acquisition_type and acquisition_type.strip().lower() != "all":
        acq_norm = acquisition_type.strip().lower()
        if acq_norm == "retained":
            filtered = [p for p in filtered if p.acquisition_type == "retained"]
        elif acq_norm in ("auction_purchased", "auction_purchase"):
            filtered = [
                p for p in filtered if p.acquisition_type in ("auction_purchase", "rtm_purchase")
            ]
        elif acq_norm == "rtm_purchase":
            filtered = [p for p in filtered if p.acquisition_type == "rtm_purchase"]

    if role and role.strip().lower() != "all":
        r_norm = role.strip().lower().replace("-", "_").replace(" ", "_")
        if r_norm in ("unknown", "unverified"):
            filtered = [p for p in filtered if p.role is None]
        else:
            norm_target = _normalize_role(r_norm)
            filtered = [p for p in filtered if p.role == norm_target]

    if nationality_filter and nationality_filter.strip().lower() != "all":
        n_norm = nationality_filter.strip().lower()
        if n_norm == "overseas":
            filtered = [p for p in filtered if p.is_overseas is True]
        elif n_norm in ("domestic", "indian"):
            filtered = [p for p in filtered if p.is_overseas is False]
        elif n_norm == "unverified":
            filtered = [p for p in filtered if not p.attributes_verified]

    if search and search.strip():
        q = search.strip().lower()
        filtered = [
            p
            for p in filtered
            if (
                q in p.full_name.lower()
                or q in p.display_name.lower()
                or q in p.role_display.lower()
                or (p.nationality_code and q in p.nationality_code.lower())
                or q in p.acquisition_type.lower()
                or (
                    p.historical_context.auction_year is not None
                    and q in str(p.historical_context.auction_year)
                )
            )
        ]

    summary = FranchiseSquadSummaryResponse(
        room_id=room.id,
        room_code=room.room_code,
        room_status=room.status,
        mode_code=room.mode.code,
        mode_display_name=room.mode.display_name,
        rule_profile_id=room.rule_profile.id,
        rule_profile_name=room.rule_profile.name,
        rule_profile_version=room.rule_profile.version,
        rule_profile_status=room.rule_profile.status,
        franchise=FranchiseSummary.model_validate(franchise),
        composition=composition,
        purse_summary=purse_summary,
        validation=validation,
    )
    return FranchiseSquadResponse(
        summary=summary,
        total_matching=len(filtered),
        players=filtered,
    )
