from contextlib import contextmanager
import csv
from datetime import datetime, timezone
from decimal import Decimal
import io
import re
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, joinedload

from app.auth import AuthenticatedUser
from app.models import (
    AuctionPlayerEntry,
    PlayerSeason,
    Season,
    SimulationAuctionLot,
    SimulationBid,
    SimulationFranchiseState,
    SimulationRoomEvent,
)
from app.schemas.arena import (
    AuctionActivitySummary,
    AuctionReportFranchiseRow,
    AuctionReportLotRow,
    AuctionReportSoldPlayerRow,
    AuctionWideReportResponse,
    DataQualitySummary,
    FranchisePurseReportResponse,
    FranchiseSquadReportResponse,
    FranchiseSquadSummaryResponse,
    FranchiseSummary,
    SquadPlayerItem,
)
from app.services.squad_reports import (
    _ROLE_LABELS,
    _assemble_franchise_squad_data,
    _normalize_role,
    authorize_franchise_access,
    authorize_room_member_read,
    get_franchise_purse_transactions,
)

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9_-]+")


@contextmanager
def consistent_report_snapshot(db: Session):
    """Run report queries inside a PostgreSQL REPEATABLE READ READ ONLY snapshot when possible."""
    if not db.in_transaction():
        db.begin()
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
    else:
        yield db


def sanitize_csv_cell(value: object) -> str:
    """Escape spreadsheet formula-injection prefixes safely on CSV text fields."""
    if value is None:
        return ""
    raw = str(value)
    if not raw:
        return ""
    stripped = raw.lstrip(" \t")
    if raw[0] in _FORMULA_PREFIXES or (stripped and stripped[0] in _FORMULA_PREFIXES):
        return f"'{raw}"
    return raw


def safe_filename_part(value: str) -> str:
    cleaned = _SAFE_FILENAME_RE.sub("-", value.strip()).strip("-")
    return cleaned or "report"


def format_csv_rows(headers: list[str], rows: list[list[object]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return buf.getvalue().encode("utf-8")


def _resolve_season_year(db: Session, season_id: uuid.UUID | None) -> int | None:
    if season_id is None:
        return None
    return db.scalar(select(Season.year).where(Season.id == season_id))


def _build_squad_data_quality(
    *,
    players: list[SquadPlayerItem],
    mode_name: str,
    mode_start: int,
    mode_end: int,
    rule_status: str,
    ledger_reconciled: bool,
) -> DataQualitySummary:
    verified = 0
    partial = 0
    unverified = 0
    unverified_nat = 0
    unverified_role = 0
    custom_pool = 0
    notes: list[str] = []

    for p in players:
        if p.is_overseas is None:
            unverified_nat += 1
        if p.role is None:
            unverified_role += 1
        if p.pool_origin == "custom_simulation":
            custom_pool += 1

        src = p.historical_context.source_status
        if p.attributes_verified and src == "VERIFIED":
            verified += 1
        elif src == "UNVERIFIED" or src == "MISSING" or (p.is_overseas is None and p.role is None):
            unverified += 1
        else:
            partial += 1

    if unverified_nat > 0:
        notes.append(
            f"{unverified_nat} player(s) have unverified nationality and remain excluded from automatic domestic/overseas classification."
        )
    if unverified_role > 0:
        notes.append(f"{unverified_role} player(s) have unverified roles ('Role not verified').")
    if custom_pool > 0:
        notes.append(
            f"{custom_pool} player(s) originated from simulation custom_simulation pools rather than historical auction registrations."
        )
    if rule_status == "provisional":
        notes.append("Pinned rule profile status is PROVISIONAL (subject to official confirmation).")
    if not ledger_reconciled:
        notes.append(
            "CRITICAL: Authoritative purse balance failed FranchisePurseLedger reconciliation."
        )
    notes.append(
        f"Historical auction registrations for {mode_name} ({mode_start}-{mode_end}) represent available verified/partially-verified archival coverage and do not imply exhaustive complete historical pools."
    )

    return DataQualitySummary(
        verified_records=verified,
        partially_verified_records=partial,
        unverified_or_missing_records=unverified,
        unverified_nationality_count=unverified_nat,
        unverified_role_count=unverified_role,
        notes=notes,
    )


def get_franchise_squad_report(
    db: Session,
    *,
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser | None,
) -> FranchiseSquadReportResponse:
    """Assemble consistent snapshot of franchise squad, validation, provenance, and data quality."""
    with consistent_report_snapshot(db):
        room, franchise, f_state = authorize_franchise_access(
            db, room_id=room_id, franchise_code=franchise_code, current_user=current_user
        )
        items, composition, validation, purse_summary = _assemble_franchise_squad_data(
            db, room=room, franchise=franchise, f_state=f_state
        )
        season_year = _resolve_season_year(db, room.rule_profile.season_id)
        now_utc = datetime.now(timezone.utc)

        retained = [p for p in items if p.acquisition_type == "retained"]
        direct_purchases = [p for p in items if p.acquisition_type == "auction_purchase"]
        rtm_purchases = [p for p in items if p.acquisition_type == "rtm_purchase"]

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

        quality = _build_squad_data_quality(
            players=items,
            mode_name=room.mode.display_name,
            mode_start=room.mode.pool_start_year,
            mode_end=room.mode.pool_end_year,
            rule_status=room.rule_profile.status,
            ledger_reconciled=purse_summary.ledger_reconciled,
        )
        financial_status = (
            "RECONCILED"
            if (purse_summary.ledger_reconciled and validation.ledger_reconciled)
            else "INCONSISTENT_RECONCILIATION_FAILED"
        )

        return FranchiseSquadReportResponse(
            generated_at=now_utc,
            report_provenance="PostgreSQL snapshot over RetentionChoice, SOLD SimulationAuctionLot, FranchisePurseLedger, and pinned RuleProfile.",
            financial_status=financial_status,
            room_id=room.id,
            room_code=room.room_code,
            room_name=room.name,
            room_status=room.status,
            mode_code=room.mode.code,
            mode_display_name=room.mode.display_name,
            season_year=season_year,
            rule_profile_id=room.rule_profile.id,
            rule_profile_name=room.rule_profile.name,
            rule_profile_version=room.rule_profile.version,
            rule_profile_status=room.rule_profile.status,
            franchise=FranchiseSummary.model_validate(franchise),
            summary=summary,
            retained_players=retained,
            direct_auction_purchases=direct_purchases,
            rtm_purchases=rtm_purchases,
            players=items,
            validation=validation,
            data_quality=quality,
        )


def get_franchise_purse_report(
    db: Session,
    *,
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser | None,
) -> FranchisePurseReportResponse:
    """Assemble consistent snapshot of franchise purse and immutable ledger transactions."""
    with consistent_report_snapshot(db):
        room, _, _ = authorize_franchise_access(
            db, room_id=room_id, franchise_code=franchise_code, current_user=current_user
        )
        tx_payload = get_franchise_purse_transactions(
            db, room_id=room_id, franchise_code=franchise_code, current_user=current_user
        )
        season_year = _resolve_season_year(db, room.rule_profile.season_id)
        now_utc = datetime.now(timezone.utc)
        reconciled = tx_payload.purse.ledger_reconciled
        financial_status = "RECONCILED" if reconciled else "INCONSISTENT_RECONCILIATION_FAILED"
        recon_warning = (
            None
            if reconciled
            else "INCONSISTENT FINANCIAL STATE: SimulationFranchiseState remaining_purse_inr diverges from immutable FranchisePurseLedger sum."
        )

        notes = [
            "All currency values represent exact PostgreSQL BigInteger INR derived from append-only FranchisePurseLedger entries."
        ]
        if recon_warning:
            notes.insert(0, recon_warning)
        if room.rule_profile.status == "provisional":
            notes.append("Pinned rule profile status is PROVISIONAL.")

        quality = DataQualitySummary(
            verified_records=tx_payload.total_transactions if reconciled else 0,
            partially_verified_records=0,
            unverified_or_missing_records=0 if reconciled else tx_payload.total_transactions,
            unverified_nationality_count=0,
            unverified_role_count=0,
            notes=notes,
        )

        return FranchisePurseReportResponse(
            generated_at=now_utc,
            report_provenance="PostgreSQL snapshot over immutable FranchisePurseLedger and SimulationFranchiseState.",
            financial_status=financial_status,
            reconciliation_warning=recon_warning,
            room_id=room.id,
            room_code=room.room_code,
            room_name=room.name,
            room_status=room.status,
            mode_code=room.mode.code,
            mode_display_name=room.mode.display_name,
            season_year=season_year,
            rule_profile_id=room.rule_profile.id,
            rule_profile_name=room.rule_profile.name,
            rule_profile_version=room.rule_profile.version,
            rule_profile_status=room.rule_profile.status,
            purse=tx_payload.purse,
            transaction_count=tx_payload.total_transactions,
            transactions=tx_payload.transactions,
            data_quality=quality,
        )


def get_auction_wide_report(
    db: Session,
    *,
    room_id: uuid.UUID,
    current_user: AuthenticatedUser | None,
) -> AuctionWideReportResponse:
    """Assemble consistent room-wide auction report accessible to authenticated room members."""
    with consistent_report_snapshot(db):
        room = authorize_room_member_read(db, room_id=room_id, current_user=current_user)
        season_year = _resolve_season_year(db, room.rule_profile.season_id)
        now_utc = datetime.now(timezone.utc)

        f_states = (
            db.scalars(
                select(SimulationFranchiseState)
                .options(joinedload(SimulationFranchiseState.franchise))
                .where(SimulationFranchiseState.room_config_id == room.id)
            )
            .unique()
            .all()
        )
        f_states_sorted = sorted(f_states, key=lambda fs: fs.franchise.code)

        franchise_rows: list[AuctionReportFranchiseRow] = []
        any_recon_failure = False
        for fs in f_states_sorted:
            _, comp, _, p_summary = _assemble_franchise_squad_data(
                db, room=room, franchise=fs.franchise, f_state=fs
            )
            if not p_summary.ledger_reconciled:
                any_recon_failure = True
            franchise_rows.append(
                AuctionReportFranchiseRow(
                    franchise=FranchiseSummary.model_validate(fs.franchise),
                    initial_purse_inr=p_summary.initial_purse_inr,
                    remaining_purse_inr=p_summary.remaining_purse_inr,
                    retention_deductions_inr=p_summary.retention_deductions_inr,
                    auction_spending_inr=p_summary.auction_spending_inr,
                    refunds_inr=p_summary.refunds_inr,
                    adjustments_inr=p_summary.adjustments_inr,
                    total_spent_inr=p_summary.total_spent_inr,
                    spending_percentage=Decimal(p_summary.spending_percentage),
                    ledger_reconciled=p_summary.ledger_reconciled,
                    squad_size=comp.total_players,
                    retained_count=comp.retained_count,
                    auction_purchased_count=comp.auction_purchased_count,
                    rtm_purchased_count=comp.rtm_purchased_count,
                    overseas_count=comp.overseas_count,
                    domestic_count=comp.domestic_count,
                    unverified_nationality_count=comp.unverified_nationality_count,
                    rtm_cards_remaining=p_summary.rtm_cards_remaining,
                )
            )

        lots = (
            db.scalars(
                select(SimulationAuctionLot)
                .options(
                    joinedload(SimulationAuctionLot.player),
                    joinedload(SimulationAuctionLot.winning_franchise),
                    joinedload(SimulationAuctionLot.source_auction_entry),
                )
                .where(SimulationAuctionLot.room_config_id == room.id)
                .order_by(SimulationAuctionLot.sequence_number.asc())
            )
            .unique()
            .all()
        )

        # Aggregate accepted & rejected bid counts cleanly from SimulationBid (without exposing actor_id).
        bid_counts_raw = db.execute(
            select(
                SimulationBid.lot_id,
                SimulationBid.bid_status,
                func.count(SimulationBid.id),
            )
            .where(SimulationBid.room_config_id == room.id)
            .group_by(SimulationBid.lot_id, SimulationBid.bid_status)
        ).all()
        accepted_by_lot: dict[uuid.UUID, int] = {}
        total_accepted_bids = 0
        total_rejected_bids = 0
        for lot_id, bid_status, cnt in bid_counts_raw:
            count_val = int(cnt or 0)
            if bid_status == "ACCEPTED":
                accepted_by_lot[lot_id] = count_val
                total_accepted_bids += count_val
            elif bid_status == "REJECTED":
                total_rejected_bids += count_val

        events_count = int(
            db.scalar(
                select(func.count(SimulationRoomEvent.id)).where(
                    SimulationRoomEvent.room_config_id == room.id
                )
            )
            or 0
        )

        lot_player_ids = list({lt.player_id for lt in lots})
        season_roles_by_player: dict[uuid.UUID, str | None] = {}
        entry_roles_by_player: dict[uuid.UUID, str | None] = {}
        if lot_player_ids:
            ps_rows = (
                db.scalars(
                    select(PlayerSeason)
                    .options(joinedload(PlayerSeason.season))
                    .where(PlayerSeason.player_id.in_(lot_player_ids))
                )
                .unique()
                .all()
            )
            for ps in sorted(
                ps_rows,
                key=lambda s: (
                    1 if s.season_id == room.rule_profile.season_id else 0,
                    s.season.year if s.season else 0,
                ),
                reverse=True,
            ):
                if ps.player_id not in season_roles_by_player:
                    norm = _normalize_role(ps.role)
                    if norm:
                        season_roles_by_player[ps.player_id] = norm

            pe_rows = (
                db.scalars(
                    select(AuctionPlayerEntry)
                    .options(joinedload(AuctionPlayerEntry.auction_event))
                    .where(AuctionPlayerEntry.player_id.in_(lot_player_ids))
                )
                .unique()
                .all()
            )
            for pe in sorted(
                pe_rows,
                key=lambda e: e.auction_event.auction_year if e.auction_event else 0,
                reverse=True,
            ):
                if pe.player_id not in entry_roles_by_player:
                    norm = _normalize_role(pe.player_category)
                    if norm:
                        entry_roles_by_player[pe.player_id] = norm

        sold_players: list[AuctionReportSoldPlayerRow] = []
        all_lot_rows: list[AuctionReportLotRow] = []

        sold_cnt = unsold_cnt = withdrawn_cnt = pending_cnt = active_cnt = 0
        total_auction_spend = 0
        highest_price: int | None = None
        highest_name: str | None = None

        verified_lots = partial_lots = unverified_lots = unverified_nat_lots = unverified_role_lots = 0
        custom_lots = 0

        for lt in lots:
            if lt.lot_status == "SOLD":
                sold_cnt += 1
            elif lt.lot_status == "UNSOLD":
                unsold_cnt += 1
            elif lt.lot_status == "WITHDRAWN":
                withdrawn_cnt += 1
            elif lt.lot_status == "PENDING":
                pending_cnt += 1
            elif lt.lot_status in ("OPEN", "PAUSED"):
                active_cnt += 1

            p = lt.player
            src_entry = lt.source_auction_entry
            nat = p.nationality_code.strip().upper() if p.nationality_code else None
            verified_os = None if nat is None else (nat != "IN")
            role_code = (
                season_roles_by_player.get(lt.player_id)
                or _normalize_role(lt.player_role)
                or entry_roles_by_player.get(lt.player_id)
            )
            role_display = _ROLE_LABELS.get(role_code or "", "Role not verified")
            attrs_verified = bool(nat is not None and role_code is not None)
            src_status = src_entry.source_status if src_entry else ("UNVERIFIED" if lt.pool_origin == "custom_simulation" else None)

            if nat is None:
                unverified_nat_lots += 1
            if role_code is None:
                unverified_role_lots += 1
            if lt.pool_origin == "custom_simulation":
                custom_lots += 1

            if attrs_verified and src_status == "VERIFIED":
                verified_lots += 1
            elif src_status in ("UNVERIFIED", "MISSING") or (nat is None and role_code is None):
                unverified_lots += 1
            else:
                partial_lots += 1

            acq_type: str | None = None
            if lt.lot_status == "SOLD":
                acq_type = (
                    "rtm_purchase"
                    if (src_entry is not None and src_entry.transaction_type == "rtm_purchase")
                    else "auction_purchase"
                )

            acc_bids = accepted_by_lot.get(lt.id, 0)
            all_lot_rows.append(
                AuctionReportLotRow(
                    lot_id=lt.id,
                    sequence_number=lt.sequence_number,
                    player_id=lt.player_id,
                    full_name=p.full_name,
                    nationality_code=nat,
                    is_overseas=verified_os,
                    role=role_code,
                    role_display=role_display,
                    lot_status=lt.lot_status,
                    acquisition_type=acq_type,
                    winning_franchise_code=lt.winning_franchise.code if lt.winning_franchise else None,
                    winning_franchise_name=lt.winning_franchise.name if lt.winning_franchise else None,
                    base_price_inr=lt.base_price_inr,
                    sold_price_inr=lt.sold_price_inr,
                    accepted_bid_count=acc_bids,
                    pool_origin=lt.pool_origin,
                    source_status=src_status,
                    attributes_verified=attrs_verified,
                )
            )

            if lt.lot_status == "SOLD" and lt.winning_franchise is not None and lt.sold_price_inr is not None:
                total_auction_spend += lt.sold_price_inr
                if highest_price is None or lt.sold_price_inr > highest_price:
                    highest_price = lt.sold_price_inr
                    highest_name = p.full_name

                sold_players.append(
                    AuctionReportSoldPlayerRow(
                        lot_id=lt.id,
                        sequence_number=lt.sequence_number,
                        player_id=lt.player_id,
                        full_name=p.full_name,
                        nationality_code=nat,
                        is_overseas=verified_os,
                        role=role_code,
                        role_display=role_display,
                        acquisition_type=acq_type or "auction_purchase",
                        winning_franchise=FranchiseSummary.model_validate(lt.winning_franchise),
                        base_price_inr=lt.base_price_inr,
                        sold_price_inr=lt.sold_price_inr,
                        bid_count=lt.bid_count,
                        accepted_bid_count=acc_bids,
                        pool_origin=lt.pool_origin,
                        source_status=src_status,
                        attributes_verified=attrs_verified,
                    )
                )

        notes: list[str] = []
        if room.status in ("DRAFT", "WAITING", "READY", "LIVE", "PAUSED"):
            notes.append(
                f"Room lifecycle status is '{room.status}'; counts reflect the committed state at report generation time."
            )
        if room.status == "CANCELLED":
            notes.append(
                "Room status is 'CANCELLED'; WITHDRAWN and PENDING lots are reported separately and never counted as UNSOLD."
            )
        if pending_cnt > 0 or withdrawn_cnt > 0:
            notes.append(
                f"Lot breakdown preserves strict status separation: {sold_cnt} SOLD, {unsold_cnt} UNSOLD, {withdrawn_cnt} WITHDRAWN, {pending_cnt} PENDING, {active_cnt} OPEN/PAUSED."
            )
        if unverified_nat_lots > 0:
            notes.append(f"{unverified_nat_lots} auction lot player(s) lack verified nationality.")
        if unverified_role_lots > 0:
            notes.append(f"{unverified_role_lots} auction lot player(s) lack verified roles.")
        if custom_lots > 0:
            notes.append(f"{custom_lots} lot(s) originated from simulation custom_simulation pools.")
        if room.rule_profile.status == "provisional":
            notes.append("Pinned rule profile status is PROVISIONAL.")
        if any_recon_failure:
            notes.append(
                "CRITICAL: One or more franchises failed FranchisePurseLedger reconciliation."
            )
        notes.append(
            f"Historical pool data for {room.mode.display_name} ({room.mode.pool_start_year}-{room.mode.pool_end_year}) reflects documented archival records rather than an assumed exhaustive pool."
        )

        financial_status = (
            "INCONSISTENT_RECONCILIATION_FAILED" if any_recon_failure else "RECONCILED"
        )
        recon_warning = (
            "INCONSISTENT FINANCIAL STATE: One or more franchise purse balances failed FranchisePurseLedger reconciliation."
            if any_recon_failure
            else None
        )

        return AuctionWideReportResponse(
            generated_at=now_utc,
            report_provenance="PostgreSQL snapshot over SimulationRoomConfig, SimulationFranchiseState, RetentionChoice, SimulationAuctionLot, SimulationBid, and FranchisePurseLedger.",
            financial_status=financial_status,
            reconciliation_warning=recon_warning,
            room_id=room.id,
            room_code=room.room_code,
            room_name=room.name,
            room_status=room.status,
            is_private=room.is_private,
            strict_completion_checks=room.strict_completion_checks,
            retentions_locked=room.retentions_locked,
            mode_code=room.mode.code,
            mode_display_name=room.mode.display_name,
            season_year=season_year,
            rule_profile_id=room.rule_profile.id,
            rule_profile_name=room.rule_profile.name,
            rule_profile_version=room.rule_profile.version,
            rule_profile_status=room.rule_profile.status,
            min_squad_size=room.rule_profile.min_squad_size,
            max_squad_size=room.rule_profile.max_squad_size,
            max_overseas_players=room.rule_profile.max_overseas_players,
            activity=AuctionActivitySummary(
                total_lots_generated=len(lots),
                sold_lots=sold_cnt,
                unsold_lots=unsold_cnt,
                withdrawn_lots=withdrawn_cnt,
                pending_lots=pending_cnt,
                open_or_paused_lots=active_cnt,
                total_bid_attempts=total_accepted_bids + total_rejected_bids,
                accepted_bids=total_accepted_bids,
                rejected_bids=total_rejected_bids,
                total_completed_auction_spend_inr=total_auction_spend,
                highest_sold_lot_price_inr=highest_price,
                highest_sold_player_name=highest_name,
                recent_events_count=events_count,
            ),
            participating_franchises=franchise_rows,
            sold_players=sold_players,
            all_lots=all_lot_rows,
            data_quality=DataQualitySummary(
                verified_records=verified_lots,
                partially_verified_records=partial_lots,
                unverified_or_missing_records=unverified_lots,
                unverified_nationality_count=unverified_nat_lots,
                unverified_role_count=unverified_role_lots,
                notes=notes,
            ),
        )


def export_franchise_squad_csv(report: FranchiseSquadReportResponse) -> tuple[bytes, str]:
    """Serialize FranchiseSquadReportResponse into UTF-8 CSV with formula-injection safety."""
    headers = [
        "room_code",
        "mode_code",
        "franchise_code",
        "franchise_name",
        "player_id",
        "full_name",
        "role",
        "nationality_code",
        "overseas_status",
        "acquisition_type",
        "slot_or_lot_number",
        "acquisition_price_inr",
        "base_price_inr",
        "attributes_verified",
        "verification_warnings",
        "historical_franchises",
        "historical_auction_year",
        "historical_source_status",
        "report_generated_at",
    ]
    rows: list[list[object]] = []
    gen_iso = report.generated_at.isoformat()
    for p in report.players:
        overseas_label = (
            "Unverified"
            if p.is_overseas is None
            else ("Overseas" if p.is_overseas else "Domestic")
        )
        slot_or_lot = (
            f"Slot #{p.slot_order}"
            if p.slot_order is not None
            else (f"Lot #{p.lot_sequence_number}" if p.lot_sequence_number is not None else "")
        )
        rows.append(
            [
                sanitize_csv_cell(report.room_code),
                sanitize_csv_cell(report.mode_code),
                sanitize_csv_cell(report.franchise.code),
                sanitize_csv_cell(report.franchise.name),
                str(p.player_id),
                sanitize_csv_cell(p.full_name),
                sanitize_csv_cell(p.role_display),
                sanitize_csv_cell(p.nationality_code or "Unverified"),
                sanitize_csv_cell(overseas_label),
                sanitize_csv_cell(p.acquisition_type),
                sanitize_csv_cell(slot_or_lot),
                int(p.acquisition_price_inr),
                "" if p.base_price_inr is None else int(p.base_price_inr),
                "VERIFIED" if p.attributes_verified else "UNVERIFIED",
                sanitize_csv_cell("; ".join(p.verification_warnings)),
                sanitize_csv_cell("; ".join(p.historical_context.historical_franchises)),
                "" if p.historical_context.auction_year is None else int(p.historical_context.auction_year),
                sanitize_csv_cell(p.historical_context.source_status or ""),
                sanitize_csv_cell(gen_iso),
            ]
        )
    ts = report.generated_at.strftime("%Y%m%dT%H%M%SZ")
    filename = f"ipl-arena-{safe_filename_part(report.room_code)}-{safe_filename_part(report.franchise.code)}-squad-{ts}.csv"
    return format_csv_rows(headers, rows), filename


def export_franchise_purse_csv(report: FranchisePurseReportResponse) -> tuple[bytes, str]:
    """Serialize FranchisePurseReportResponse transactions into exact integer INR UTF-8 CSV."""
    headers = [
        "room_code",
        "franchise_code",
        "financial_status",
        "transaction_id",
        "entry_type",
        "category_label",
        "player_name",
        "description",
        "amount_inr",
        "balance_after_inr",
        "reference_id",
        "idempotency_key",
        "created_at",
        "report_generated_at",
    ]
    rows: list[list[object]] = []
    gen_iso = report.generated_at.isoformat()
    for tx in report.transactions:
        rows.append(
            [
                sanitize_csv_cell(report.room_code),
                sanitize_csv_cell(report.purse.franchise.code),
                sanitize_csv_cell(report.financial_status),
                str(tx.id),
                sanitize_csv_cell(tx.entry_type),
                sanitize_csv_cell(tx.category_label),
                sanitize_csv_cell(tx.player_name or ""),
                sanitize_csv_cell(tx.description),
                int(tx.amount_inr),
                int(tx.balance_after_inr),
                sanitize_csv_cell(str(tx.reference_id) if tx.reference_id else ""),
                sanitize_csv_cell(tx.idempotency_key),
                sanitize_csv_cell(tx.created_at.isoformat()),
                sanitize_csv_cell(gen_iso),
            ]
        )
    ts = report.generated_at.strftime("%Y%m%dT%H%M%SZ")
    filename = f"ipl-arena-{safe_filename_part(report.room_code)}-{safe_filename_part(report.purse.franchise.code)}-purse-{ts}.csv"
    return format_csv_rows(headers, rows), filename


def export_auction_wide_results_csv(report: AuctionWideReportResponse) -> tuple[bytes, str]:
    """Serialize all auction lots/results in the room into UTF-8 CSV."""
    headers = [
        "room_code",
        "room_status",
        "mode_code",
        "lot_sequence",
        "lot_id",
        "player_id",
        "player_name",
        "role",
        "nationality_code",
        "lot_status",
        "acquisition_type",
        "winning_franchise_code",
        "winning_franchise_name",
        "base_price_inr",
        "sold_price_inr",
        "accepted_bid_count",
        "pool_origin",
        "source_status",
        "attributes_verified",
        "report_generated_at",
    ]
    rows: list[list[object]] = []
    gen_iso = report.generated_at.isoformat()
    for lt in report.all_lots:
        rows.append(
            [
                sanitize_csv_cell(report.room_code),
                sanitize_csv_cell(report.room_status),
                sanitize_csv_cell(report.mode_code),
                int(lt.sequence_number),
                str(lt.lot_id),
                str(lt.player_id),
                sanitize_csv_cell(lt.full_name),
                sanitize_csv_cell(lt.role_display),
                sanitize_csv_cell(lt.nationality_code or "Unverified"),
                sanitize_csv_cell(lt.lot_status),
                sanitize_csv_cell(lt.acquisition_type or ""),
                sanitize_csv_cell(lt.winning_franchise_code or ""),
                sanitize_csv_cell(lt.winning_franchise_name or ""),
                int(lt.base_price_inr),
                "" if lt.sold_price_inr is None else int(lt.sold_price_inr),
                int(lt.accepted_bid_count),
                sanitize_csv_cell(lt.pool_origin),
                sanitize_csv_cell(lt.source_status or ""),
                "VERIFIED" if lt.attributes_verified else "UNVERIFIED",
                sanitize_csv_cell(gen_iso),
            ]
        )
    ts = report.generated_at.strftime("%Y%m%dT%H%M%SZ")
    filename = f"ipl-arena-{safe_filename_part(report.room_code)}-auction-results-{ts}.csv"
    return format_csv_rows(headers, rows), filename


def export_auction_franchises_csv(report: AuctionWideReportResponse) -> tuple[bytes, str]:
    """Serialize franchise-wise auction summary rows into UTF-8 CSV."""
    headers = [
        "room_code",
        "room_status",
        "mode_code",
        "franchise_code",
        "franchise_name",
        "initial_purse_inr",
        "remaining_purse_inr",
        "retention_deductions_inr",
        "auction_spending_inr",
        "refunds_inr",
        "adjustments_inr",
        "total_spent_inr",
        "spending_percentage",
        "ledger_reconciled",
        "squad_size",
        "retained_count",
        "auction_purchased_count",
        "rtm_purchased_count",
        "domestic_count",
        "overseas_count",
        "unverified_nationality_count",
        "rtm_cards_remaining",
        "report_generated_at",
    ]
    rows: list[list[object]] = []
    gen_iso = report.generated_at.isoformat()
    for fr in report.participating_franchises:
        rows.append(
            [
                sanitize_csv_cell(report.room_code),
                sanitize_csv_cell(report.room_status),
                sanitize_csv_cell(report.mode_code),
                sanitize_csv_cell(fr.franchise.code),
                sanitize_csv_cell(fr.franchise.name),
                int(fr.initial_purse_inr),
                int(fr.remaining_purse_inr),
                int(fr.retention_deductions_inr),
                int(fr.auction_spending_inr),
                int(fr.refunds_inr),
                int(fr.adjustments_inr),
                int(fr.total_spent_inr),
                str(fr.spending_percentage),
                "RECONCILED" if fr.ledger_reconciled else "FAILED",
                int(fr.squad_size),
                int(fr.retained_count),
                int(fr.auction_purchased_count),
                int(fr.rtm_purchased_count),
                int(fr.domestic_count),
                int(fr.overseas_count),
                int(fr.unverified_nationality_count),
                int(fr.rtm_cards_remaining),
                sanitize_csv_cell(gen_iso),
            ]
        )
    ts = report.generated_at.strftime("%Y%m%dT%H%M%SZ")
    filename = f"ipl-arena-{safe_filename_part(report.room_code)}-franchise-summary-{ts}.csv"
    return format_csv_rows(headers, rows), filename
