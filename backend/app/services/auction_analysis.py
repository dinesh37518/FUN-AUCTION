from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import logging
from typing import Any, Callable
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.auth import AuthenticatedUser
from app.config import Settings, get_settings
from app.models import (
    AuctionAnalysisRun,
    AuctionFranchiseAnalysis,
    AuctionScoringProfile,
    PlayerSeasonStatistics,
    RuleProfile,
    Season,
    SimulationFranchiseState,
    SimulationRoomConfig,
    SimulationRoomEvent,
)
from app.realtime.publisher import append_room_event, publish_committed_room_events
from app.schemas.arena import (
    AnalysisLeaderboardEntryRead,
    AuctionAnalysisLeaderboardResponse,
    AuctionAnalysisRetryResponse,
    AuctionAnalysisRunRead,
    AuctionCompleteAnalysisResponse,
    CategoryScoreBreakdownRead,
    DataCoverageSummaryRead,
    FranchiseAnalysisDetailResponse,
    FranchiseSummary,
    GeminiFranchiseAnalysisOutput,
    SquadPlayerItem,
)
from app.services.gemini_analysis import (
    build_sanitized_gemini_prompt_payload,
    generate_franchise_gemini_analysis,
)
from app.services.rules_engine import (
    RuleConflictError,
    RuleEngineError,
    RuleForbiddenError,
    RuleNotFoundError,
)
from app.services.squad_reports import (
    _assemble_franchise_squad_data,
    authorize_franchise_access,
    authorize_room_member_read,
)

logger = logging.getLogger(__name__)

DEFAULT_SCORING_PROFILE_NAME = "default_balanced_ipl_v1"
DEFAULT_SCORING_PROFILE_V2_NAME = "default_balanced_ipl_v2"
V1_SCORING_PROFILE_ID = uuid.UUID("66000000-0000-4000-8000-000000000001")
V2_SCORING_PROFILE_ID = uuid.UUID("66000000-0000-4000-8000-000000000002")

DEFAULT_SCORING_WEIGHTS: dict[str, int] = {
    "squad_composition": 20,
    "batting_strength": 15,
    "bowling_strength": 20,
    "all_rounder_balance": 10,
    "wicketkeeper_coverage": 5,
    "overseas_balance": 10,
    "squad_depth": 10,
    "purse_utilization": 10,
}

CATEGORY_LABELS: dict[str, str] = {
    "squad_composition": "Squad Composition & Rule Compliance",
    "batting_strength": "Batting Strength & Depth",
    "bowling_strength": "Bowling Strength & Variety",
    "all_rounder_balance": "All-Rounder Balance",
    "wicketkeeper_coverage": "Wicketkeeper Coverage",
    "overseas_balance": "Overseas Player Balance",
    "squad_depth": "Squad Depth & Role Coverage",
    "purse_utilization": "Purse Utilization & Auction Efficiency",
}

TIE_BREAKER_POLICY = (
    "deterministic_score_desc,rule_compliant_desc,core_balance_desc,remaining_purse_desc,shared_rank_on_tie"
)

_QUANT_2 = Decimal("0.01")
_QUANT_4 = Decimal("0.0001")
_NEUTRAL_STATS_FACTOR = Decimal("0.70")
_V2_NEUTRAL_STATS_FACTOR = Decimal("0.55")
_V2_UNKNOWN_BAT_UNIT = Decimal("0.30")
_V2_UNKNOWN_BOWL_UNIT = Decimal("0.30")
_V2_UNKNOWN_AR_UNIT = Decimal("0.25")
_V2_UNKNOWN_AR_CAP = Decimal("1.50")
_V2_UNKNOWN_BUCKET_FACTOR = Decimal("0.35")


def is_v2_scoring_profile(*, profile_name: str, profile_version: int) -> bool:
    """Return True if the pinned scoring profile requires the Phase 6.8 V2 evaluator."""
    return profile_name == DEFAULT_SCORING_PROFILE_V2_NAME or int(profile_version) >= 2

_analysis_wakeup_callback: Callable[[], None] | None = None


def set_analysis_wakeup_callback(callback: Callable[[], None] | None) -> None:
    """Register background worker wakeup trigger invoked after transaction commit."""
    global _analysis_wakeup_callback
    _analysis_wakeup_callback = callback


def notify_analysis_worker() -> None:
    if _analysis_wakeup_callback is not None:
        try:
            _analysis_wakeup_callback()
        except Exception:
            logger.debug("Ignoring analysis wakeup callback failure", exc_info=True)


def _q2(val: Decimal) -> Decimal:
    return val.quantize(_QUANT_2, rounding=ROUND_HALF_UP)


def _q4(val: Decimal) -> Decimal:
    return val.quantize(_QUANT_4, rounding=ROUND_HALF_UP)


def _clamp_decimal(val: Decimal, low: Decimal = Decimal("0"), high: Decimal = Decimal("1")) -> Decimal:
    if val < low:
        return low
    if val > high:
        return high
    return val


def _confidence_for_ratio(ratio: Decimal) -> str:
    if ratio >= Decimal("0.75"):
        return "HIGH"
    if ratio >= Decimal("0.35"):
        return "MODERATE"
    return "LIMITED"


def validate_scoring_weights(weights: dict[str, int]) -> dict[str, int]:
    expected_keys = set(DEFAULT_SCORING_WEIGHTS.keys())
    if set(weights.keys()) != expected_keys:
        raise RuleEngineError("Scoring profile weights must include all 8 required evaluation categories.")
    cleaned = {k: int(v) for k, v in weights.items()}
    if any(v < 0 for v in cleaned.values()):
        raise RuleEngineError("Scoring category weights cannot be negative.")
    if sum(cleaned.values()) != 100:
        raise RuleEngineError("Scoring category weights must total exactly 100.")
    return cleaned


def ensure_default_scoring_profile(db: Session) -> AuctionScoringProfile:
    """Fetch active scoring profile (V2 default for new rooms) while keeping V1 immutable."""
    active = db.scalar(
        select(AuctionScoringProfile).where(AuctionScoringProfile.active.is_(True))
    )
    if active is not None:
        validate_scoring_weights(active.scoring_weights)
        return active

    existing_v1 = db.scalar(
        select(AuctionScoringProfile).where(
            AuctionScoringProfile.profile_name == DEFAULT_SCORING_PROFILE_NAME,
            AuctionScoringProfile.version == 1,
        )
    )
    if existing_v1 is None:
        existing_v1 = AuctionScoringProfile(
            id=V1_SCORING_PROFILE_ID,
            profile_name=DEFAULT_SCORING_PROFILE_NAME,
            version=1,
            scoring_weights=dict(DEFAULT_SCORING_WEIGHTS),
            active=False,
            description="Default versioned IPL Auction Arena scoring weights totaling 100 points.",
        )
        db.add(existing_v1)
        db.flush()

    existing_v2 = db.scalar(
        select(AuctionScoringProfile).where(
            AuctionScoringProfile.profile_name == DEFAULT_SCORING_PROFILE_V2_NAME,
            AuctionScoringProfile.version == 2,
        )
    )
    if existing_v2 is not None:
        existing_v2.active = True
        db.flush()
        return existing_v2

    profile_v2 = AuctionScoringProfile(
        id=V2_SCORING_PROFILE_ID,
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME,
        version=2,
        scoring_weights=dict(DEFAULT_SCORING_WEIGHTS),
        active=True,
        description=(
            "Calibrated Phase 6.8 IPL scoring profile with 0.55 stats prior, "
            "conservative 0.30 unknown-role allocation, explicit evidence disclosures, "
            "and empty-squad AI short-circuit."
        ),
    )
    db.add(profile_v2)
    db.flush()
    return profile_v2


def resolve_scoring_profile(
    db: Session,
    *,
    profile_name: str | None = None,
    profile_version: int | None = None,
) -> AuctionScoringProfile:
    """Resolve an explicit scoring profile by name/version, or fall back to active default."""
    if not profile_name and profile_version is None:
        return ensure_default_scoring_profile(db)

    ensure_default_scoring_profile(db)
    stmt = select(AuctionScoringProfile)
    if profile_name:
        stmt = stmt.where(AuctionScoringProfile.profile_name == profile_name.strip())
    if profile_version is not None:
        stmt = stmt.where(AuctionScoringProfile.version == int(profile_version))
    resolved = db.scalar(stmt.order_by(AuctionScoringProfile.version.desc()))
    if resolved is None:
        raise RuleNotFoundError(
            f"Scoring profile '{profile_name or '*'}' (version={profile_version or 'latest'}) not found."
        )
    validate_scoring_weights(resolved.scoring_weights)
    return resolved


def create_scoring_profile_version(
    db: Session,
    *,
    profile_name: str,
    weights: dict[str, int],
    activate: bool = True,
    description: str | None = None,
) -> AuctionScoringProfile:
    """Create a new immutable version of scoring weights totaling 100 points."""
    cleaned = validate_scoring_weights(weights)
    max_ver = (
        db.scalar(
            select(func.coalesce(func.max(AuctionScoringProfile.version), 0)).where(
                AuctionScoringProfile.profile_name == profile_name
            )
        )
        or 0
    )
    if activate:
        existing_active = db.scalars(
            select(AuctionScoringProfile).where(AuctionScoringProfile.active.is_(True))
        ).all()
        for row in existing_active:
            row.active = False
        db.flush()

    created = AuctionScoringProfile(
        profile_name=profile_name,
        version=int(max_ver) + 1,
        scoring_weights=cleaned,
        active=activate,
        description=description,
    )
    db.add(created)
    db.flush()
    return created


def enqueue_completion_analysis_run(
    db: Session,
    *,
    room: SimulationRoomConfig,
    trigger_event: SimulationRoomEvent,
    actor_id: str,
) -> tuple[AuctionAnalysisRun, SimulationRoomEvent | None]:
    """Idempotently enqueue an initial analysis run inside the COMPLETED transition transaction."""
    if room.status != "COMPLETED":
        raise RuleConflictError("Analysis runs can only be triggered for COMPLETED auctions.")

    existing = db.scalar(
        select(AuctionAnalysisRun).where(AuctionAnalysisRun.trigger_event_id == trigger_event.id)
    )
    if existing is not None:
        return existing, None

    inflight = db.scalar(
        select(AuctionAnalysisRun).where(
            AuctionAnalysisRun.room_config_id == room.id,
            AuctionAnalysisRun.status.in_(("PENDING", "PROCESSING")),
        )
    )
    if inflight is not None:
        return inflight, None

    if room.scoring_profile_id is not None:
        profile = db.scalar(
            select(AuctionScoringProfile).where(AuctionScoringProfile.id == room.scoring_profile_id)
        )
        if profile is None:
            profile = ensure_default_scoring_profile(db)
    else:
        profile = ensure_default_scoring_profile(db)
    max_ver = (
        db.scalar(
            select(func.coalesce(func.max(AuctionAnalysisRun.analysis_version), 0)).where(
                AuctionAnalysisRun.room_config_id == room.id
            )
        )
        or 0
    )
    run = AuctionAnalysisRun(
        room_config_id=room.id,
        scoring_profile_id=profile.id,
        trigger_event_id=trigger_event.id,
        scoring_profile_version=profile.version,
        analysis_version=int(max_ver) + 1,
        status="PENDING",
        ai_overall_status="PENDING",
        idempotency_key=f"completion:{trigger_event.id}",
        tie_breaker_policy=TIE_BREAKER_POLICY,
        triggered_by_actor_id=actor_id,
    )
    db.add(run)
    db.flush()

    started_ev = append_room_event(
        db,
        room_id=room.id,
        event_type="AUCTION_ANALYSIS_STARTED",
        from_state="COMPLETED",
        to_state="COMPLETED",
        actor_id=actor_id,
        actor_role="system",
        reason=f"Queued post-auction performance analysis v{run.analysis_version}.",
        metadata_json={
            "analysis_run_id": str(run.id),
            "analysis_version": run.analysis_version,
            "scoring_profile_version": run.scoring_profile_version,
        },
    )
    return run, started_ev


def request_room_analysis_retry(
    db: Session,
    *,
    room_id: uuid.UUID,
    actor_id: str,
    actor_role: str,
    force_new_version: bool = False,
    scoring_profile_name: str | None = None,
    scoring_profile_version: int | None = None,
) -> AuctionAnalysisRetryResponse:
    """Allow an authorized room controller to retry failed/incomplete AI or trigger a new immutable version."""
    room = db.scalar(
        select(SimulationRoomConfig)
        .where(SimulationRoomConfig.id == room_id)
        .with_for_update()
    )
    if room is None:
        raise RuleNotFoundError("Simulation room not found.")
    if actor_role.strip().lower() != "controller" or actor_id.strip() != room.controller_id:
        raise RuleForbiddenError(
            "Only the authorized room controller may perform this auction control action."
        )

    if room.status != "COMPLETED":
        raise RuleConflictError(
            f"Auction analysis is only available for COMPLETED rooms (current state: {room.status})."
        )

    inflight = db.scalar(
        select(AuctionAnalysisRun).where(
            AuctionAnalysisRun.room_config_id == room.id,
            AuctionAnalysisRun.status.in_(("PENDING", "PROCESSING")),
        )
    )
    if inflight is not None:
        raise RuleConflictError("An auction analysis run is already in progress for this room.")

    if scoring_profile_name or scoring_profile_version is not None:
        profile = resolve_scoring_profile(
            db,
            profile_name=scoring_profile_name,
            profile_version=scoring_profile_version,
        )
    elif room.scoring_profile_id is not None:
        pinned = db.scalar(
            select(AuctionScoringProfile).where(AuctionScoringProfile.id == room.scoring_profile_id)
        )
        profile = pinned or ensure_default_scoring_profile(db)
    else:
        profile = ensure_default_scoring_profile(db)

    latest = db.scalar(
        select(AuctionAnalysisRun)
        .where(AuctionAnalysisRun.room_config_id == room.id)
        .order_by(AuctionAnalysisRun.analysis_version.desc())
    )
    switching_profile = latest is not None and latest.scoring_profile_id != profile.id
    if (
        latest is not None
        and not force_new_version
        and not switching_profile
        and latest.status == "COMPLETED"
        and latest.ai_overall_status == "COMPLETED"
    ):
        raise RuleConflictError("Latest analysis version is already complete with AI insights.")

    # Cooldown guard: prevent rapid repeated AI retry spam within 10 seconds on the same profile.
    now = datetime.now(timezone.utc)
    if (
        latest is not None
        and not switching_profile
        and (now - latest.triggered_at).total_seconds() < 10
        and latest.status != "FAILED"
    ):
        if force_new_version:
            raise RuleConflictError("Please wait briefly before requesting another reanalysis version.")

    next_version = (latest.analysis_version + 1) if latest is not None else 1
    run = AuctionAnalysisRun(
        room_config_id=room.id,
        scoring_profile_id=profile.id,
        trigger_event_id=None,
        scoring_profile_version=profile.version,
        analysis_version=next_version,
        status="PENDING",
        ai_overall_status="PENDING",
        idempotency_key=f"manual:{room.id}:v{next_version}:{uuid.uuid4().hex[:8]}",
        tie_breaker_policy=TIE_BREAKER_POLICY,
        triggered_by_actor_id=actor_id,
    )
    db.add(run)
    db.flush()

    started_ev = append_room_event(
        db,
        room_id=room.id,
        event_type="AUCTION_ANALYSIS_STARTED",
        from_state="COMPLETED",
        to_state="COMPLETED",
        actor_id=actor_id,
        actor_role="controller",
        reason=f"Controller triggered auction analysis v{run.analysis_version}.",
        metadata_json={
            "analysis_run_id": str(run.id),
            "analysis_version": run.analysis_version,
            "scoring_profile_version": run.scoring_profile_version,
        },
    )
    db.commit()
    publish_committed_room_events([started_ev])
    notify_analysis_worker()

    return AuctionAnalysisRetryResponse(
        room_id=room.id,
        analysis_run=_serialize_run(run, room=room, profile=profile),
        message=f"Enqueued immutable analysis run v{run.analysis_version}.",
    )


@dataclass
class _PlayerStatsAggregate:
    has_mode_stats: bool
    has_any_stats: bool
    matches: int
    runs: int
    wickets: int
    batting_avg: Decimal | None
    strike_rate: Decimal | None
    economy_rate: Decimal | None
    bowling_avg: Decimal | None
    fifties: int
    hundreds: int


def _load_player_stats_aggregates(
    db: Session,
    *,
    player_ids: list[uuid.UUID],
    start_year: int,
    end_year: int,
) -> dict[uuid.UUID, _PlayerStatsAggregate]:
    if not player_ids:
        return {}

    rows = (
        db.scalars(
            select(PlayerSeasonStatistics)
            .options(joinedload(PlayerSeasonStatistics.season))
            .where(PlayerSeasonStatistics.player_id.in_(player_ids))
        )
        .unique()
        .all()
    )
    by_player: dict[uuid.UUID, list[PlayerSeasonStatistics]] = {}
    for row in rows:
        by_player.setdefault(row.player_id, []).append(row)

    out: dict[uuid.UUID, _PlayerStatsAggregate] = {}
    for pid, stat_list in by_player.items():
        mode_rows = [
            r
            for r in stat_list
            if r.season is not None and start_year <= int(r.season.year) <= end_year
        ]
        chosen = mode_rows if mode_rows else stat_list
        matches = sum(int(r.matches_played or 0) for r in chosen)
        runs = sum(int(r.runs or 0) for r in chosen)
        wickets = sum(int(r.wickets or 0) for r in chosen)
        fifties = sum(int(r.fifties or 0) for r in chosen)
        hundreds = sum(int(r.hundreds or 0) for r in chosen)

        bat_avgs = [r.batting_average for r in chosen if r.batting_average is not None]
        srs = [r.strike_rate for r in chosen if r.strike_rate is not None]
        econs = [r.economy_rate for r in chosen if r.economy_rate is not None]
        bowl_avgs = [r.bowling_average for r in chosen if r.bowling_average is not None]

        out[pid] = _PlayerStatsAggregate(
            has_mode_stats=bool(mode_rows),
            has_any_stats=True,
            matches=matches,
            runs=runs,
            wickets=wickets,
            batting_avg=(sum(bat_avgs, Decimal("0")) / Decimal(len(bat_avgs))) if bat_avgs else None,
            strike_rate=(sum(srs, Decimal("0")) / Decimal(len(srs))) if srs else None,
            economy_rate=(sum(econs, Decimal("0")) / Decimal(len(econs))) if econs else None,
            bowling_avg=(sum(bowl_avgs, Decimal("0")) / Decimal(len(bowl_avgs))) if bowl_avgs else None,
            fifties=fifties,
            hundreds=hundreds,
        )
    return out


def _score_batting_quality(
    stat: _PlayerStatsAggregate,
    *,
    neutral_factor: Decimal = _NEUTRAL_STATS_FACTOR,
) -> Decimal:
    """Compute bounded [0.45, 1.00] batting quality factor from verified season stats."""
    avg_factor = (
        _clamp_decimal((stat.batting_avg or Decimal("22")) / Decimal("38"), Decimal("0.40"), Decimal("1"))
        if stat.batting_avg is not None
        else neutral_factor
    )
    sr_factor = (
        _clamp_decimal((stat.strike_rate or Decimal("125")) / Decimal("148"), Decimal("0.45"), Decimal("1"))
        if stat.strike_rate is not None
        else neutral_factor
    )
    vol_factor = _clamp_decimal(Decimal(stat.runs) / Decimal("1200"), Decimal("0.45"), Decimal("1"))
    return _q4(avg_factor * Decimal("0.40") + sr_factor * Decimal("0.35") + vol_factor * Decimal("0.25"))


def _score_bowling_quality(
    stat: _PlayerStatsAggregate,
    *,
    neutral_factor: Decimal = _NEUTRAL_STATS_FACTOR,
) -> Decimal:
    """Compute bounded [0.45, 1.00] bowling quality factor from verified season stats."""
    if stat.economy_rate is not None:
        # Lower economy is better: <=6.5 -> 1.00, 10.5 -> 0.45
        econ_factor = _clamp_decimal(
            Decimal("1.00") - ((stat.economy_rate - Decimal("6.50")) / Decimal("7.20")),
            Decimal("0.45"),
            Decimal("1.00"),
        )
    else:
        econ_factor = neutral_factor
    if stat.bowling_avg is not None and stat.bowling_avg > Decimal("0"):
        bavg_factor = _clamp_decimal(
            Decimal("1.00") - ((stat.bowling_avg - Decimal("18.0")) / Decimal("34.0")),
            Decimal("0.45"),
            Decimal("1.00"),
        )
    else:
        bavg_factor = neutral_factor
    wkt_factor = _clamp_decimal(Decimal(stat.wickets) / Decimal("45"), Decimal("0.45"), Decimal("1"))
    return _q4(wkt_factor * Decimal("0.40") + econ_factor * Decimal("0.35") + bavg_factor * Decimal("0.25"))


def _compute_evidence_metrics(
    *,
    total_players: int,
    verified_roles: int,
    verified_nats: int,
    stats_players: int,
    min_squad_size: int,
) -> tuple[Decimal, Decimal, Decimal, Decimal, str, bool]:
    """Return role_cov, nat_cov, stats_cov, overall_coverage_pct, confidence_tier, evidence_sufficient."""
    if total_players <= 0:
        return Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0.00"), "INSUFFICIENT", False
    role_cov = Decimal(verified_roles) / Decimal(total_players)
    nat_cov = Decimal(verified_nats) / Decimal(total_players)
    stats_cov = Decimal(stats_players) / Decimal(total_players)
    overall_pct = _q2(
        (Decimal("0.45") * role_cov + Decimal("0.35") * stats_cov + Decimal("0.20") * nat_cov)
        * Decimal("100")
    )
    sparse_threshold = max(1, (int(min_squad_size) + 1) // 2)
    if total_players < sparse_threshold or overall_pct < Decimal("35.00"):
        return role_cov, nat_cov, stats_cov, overall_pct, "LIMITED", False
    if overall_pct < Decimal("75.00") or total_players < int(min_squad_size):
        sufficient = role_cov >= Decimal("0.50") and total_players >= sparse_threshold
        return role_cov, nat_cov, stats_cov, overall_pct, "MODERATE", sufficient
    return role_cov, nat_cov, stats_cov, overall_pct, "HIGH", True


def _score_purse_utilization(
    *,
    purse_summary: Any,
    rules: RuleProfile,
    total_players: int,
    empty_note: str,
) -> tuple[Decimal, list[str], int, int, int]:
    """Compute bounded purse efficiency ratio [0, 1] and disclosed notes."""
    initial_purse = int(purse_summary.initial_purse_inr)
    remaining_purse = int(purse_summary.remaining_purse_inr)
    total_spent = int(purse_summary.total_spent_inr)
    if initial_purse <= 0 or total_players == 0:
        return (
            Decimal("0") if total_players == 0 else Decimal("0.50"),
            [empty_note],
            initial_purse,
            remaining_purse,
            total_spent,
        )
    spent_fraction = Decimal(total_spent) / Decimal(initial_purse)
    if spent_fraction >= Decimal("0.70"):
        deploy_score = _clamp_decimal(Decimal("1.00") - max(Decimal("0"), spent_fraction - Decimal("0.98")) * Decimal("2"))
    else:
        deploy_score = _clamp_decimal(spent_fraction / Decimal("0.70"), Decimal("0.25"), Decimal("0.95"))
    avg_cost = Decimal(total_spent) / Decimal(total_players)
    target_avg = Decimal(initial_purse) / Decimal(max(1, rules.min_squad_size))
    efficiency = (
        Decimal("1.00")
        if avg_cost <= target_avg * Decimal("1.15")
        else _clamp_decimal(target_avg / avg_cost, Decimal("0.50"), Decimal("1.00"))
    )
    reconcile_factor = Decimal("1.00") if purse_summary.ledger_reconciled else Decimal("0.00")
    ratio = (deploy_score * Decimal("0.55") + efficiency * Decimal("0.45")) * reconcile_factor
    notes = [
        f"Spent {total_spent:,} INR of {initial_purse:,} INR ({purse_summary.spending_percentage}%); "
        f"remaining {remaining_purse:,} INR.",
        "Ledger reconciled." if purse_summary.ledger_reconciled else "Ledger reconciliation failed.",
    ]
    return ratio, notes, initial_purse, remaining_purse, total_spent


def _build_category_entry(
    key: str,
    *,
    ratio: Decimal,
    max_weight: int,
    coverage_ratio: Decimal,
    notes: list[str],
) -> dict[str, Any]:
    clamped = _clamp_decimal(ratio)
    pts = _q2(clamped * Decimal(max_weight))
    cov = _clamp_decimal(coverage_ratio)
    return {
        "key": key,
        "label": CATEGORY_LABELS[key],
        "score": float(pts),
        "score_decimal": str(pts),
        "max_weight": int(max_weight),
        "coverage_ratio": float(_q4(cov)),
        "confidence": _confidence_for_ratio(cov),
        "notes": notes,
    }


def _assemble_scored_franchise_result(
    *,
    franchise_state: SimulationFranchiseState,
    rules: RuleProfile,
    players: list[SquadPlayerItem],
    composition: Any,
    validation: Any,
    categories: dict[str, dict[str, Any]],
    data_coverage: dict[str, Any],
    stats_by_player: dict[uuid.UUID, _PlayerStatsAggregate],
    initial_purse: int,
    remaining_purse: int,
    total_spent: int,
    purse_ledger_reconciled: bool,
    scoring_profile_version: int,
    scoring_profile_name: str,
) -> dict[str, Any]:
    total_players = len(players)
    total_score = _q2(
        sum((Decimal(cat["score_decimal"]) for cat in categories.values()), Decimal("0"))
    )
    total_score = _clamp_decimal(total_score, Decimal("0.00"), Decimal("100.00"))
    core_balance = _q2(
        Decimal(categories["squad_composition"]["score_decimal"])
        + Decimal(categories["batting_strength"]["score_decimal"])
        + Decimal(categories["bowling_strength"]["score_decimal"])
        + Decimal(categories["wicketkeeper_coverage"]["score_decimal"])
    )
    effective_os = max(
        int(composition.overseas_count),
        sum(1 for p in players if p.is_overseas_in_room),
    )
    roster_snapshot = [
        {
            "player_id": str(p.player_id),
            "full_name": p.full_name,
            "role": p.role,
            "acquisition_type": p.acquisition_type,
            "acquisition_price_inr": int(p.acquisition_price_inr),
            "is_overseas": p.is_overseas if p.is_overseas is not None else p.is_overseas_in_room,
            "has_verified_season_stats": p.player_id in stats_by_player,
        }
        for p in players
    ]
    return {
        "franchise_state": franchise_state,
        "franchise_code": franchise_state.franchise.code,
        "franchise_name": franchise_state.franchise.name,
        "deterministic_score": total_score,
        "rule_compliant": bool(validation.valid),
        "core_balance": core_balance,
        "remaining_purse_inr": remaining_purse,
        "initial_purse_inr": initial_purse,
        "total_spent_inr": total_spent,
        "squad_size": total_players,
        "overseas_count": effective_os,
        "retained_count": int(composition.retained_count),
        "auction_purchased_count": int(composition.auction_purchased_count),
        "rtm_purchased_count": int(composition.rtm_purchased_count),
        "category_scores": categories,
        "data_coverage": data_coverage,
        "scoring_inputs_snapshot": {
            "scoring_profile_name": scoring_profile_name,
            "scoring_profile_version": int(scoring_profile_version),
            "rule_profile_id": str(rules.id),
            "rule_profile_version": rules.version,
            "rule_compliant": bool(validation.valid),
            "squad_size": total_players,
            "overseas_count": effective_os,
            "retained_count": int(composition.retained_count),
            "auction_purchased_count": int(composition.auction_purchased_count),
            "rtm_purchased_count": int(composition.rtm_purchased_count),
            "initial_purse_inr": initial_purse,
            "remaining_purse_inr": remaining_purse,
            "total_spent_inr": total_spent,
            "ledger_reconciled": bool(purse_ledger_reconciled),
            "roster": roster_snapshot,
        },
    }


def _score_single_franchise_v1(
    *,
    room: SimulationRoomConfig,
    rules: RuleProfile,
    franchise_state: SimulationFranchiseState,
    players: list[SquadPlayerItem],
    composition: Any,
    validation: Any,
    purse_summary: Any,
    weights: dict[str, int],
    stats_by_player: dict[uuid.UUID, _PlayerStatsAggregate],
) -> dict[str, Any]:
    """Immutable V1 evaluator preserving exact Phase 6.6 historical scoring behavior."""
    total_players = len(players)
    verified_roles = total_players - int(composition.unknown_unclassified)
    verified_nats = int(composition.domestic_count) + int(composition.overseas_count)
    stats_players = sum(1 for p in players if p.player_id in stats_by_player)

    role_cov = Decimal(verified_roles) / Decimal(total_players) if total_players > 0 else Decimal("0")
    nat_cov = Decimal(verified_nats) / Decimal(total_players) if total_players > 0 else Decimal("0")
    stats_cov = Decimal(stats_players) / Decimal(total_players) if total_players > 0 else Decimal("0")

    limitations: list[str] = []
    if total_players == 0:
        limitations.append("Franchise finished the auction with 0 acquired players.")
    elif total_players < rules.min_squad_size:
        limitations.append(
            f"Incomplete squad ({total_players}/{rules.min_squad_size} required minimum)."
        )
    if composition.unverified_role_count > 0:
        limitations.append(
            f"Player role unverified for {composition.unverified_role_count} squad member(s); scored without fabricating roles."
        )
    if composition.unverified_nationality_count > 0:
        limitations.append(
            f"Nationality unverified for {composition.unverified_nationality_count} squad member(s)."
        )
    missing_stats = total_players - stats_players
    if missing_stats > 0:
        limitations.append(
            f"Historical season statistics unavailable for {missing_stats}/{total_players} player(s); neutral baseline used for missing stats."
        )

    # 1. Squad Composition & Rule Compliance (20)
    if total_players == 0:
        comp_ratio = Decimal("0")
        comp_notes = ["No players retained or purchased."]
    else:
        size_ratio = _clamp_decimal(Decimal(total_players) / Decimal(max(1, rules.min_squad_size)))
        if total_players > rules.max_squad_size:
            size_ratio = max(Decimal("0.40"), size_ratio - Decimal("0.30"))
        diversity_hits = sum(
            [
                1 if composition.wicketkeepers >= 1 else 0,
                1 if composition.batters >= 3 else 0,
                1 if composition.all_rounders >= 2 else 0,
                1 if composition.bowlers >= 4 else 0,
            ]
        )
        diversity_ratio = Decimal(diversity_hits) / Decimal("4")
        compliance_factor = Decimal("1.00") if validation.valid else Decimal("0.72")
        comp_ratio = (size_ratio * Decimal("0.45") + diversity_ratio * Decimal("0.35") + compliance_factor * Decimal("0.20"))
        if not purse_summary.ledger_reconciled:
            comp_ratio *= Decimal("0.50")
        comp_notes = [
            f"Squad size {total_players} (target {rules.min_squad_size}-{rules.max_squad_size}); "
            f"roles W:{composition.wicketkeepers} B:{composition.batters} AR:{composition.all_rounders} BW:{composition.bowlers}.",
            "All rule constraints satisfied." if validation.valid else f"Validation errors: {len(validation.errors)}.",
        ]

    # 2. Batting Strength & Depth (15)
    batting_units = (
        Decimal(composition.batters)
        + Decimal("0.65") * Decimal(composition.all_rounders)
        + Decimal("0.60") * Decimal(composition.wicketkeepers)
    )
    target_batting_units = Decimal(max(6, round(rules.min_squad_size * 0.42)))
    batting_count_ratio = _clamp_decimal(batting_units / target_batting_units)
    batting_candidates = [
        p for p in players if p.role in ("batter", "all_rounder", "wicket_keeper")
    ]
    bat_stat_scores = [
        _score_batting_quality(stats_by_player[p.player_id])
        for p in batting_candidates
        if p.player_id in stats_by_player and stats_by_player[p.player_id].runs > 0
    ]
    if batting_candidates:
        bat_stat_cov = Decimal(len(bat_stat_scores)) / Decimal(len(batting_candidates))
        avg_verified_bat = (
            sum(bat_stat_scores, Decimal("0")) / Decimal(len(bat_stat_scores))
            if bat_stat_scores
            else _NEUTRAL_STATS_FACTOR
        )
        # Fair confidence-adjusted blend: missing stats hold neutral 0.70 rather than zero.
        bat_quality = avg_verified_bat * bat_stat_cov + _NEUTRAL_STATS_FACTOR * (Decimal("1") - bat_stat_cov)
    else:
        bat_stat_cov = Decimal("0")
        bat_quality = Decimal("0") if total_players == 0 else _NEUTRAL_STATS_FACTOR
    bat_ratio = batting_count_ratio * (Decimal("0.65") + Decimal("0.35") * bat_quality) if total_players > 0 else Decimal("0")
    bat_notes = [
        f"Verified batting pool: {composition.batters} batters, {composition.all_rounders} all-rounders, {composition.wicketkeepers} wicketkeepers.",
        f"Verified batting stats available for {len(bat_stat_scores)}/{len(batting_candidates)} batting-capable players."
        if batting_candidates
        else "No verified batting-role players identified.",
    ]

    # 3. Bowling Strength & Variety (20)
    bowling_units = Decimal(composition.bowlers) + Decimal("0.60") * Decimal(composition.all_rounders)
    target_bowling_units = Decimal(max(6, round(rules.min_squad_size * 0.40)))
    bowling_count_ratio = _clamp_decimal(bowling_units / target_bowling_units)
    bowling_candidates = [p for p in players if p.role in ("bowler", "all_rounder")]
    bowl_stat_scores = [
        _score_bowling_quality(stats_by_player[p.player_id])
        for p in bowling_candidates
        if p.player_id in stats_by_player and stats_by_player[p.player_id].wickets > 0
    ]
    # Check multi-specialist breadth (mix of pure bowlers + bowling all-rounders) without inventing styles
    breadth_factor = Decimal("1.00") if (composition.bowlers >= 4 and composition.all_rounders >= 2) else (
        Decimal("0.88") if (composition.bowlers >= 3 or (composition.bowlers + composition.all_rounders) >= 5) else Decimal("0.68")
    )
    if bowling_candidates:
        bowl_stat_cov = Decimal(len(bowl_stat_scores)) / Decimal(len(bowling_candidates))
        avg_verified_bowl = (
            sum(bowl_stat_scores, Decimal("0")) / Decimal(len(bowl_stat_scores))
            if bowl_stat_scores
            else _NEUTRAL_STATS_FACTOR
        )
        bowl_quality = avg_verified_bowl * bowl_stat_cov + _NEUTRAL_STATS_FACTOR * (Decimal("1") - bowl_stat_cov)
    else:
        bowl_stat_cov = Decimal("0")
        bowl_quality = Decimal("0") if total_players == 0 else _NEUTRAL_STATS_FACTOR
    bowl_ratio = (
        bowling_count_ratio * (Decimal("0.60") + Decimal("0.20") * breadth_factor + Decimal("0.20") * bowl_quality)
        if total_players > 0
        else Decimal("0")
    )
    bowl_notes = [
        f"Verified bowling pool: {composition.bowlers} specialist bowlers and {composition.all_rounders} all-rounders.",
        "Historical bowling style fields are unpopulated in source metadata; scored strictly on verified roles and wicket/economy outputs.",
    ]

    # 4. All-Rounder Balance (10)
    ar_players = [p for p in players if p.role == "all_rounder"]
    ar_count_ratio = _clamp_decimal(Decimal(len(ar_players)) / Decimal("3"))
    ar_with_stats = [p for p in ar_players if p.player_id in stats_by_player]
    ar_cov = Decimal(len(ar_with_stats)) / Decimal(len(ar_players)) if ar_players else Decimal("1" if total_players > 0 else "0")
    ar_notes = [f"Verified all-rounders: {len(ar_players)} (benchmark target >= 3)."]
    if len(ar_players) == 0 and composition.unknown_unclassified > 0:
        ar_count_ratio = Decimal("0.25")
        ar_notes.append("Neutral partial allowance applied because some player roles are unverified.")

    # 5. Wicketkeeper Availability (5)
    wk_count = int(composition.wicketkeepers)
    if wk_count >= 2:
        wk_ratio = Decimal("1.00")
        wk_notes = [f"Strong wicketkeeping coverage ({wk_count} verified wicketkeepers)."]
    elif wk_count == 1:
        wk_ratio = Decimal("0.82")
        wk_notes = ["Primary wicketkeeper secured (1 verified wicketkeeper; no specialist backup)."]
    elif total_players > 0 and composition.unknown_unclassified > 0:
        wk_ratio = Decimal("0.25")
        wk_notes = ["No confirmed wicketkeeper; partial uncertainty allowance due to unverified player roles."]
    else:
        wk_ratio = Decimal("0.00")
        wk_notes = ["No verified wicketkeeper in squad."]

    # 6. Overseas Player Balance (10)
    effective_os = max(int(composition.overseas_count), sum(1 for p in players if p.is_overseas_in_room))
    if total_players == 0:
        os_ratio = Decimal("0")
        os_notes = ["No players acquired to evaluate overseas balance."]
    elif effective_os > rules.max_overseas_players:
        os_ratio = Decimal("0.25")
        os_notes = [f"Exceeds overseas cap ({effective_os}/{rules.max_overseas_players})."]
    else:
        min_dom_needed = max(0, rules.playing_xi_size - rules.max_overseas_in_xi)
        dom_pool = int(composition.domestic_count) + int(composition.unverified_nationality_count)
        xi_feasible = dom_pool >= min_dom_needed if total_players >= rules.playing_xi_size else True
        ideal_os = max(1, min(rules.max_overseas_players, max(4, rules.max_overseas_in_xi + 2)))
        os_util = _clamp_decimal(Decimal(effective_os) / Decimal(ideal_os)) if effective_os > 0 else Decimal("0.55")
        os_ratio = os_util * (Decimal("1.00") if xi_feasible else Decimal("0.65"))
        os_notes = [
            f"Overseas slots used: {effective_os}/{rules.max_overseas_players} (XI cap {rules.max_overseas_in_xi}).",
            f"Verified domestic: {composition.domestic_count}, unverified nationality: {composition.unverified_nationality_count}.",
        ]

    # 7. Squad Depth & Role Coverage (10)
    if total_players == 0:
        depth_ratio = Decimal("0")
        depth_notes = ["Zero players acquired."]
    else:
        xi_fill = _clamp_decimal(Decimal(total_players) / Decimal(rules.playing_xi_size))
        bench_target = max(1, rules.min_squad_size - rules.playing_xi_size)
        bench_fill = _clamp_decimal(
            Decimal(max(0, total_players - rules.playing_xi_size)) / Decimal(bench_target)
        )
        specialist_roles_filled = Decimal(
            sum(1 for cnt in (composition.wicketkeepers, composition.batters, composition.all_rounders, composition.bowlers) if cnt >= 1)
        ) / Decimal("4")
        depth_ratio = xi_fill * Decimal("0.45") + bench_fill * Decimal("0.30") + specialist_roles_filled * Decimal("0.25")
        depth_notes = [
            f"XI readiness {min(total_players, rules.playing_xi_size)}/{rules.playing_xi_size}; "
            f"reserve bench {max(0, total_players - rules.playing_xi_size)} slot(s)."
        ]

    # 8. Purse Utilization & Auction Efficiency (10)
    initial_purse = int(purse_summary.initial_purse_inr)
    remaining_purse = int(purse_summary.remaining_purse_inr)
    total_spent = int(purse_summary.total_spent_inr)
    purse_ratio, purse_notes, initial_purse, remaining_purse, total_spent = _score_purse_utilization(
        purse_summary=purse_summary,
        rules=rules,
        total_players=total_players,
        empty_note="No completed player acquisitions against initial purse.",
    )

    categories = {
        "squad_composition": _build_category_entry(
            "squad_composition",
            ratio=comp_ratio,
            max_weight=weights["squad_composition"],
            coverage_ratio=role_cov,
            notes=comp_notes,
        ),
        "batting_strength": _build_category_entry(
            "batting_strength",
            ratio=bat_ratio,
            max_weight=weights["batting_strength"],
            coverage_ratio=(role_cov * Decimal("0.50") + (bat_stat_cov if batting_candidates else stats_cov) * Decimal("0.50")),
            notes=bat_notes,
        ),
        "bowling_strength": _build_category_entry(
            "bowling_strength",
            ratio=bowl_ratio,
            max_weight=weights["bowling_strength"],
            coverage_ratio=(role_cov * Decimal("0.50") + (bowl_stat_cov if bowling_candidates else stats_cov) * Decimal("0.50")),
            notes=bowl_notes,
        ),
        "all_rounder_balance": _build_category_entry(
            "all_rounder_balance",
            ratio=ar_count_ratio,
            max_weight=weights["all_rounder_balance"],
            coverage_ratio=(role_cov * Decimal("0.60") + ar_cov * Decimal("0.40")),
            notes=ar_notes,
        ),
        "wicketkeeper_coverage": _build_category_entry(
            "wicketkeeper_coverage",
            ratio=wk_ratio,
            max_weight=weights["wicketkeeper_coverage"],
            coverage_ratio=role_cov,
            notes=wk_notes,
        ),
        "overseas_balance": _build_category_entry(
            "overseas_balance",
            ratio=os_ratio,
            max_weight=weights["overseas_balance"],
            coverage_ratio=nat_cov,
            notes=os_notes,
        ),
        "squad_depth": _build_category_entry(
            "squad_depth",
            ratio=depth_ratio,
            max_weight=weights["squad_depth"],
            coverage_ratio=role_cov,
            notes=depth_notes,
        ),
        "purse_utilization": _build_category_entry(
            "purse_utilization",
            ratio=purse_ratio,
            max_weight=weights["purse_utilization"],
            coverage_ratio=Decimal("1.00") if purse_summary.ledger_reconciled else Decimal("0.00"),
            notes=purse_notes,
        ),
    }

    data_coverage = {
        "total_players": total_players,
        "verified_roles_count": verified_roles,
        "verified_nationalities_count": verified_nats,
        "players_with_season_stats_count": stats_players,
        "role_coverage_pct": str(_q2(role_cov * Decimal("100"))),
        "nationality_coverage_pct": str(_q2(nat_cov * Decimal("100"))),
        "stats_coverage_pct": str(_q2(stats_cov * Decimal("100"))),
        "limitations": limitations,
    }
    return _assemble_scored_franchise_result(
        franchise_state=franchise_state,
        rules=rules,
        players=players,
        composition=composition,
        validation=validation,
        categories=categories,
        data_coverage=data_coverage,
        stats_by_player=stats_by_player,
        initial_purse=initial_purse,
        remaining_purse=remaining_purse,
        total_spent=total_spent,
        purse_ledger_reconciled=bool(purse_summary.ledger_reconciled),
        scoring_profile_version=1,
        scoring_profile_name=DEFAULT_SCORING_PROFILE_NAME,
    )


def _score_single_franchise_v2(
    *,
    room: SimulationRoomConfig,
    rules: RuleProfile,
    franchise_state: SimulationFranchiseState,
    players: list[SquadPlayerItem],
    composition: Any,
    validation: Any,
    purse_summary: Any,
    weights: dict[str, int],
    stats_by_player: dict[uuid.UUID, _PlayerStatsAggregate],
) -> dict[str, Any]:
    """Phase 6.8 calibrated V2 evaluator with 0.55 stats prior and bounded 0.30 unknown-role allocation."""
    total_players = len(players)
    unknown_cnt = int(composition.unknown_unclassified)
    verified_roles = total_players - unknown_cnt
    verified_nats = int(composition.domestic_count) + int(composition.overseas_count)
    stats_players = sum(1 for p in players if p.player_id in stats_by_player)

    role_cov, nat_cov, stats_cov, overall_cov_pct, confidence_tier, evidence_sufficient = (
        _compute_evidence_metrics(
            total_players=total_players,
            verified_roles=verified_roles,
            verified_nats=verified_nats,
            stats_players=stats_players,
            min_squad_size=rules.min_squad_size,
        )
    )

    limitations: list[str] = []
    if total_players == 0:
        limitations.append(
            "Franchise acquired 0 players — insufficient auction activity for squad evaluation."
        )
    elif total_players < rules.min_squad_size:
        limitations.append(
            f"Incomplete squad ({total_players}/{rules.min_squad_size} required minimum)."
        )
    if composition.unverified_role_count > 0:
        limitations.append(
            f"Player role unverified for {composition.unverified_role_count} squad member(s); conservative 0.30 pro-rated allocation applied without fabricating roles."
        )
    if composition.unverified_nationality_count > 0:
        limitations.append(
            f"Nationality unverified for {composition.unverified_nationality_count} squad member(s); bounded overseas confidence applied."
        )
    missing_stats = total_players - stats_players
    if missing_stats > 0:
        limitations.append(
            f"Historical season statistics unavailable for {missing_stats}/{total_players} player(s); calibrated 0.55 neutral prior used instead of zero."
        )
    if total_players > 0 and not evidence_sufficient:
        limitations.append(
            f"Overall data evidence is {confidence_tier} ({overall_cov_pct}%); compare rank alongside coverage percentages."
        )

    # 1. Squad Composition & Rule Compliance (20)
    if total_players == 0:
        comp_ratio = Decimal("0")
        comp_notes = ["No players retained or purchased."]
    else:
        size_ratio = _clamp_decimal(Decimal(total_players) / Decimal(max(1, rules.min_squad_size)))
        if total_players > rules.max_squad_size:
            size_ratio = max(Decimal("0.40"), size_ratio - Decimal("0.30"))
        verified_hits = sum(
            [
                1 if composition.wicketkeepers >= 1 else 0,
                1 if composition.batters >= 3 else 0,
                1 if composition.all_rounders >= 2 else 0,
                1 if composition.bowlers >= 4 else 0,
            ]
        )
        missing_buckets = 4 - verified_hits
        unk_buckets = min(missing_buckets, unknown_cnt // 2) if unknown_cnt > 0 else 0
        diversity_ratio = (
            Decimal(verified_hits) + _V2_UNKNOWN_BUCKET_FACTOR * Decimal(unk_buckets)
        ) / Decimal("4")
        compliance_factor = Decimal("1.00") if validation.valid else Decimal("0.72")
        comp_ratio = (
            size_ratio * Decimal("0.45")
            + diversity_ratio * Decimal("0.35")
            + compliance_factor * Decimal("0.20")
        )
        if not purse_summary.ledger_reconciled:
            comp_ratio *= Decimal("0.50")
        comp_notes = [
            f"Squad size {total_players} (target {rules.min_squad_size}-{rules.max_squad_size}); "
            f"verified W:{composition.wicketkeepers} B:{composition.batters} AR:{composition.all_rounders} BW:{composition.bowlers}, unknown:{unknown_cnt}.",
            "All rule constraints satisfied." if validation.valid else f"Validation errors: {len(validation.errors)}.",
        ]

    # 2. Batting Strength & Depth (15)
    batting_units = (
        Decimal(composition.batters)
        + Decimal("0.65") * Decimal(composition.all_rounders)
        + Decimal("0.60") * Decimal(composition.wicketkeepers)
        + _V2_UNKNOWN_BAT_UNIT * Decimal(unknown_cnt)
    )
    target_batting_units = Decimal(max(6, round(rules.min_squad_size * 0.42)))
    batting_count_ratio = _clamp_decimal(batting_units / target_batting_units)
    batting_candidates = [
        p for p in players if p.role in ("batter", "all_rounder", "wicket_keeper")
    ]
    bat_stat_scores = [
        _score_batting_quality(stats_by_player[p.player_id], neutral_factor=_V2_NEUTRAL_STATS_FACTOR)
        for p in batting_candidates
        if p.player_id in stats_by_player and stats_by_player[p.player_id].runs > 0
    ]
    eff_bat_den = Decimal(len(batting_candidates)) + Decimal("0.50") * Decimal(unknown_cnt)
    if total_players > 0 and eff_bat_den > Decimal("0"):
        bat_stat_cov = _clamp_decimal(Decimal(len(bat_stat_scores)) / eff_bat_den)
        avg_verified_bat = (
            sum(bat_stat_scores, Decimal("0")) / Decimal(len(bat_stat_scores))
            if bat_stat_scores
            else _V2_NEUTRAL_STATS_FACTOR
        )
        bat_quality = (
            avg_verified_bat * bat_stat_cov
            + _V2_NEUTRAL_STATS_FACTOR * (Decimal("1") - bat_stat_cov)
        )
    else:
        bat_stat_cov = Decimal("0")
        bat_quality = Decimal("0") if total_players == 0 else _V2_NEUTRAL_STATS_FACTOR
    bat_ratio = (
        batting_count_ratio * (Decimal("0.65") + Decimal("0.35") * bat_quality)
        if total_players > 0
        else Decimal("0")
    )
    bat_notes = [
        f"Verified batting pool: {composition.batters} batters, {composition.all_rounders} all-rounders, {composition.wicketkeepers} wicketkeepers"
        + (f" (+{unknown_cnt} unverified role(s) at 0.30 conservative weight)." if unknown_cnt > 0 else "."),
        f"Verified batting stats available for {len(bat_stat_scores)}/{len(batting_candidates)} verified batting-role players (0.55 prior for missing stats)."
        if total_players > 0
        else "No players acquired.",
    ]

    # 3. Bowling Strength & Variety (20)
    bowling_units = (
        Decimal(composition.bowlers)
        + Decimal("0.60") * Decimal(composition.all_rounders)
        + _V2_UNKNOWN_BOWL_UNIT * Decimal(unknown_cnt)
    )
    target_bowling_units = Decimal(max(6, round(rules.min_squad_size * 0.40)))
    bowling_count_ratio = _clamp_decimal(bowling_units / target_bowling_units)
    bowling_candidates = [p for p in players if p.role in ("bowler", "all_rounder")]
    bowl_stat_scores = [
        _score_bowling_quality(stats_by_player[p.player_id], neutral_factor=_V2_NEUTRAL_STATS_FACTOR)
        for p in bowling_candidates
        if p.player_id in stats_by_player and stats_by_player[p.player_id].wickets > 0
    ]
    if composition.bowlers >= 4 and composition.all_rounders >= 2:
        breadth_factor = Decimal("1.00")
    elif composition.bowlers >= 3 or (composition.bowlers + composition.all_rounders) >= 5:
        breadth_factor = Decimal("0.88")
    elif unknown_cnt >= 2 and (composition.bowlers + composition.all_rounders + unknown_cnt) >= 5:
        breadth_factor = Decimal("0.78")
    else:
        breadth_factor = Decimal("0.68")

    eff_bowl_den = Decimal(len(bowling_candidates)) + Decimal("0.50") * Decimal(unknown_cnt)
    if total_players > 0 and eff_bowl_den > Decimal("0"):
        bowl_stat_cov = _clamp_decimal(Decimal(len(bowl_stat_scores)) / eff_bowl_den)
        avg_verified_bowl = (
            sum(bowl_stat_scores, Decimal("0")) / Decimal(len(bowl_stat_scores))
            if bowl_stat_scores
            else _V2_NEUTRAL_STATS_FACTOR
        )
        bowl_quality = (
            avg_verified_bowl * bowl_stat_cov
            + _V2_NEUTRAL_STATS_FACTOR * (Decimal("1") - bowl_stat_cov)
        )
    else:
        bowl_stat_cov = Decimal("0")
        bowl_quality = Decimal("0") if total_players == 0 else _V2_NEUTRAL_STATS_FACTOR
    bowl_ratio = (
        bowling_count_ratio
        * (Decimal("0.60") + Decimal("0.20") * breadth_factor + Decimal("0.20") * bowl_quality)
        if total_players > 0
        else Decimal("0")
    )
    bowl_notes = [
        f"Verified bowling pool: {composition.bowlers} specialist bowlers, {composition.all_rounders} all-rounders"
        + (f" (+{unknown_cnt} unverified role(s) at 0.30 conservative weight)." if unknown_cnt > 0 else "."),
        f"Verified bowling stats for {len(bowl_stat_scores)}/{len(bowling_candidates)} verified bowling-role players (0.55 prior for missing stats)."
        if total_players > 0
        else "No players acquired.",
    ]

    # 4. All-Rounder Balance (10)
    ar_players = [p for p in players if p.role == "all_rounder"]
    ar_with_stats = [p for p in ar_players if p.player_id in stats_by_player]
    ar_cov = (
        Decimal(len(ar_with_stats)) / Decimal(len(ar_players))
        if ar_players
        else Decimal("1" if (total_players > 0 and unknown_cnt == 0) else "0")
    )
    if total_players == 0:
        ar_count_ratio = Decimal("0")
        ar_notes = ["No players acquired to evaluate all-rounder balance."]
    else:
        unk_ar = min(_V2_UNKNOWN_AR_CAP, _V2_UNKNOWN_AR_UNIT * Decimal(unknown_cnt))
        max_capped_eff = Decimal("3.00") if composition.all_rounders >= 3 else Decimal("2.50")
        ar_eff = min(max_capped_eff, Decimal(composition.all_rounders) + unk_ar)
        ar_count_ratio = _clamp_decimal(ar_eff / Decimal("3"))
        ar_notes = [f"Verified all-rounders: {len(ar_players)} (benchmark target >= 3)."]
        if unknown_cnt > 0:
            ar_notes.append(
                f"Capped conservative AR allowance (+{unk_ar}) applied for {unknown_cnt} unverified-role player(s)."
            )

    # 5. Wicketkeeper Availability (5)
    wk_count = int(composition.wicketkeepers)
    if total_players == 0:
        wk_ratio = Decimal("0")
        wk_notes = ["No players acquired to evaluate wicketkeeping coverage."]
    elif wk_count >= 2:
        wk_ratio = Decimal("1.00")
        wk_notes = [f"Strong wicketkeeping coverage ({wk_count} verified wicketkeepers)."]
    elif wk_count == 1:
        wk_ratio = Decimal("0.85")
        wk_notes = ["Primary wicketkeeper secured (1 verified wicketkeeper)."]
    elif unknown_cnt > 0:
        wk_ratio = min(Decimal("0.45"), Decimal("0.25") + Decimal("0.05") * Decimal(unknown_cnt))
        wk_notes = [
            f"No verified wicketkeeper; capped uncertainty allowance ({wk_ratio}) across {unknown_cnt} unverified-role player(s)."
        ]
    else:
        wk_ratio = Decimal("0.00")
        wk_notes = ["No verified wicketkeeper in squad."]

    # 6. Overseas Player Balance (10)
    effective_os = max(int(composition.overseas_count), sum(1 for p in players if p.is_overseas_in_room))
    if total_players == 0:
        os_ratio = Decimal("0")
        os_notes = ["No players acquired to evaluate overseas balance."]
    elif effective_os > rules.max_overseas_players:
        os_ratio = Decimal("0.25")
        os_notes = [f"Exceeds overseas cap ({effective_os}/{rules.max_overseas_players})."]
    else:
        min_dom_needed = max(0, rules.playing_xi_size - rules.max_overseas_in_xi)
        dom_pool = int(composition.domestic_count) + int(composition.unverified_nationality_count)
        xi_feasible = dom_pool >= min_dom_needed if total_players >= rules.playing_xi_size else True
        ideal_os = max(1, min(rules.max_overseas_players, max(4, rules.max_overseas_in_xi + 2)))
        os_util = _clamp_decimal(Decimal(effective_os) / Decimal(ideal_os)) if effective_os > 0 else Decimal("0.55")
        nat_uncertainty = Decimal("0.80") + Decimal("0.20") * nat_cov
        os_ratio = os_util * (Decimal("1.00") if xi_feasible else Decimal("0.65")) * nat_uncertainty
        os_notes = [
            f"Overseas slots used: {effective_os}/{rules.max_overseas_players} (XI cap {rules.max_overseas_in_xi}).",
            f"Verified domestic: {composition.domestic_count}, unverified nationality: {composition.unverified_nationality_count}.",
        ]

    # 7. Squad Depth & Role Coverage (10)
    if total_players == 0:
        depth_ratio = Decimal("0")
        depth_notes = ["Zero players acquired."]
    else:
        xi_fill = _clamp_decimal(Decimal(total_players) / Decimal(rules.playing_xi_size))
        bench_target = max(1, rules.min_squad_size - rules.playing_xi_size)
        bench_fill = _clamp_decimal(
            Decimal(max(0, total_players - rules.playing_xi_size)) / Decimal(bench_target)
        )
        verified_cats = sum(
            1
            for cnt in (
                composition.wicketkeepers,
                composition.batters,
                composition.all_rounders,
                composition.bowlers,
            )
            if cnt >= 1
        )
        unk_cats = min(4 - verified_cats, unknown_cnt // 2) if unknown_cnt > 0 else 0
        specialist_roles_filled = (
            Decimal(verified_cats) + _V2_UNKNOWN_BUCKET_FACTOR * Decimal(unk_cats)
        ) / Decimal("4")
        depth_ratio = (
            xi_fill * Decimal("0.45")
            + bench_fill * Decimal("0.30")
            + specialist_roles_filled * Decimal("0.25")
        )
        depth_notes = [
            f"XI readiness {min(total_players, rules.playing_xi_size)}/{rules.playing_xi_size}; "
            f"reserve bench {max(0, total_players - rules.playing_xi_size)} slot(s)."
        ]

    # 8. Purse Utilization & Auction Efficiency (10)
    purse_ratio, purse_notes, initial_purse, remaining_purse, total_spent = _score_purse_utilization(
        purse_summary=purse_summary,
        rules=rules,
        total_players=total_players,
        empty_note="Franchise acquired 0 players; full purse retained without roster deployment.",
    )

    categories = {
        "squad_composition": _build_category_entry(
            "squad_composition",
            ratio=comp_ratio,
            max_weight=weights["squad_composition"],
            coverage_ratio=role_cov,
            notes=comp_notes,
        ),
        "batting_strength": _build_category_entry(
            "batting_strength",
            ratio=bat_ratio,
            max_weight=weights["batting_strength"],
            coverage_ratio=(role_cov * Decimal("0.50") + (bat_stat_cov if total_players > 0 else Decimal("0")) * Decimal("0.50")),
            notes=bat_notes,
        ),
        "bowling_strength": _build_category_entry(
            "bowling_strength",
            ratio=bowl_ratio,
            max_weight=weights["bowling_strength"],
            coverage_ratio=(role_cov * Decimal("0.50") + (bowl_stat_cov if total_players > 0 else Decimal("0")) * Decimal("0.50")),
            notes=bowl_notes,
        ),
        "all_rounder_balance": _build_category_entry(
            "all_rounder_balance",
            ratio=ar_count_ratio,
            max_weight=weights["all_rounder_balance"],
            coverage_ratio=(role_cov * Decimal("0.60") + ar_cov * Decimal("0.40")),
            notes=ar_notes,
        ),
        "wicketkeeper_coverage": _build_category_entry(
            "wicketkeeper_coverage",
            ratio=wk_ratio,
            max_weight=weights["wicketkeeper_coverage"],
            coverage_ratio=role_cov,
            notes=wk_notes,
        ),
        "overseas_balance": _build_category_entry(
            "overseas_balance",
            ratio=os_ratio,
            max_weight=weights["overseas_balance"],
            coverage_ratio=nat_cov,
            notes=os_notes,
        ),
        "squad_depth": _build_category_entry(
            "squad_depth",
            ratio=depth_ratio,
            max_weight=weights["squad_depth"],
            coverage_ratio=role_cov,
            notes=depth_notes,
        ),
        "purse_utilization": _build_category_entry(
            "purse_utilization",
            ratio=purse_ratio,
            max_weight=weights["purse_utilization"],
            coverage_ratio=Decimal("1.00") if purse_summary.ledger_reconciled else Decimal("0.00"),
            notes=purse_notes,
        ),
    }

    data_coverage = {
        "total_players": total_players,
        "verified_roles_count": verified_roles,
        "verified_nationalities_count": verified_nats,
        "players_with_season_stats_count": stats_players,
        "role_coverage_pct": str(_q2(role_cov * Decimal("100"))),
        "nationality_coverage_pct": str(_q2(nat_cov * Decimal("100"))),
        "stats_coverage_pct": str(_q2(stats_cov * Decimal("100"))),
        "overall_coverage_pct": str(overall_cov_pct),
        "confidence_tier": confidence_tier,
        "evidence_sufficient": bool(evidence_sufficient),
        "limitations": limitations,
    }
    return _assemble_scored_franchise_result(
        franchise_state=franchise_state,
        rules=rules,
        players=players,
        composition=composition,
        validation=validation,
        categories=categories,
        data_coverage=data_coverage,
        stats_by_player=stats_by_player,
        initial_purse=initial_purse,
        remaining_purse=remaining_purse,
        total_spent=total_spent,
        purse_ledger_reconciled=bool(purse_summary.ledger_reconciled),
        scoring_profile_version=2,
        scoring_profile_name=DEFAULT_SCORING_PROFILE_V2_NAME,
    )


def _score_single_franchise(
    *,
    room: SimulationRoomConfig,
    rules: RuleProfile,
    franchise_state: SimulationFranchiseState,
    players: list[SquadPlayerItem],
    composition: Any,
    validation: Any,
    purse_summary: Any,
    weights: dict[str, int],
    stats_by_player: dict[uuid.UUID, _PlayerStatsAggregate],
    profile_name: str = DEFAULT_SCORING_PROFILE_NAME,
    profile_version: int = 1,
) -> dict[str, Any]:
    """Dispatch deterministic franchise scoring cleanly by scoring profile version."""
    kwargs = dict(
        room=room,
        rules=rules,
        franchise_state=franchise_state,
        players=players,
        composition=composition,
        validation=validation,
        purse_summary=purse_summary,
        weights=weights,
        stats_by_player=stats_by_player,
    )
    if is_v2_scoring_profile(profile_name=profile_name, profile_version=profile_version):
        return _score_single_franchise_v2(**kwargs)
    return _score_single_franchise_v1(**kwargs)


def _assign_deterministic_ranks(scored_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort by authoritative score & deterministic tie-breakers, sharing rank on true ties."""
    ordered = sorted(
        scored_rows,
        key=lambda r: (
            -r["deterministic_score"],
            -int(r["rule_compliant"]),
            -r["core_balance"],
            -int(r["remaining_purse_inr"]),
            r["franchise_code"],
        ),
    )

    tuple_counts: dict[tuple[str, int, str, int], int] = {}
    for r in ordered:
        key = (
            str(r["deterministic_score"]),
            int(r["rule_compliant"]),
            str(r["core_balance"]),
            int(r["remaining_purse_inr"]),
        )
        tuple_counts[key] = tuple_counts.get(key, 0) + 1

    prev_key: tuple[str, int, str, int] | None = None
    current_rank = 0
    for idx, r in enumerate(ordered, start=1):
        key = (
            str(r["deterministic_score"]),
            int(r["rule_compliant"]),
            str(r["core_balance"]),
            int(r["remaining_purse_inr"]),
        )
        if key != prev_key:
            current_rank = idx
            prev_key = key
        r["final_rank"] = current_rank
        r["is_tied"] = tuple_counts[key] > 1
        r["tie_breaker_tuple"] = [
            str(r["deterministic_score"]),
            int(r["rule_compliant"]),
            str(r["core_balance"]),
            int(r["remaining_purse_inr"]),
        ]
    return ordered


def _build_empty_squad_deterministic_ai_payload(
    *,
    franchise_code: str,
    franchise_name: str,
    final_rank: int,
    is_tied: bool,
    remaining_purse_inr: int,
) -> GeminiFranchiseAnalysisOutput:
    """Synthesize a transparent deterministic dossier for 0-player squads without external AI quota."""
    rank_label = f"#{final_rank} (Tied)" if is_tied else f"#{final_rank}"
    return GeminiFranchiseAnalysisOutput(
        overall_assessment=(
            f"{franchise_name} ({franchise_code}) finished the auction with 0 acquired players, "
            f"resulting in a deterministic 0.00 / 100 evaluation and rank {rank_label}."
        ),
        key_strengths=[
            f"Full initial purse preserved ({remaining_purse_inr:,} INR remaining cleanly reconciled)."
        ],
        key_weaknesses=[
            "No players retained or purchased in the completed auction room.",
            "Fails minimum squad size and specialist role requirements due to zero acquisitions.",
        ],
        batting_assessment="Insufficient data: 0 batters, all-rounders, or wicketkeepers acquired.",
        bowling_assessment="Insufficient data: 0 bowlers or all-rounders acquired.",
        squad_balance_assessment="Empty roster cannot satisfy legal XI or reserve balance constraints.",
        auction_strategy_assessment=(
            "Inactive or abbreviated participation left all bidding slots unfilled before room completion."
        ),
        purse_utilization_assessment=(
            f"Zero capital deployed ({remaining_purse_inr:,} INR remaining unused across the cap)."
        ),
        improvement_recommendations=[
            "Retain core specialists or secure primary bidding targets early to avoid an empty squad.",
        ],
        ranking_explanation=(
            f"Placed at rank {rank_label} with 0.00 / 100 strictly by deterministic competition rules for zero-player rosters."
        ),
    )


def execute_analysis_run(
    db: Session,
    run_id: uuid.UUID,
    *,
    settings: Settings | None = None,
    generator_fn: Callable[..., str] | None = None,
    session_factory: Callable[[], Session] | None = None,
) -> AuctionAnalysisRun:
    """Execute deterministic scoring (Stage 1) and Gemini AI enrichment (Stage 2) idempotently."""
    cfg = settings or get_settings()
    run = db.scalar(
        select(AuctionAnalysisRun)
        .where(AuctionAnalysisRun.id == run_id)
        .with_for_update()
    )
    if run is None:
        raise RuleNotFoundError("Analysis run not found.")

    room = run.room_config
    if room.status != "COMPLETED":
        run.status = "FAILED"
        run.failure_reason = f"Refusing analysis for non-COMPLETED room state '{room.status}'."
        db.commit()
        return run

    room_config_id_val = room.id
    mode_code = room.mode.code
    mode_display_name = room.mode.display_name
    scoring_profile_name = run.scoring_profile.profile_name
    scoring_profile_version = int(run.scoring_profile_version)
    is_v2_run = is_v2_scoring_profile(
        profile_name=scoring_profile_name,
        profile_version=scoring_profile_version,
    )
    rule_summary = {
        "min_squad_size": room.rule_profile.min_squad_size,
        "max_squad_size": room.rule_profile.max_squad_size,
        "max_overseas_players": room.rule_profile.max_overseas_players,
        "max_overseas_in_xi": room.rule_profile.max_overseas_in_xi,
        "purse_cap_inr": room.rule_profile.purse_cap_inr,
    }

    if run.status == "PENDING":
        run.status = "PROCESSING"
        run.started_at = run.started_at or datetime.now(timezone.utc)
        db.flush()

    # Stage 1: Durable deterministic scoring & ranking (never skipped even if AI fails)
    try:
        existing_rows = (
            db.scalars(
                select(AuctionFranchiseAnalysis)
                .options(joinedload(AuctionFranchiseAnalysis.franchise))
                .where(AuctionFranchiseAnalysis.analysis_run_id == run_id)
            )
            .unique()
            .all()
        )
        if not existing_rows:
            weights = validate_scoring_weights(run.scoring_profile.scoring_weights)
            f_states = (
                db.scalars(
                    select(SimulationFranchiseState)
                    .options(joinedload(SimulationFranchiseState.franchise))
                    .where(SimulationFranchiseState.room_config_id == room.id)
                )
                .unique()
                .all()
            )
            assembled_by_state: list[tuple[SimulationFranchiseState, list[SquadPlayerItem], Any, Any, Any]] = []
            all_player_ids: set[uuid.UUID] = set()
            for fs in f_states:
                players, comp, val, purse_sum = _assemble_franchise_squad_data(
                    db,
                    room=room,
                    franchise=fs.franchise,
                    f_state=fs,
                )
                assembled_by_state.append((fs, players, comp, val, purse_sum))
                all_player_ids.update(p.player_id for p in players)

            stats_by_player = _load_player_stats_aggregates(
                db,
                player_ids=list(all_player_ids),
                start_year=room.mode.pool_start_year,
                end_year=room.mode.pool_end_year,
            )

            scored_rows = [
                _score_single_franchise(
                    room=room,
                    rules=room.rule_profile,
                    franchise_state=fs,
                    players=players,
                    composition=comp,
                    validation=val,
                    purse_summary=purse_sum,
                    weights=weights,
                    stats_by_player=stats_by_player,
                    profile_name=scoring_profile_name,
                    profile_version=scoring_profile_version,
                )
                for fs, players, comp, val, purse_sum in assembled_by_state
            ]
            ranked_rows = _assign_deterministic_ranks(scored_rows)

            for r in ranked_rows:
                fs = r["franchise_state"]
                db.add(
                    AuctionFranchiseAnalysis(
                        analysis_run_id=run_id,
                        room_config_id=room.id,
                        franchise_state_id=fs.id,
                        franchise_id=fs.franchise_id,
                        deterministic_score=r["deterministic_score"],
                        final_rank=r["final_rank"],
                        is_tied=r["is_tied"],
                        tie_breaker_tuple=r["tie_breaker_tuple"],
                        category_scores=r["category_scores"],
                        data_coverage=r["data_coverage"],
                        scoring_inputs_snapshot=r["scoring_inputs_snapshot"],
                        ai_status="PENDING",
                    )
                )
            db.commit()
    except Exception as exc:
        db.rollback()
        logger.exception("Deterministic scoring failed for analysis run %s", run_id)
        failed_run = db.scalar(select(AuctionAnalysisRun).where(AuctionAnalysisRun.id == run_id))
        if failed_run is not None:
            failed_run.status = "FAILED"
            failed_run.failure_reason = f"Deterministic scoring failed: {type(exc).__name__}"
            failed_ev = append_room_event(
                db,
                room_id=failed_run.room_config_id,
                event_type="AUCTION_ANALYSIS_FAILED",
                from_state="COMPLETED",
                to_state="COMPLETED",
                actor_id="system",
                actor_role="system",
                reason="Auction performance scoring failed unexpectedly.",
                metadata_json={"analysis_run_id": str(failed_run.id)},
            )
            db.commit()
            publish_committed_room_events([failed_ev])
        raise

    # Stage 2: Extract immutable prompts in memory, then release DB connections during Gemini HTTP calls.
    franchise_rows = (
        db.scalars(
            select(AuctionFranchiseAnalysis)
            .options(joinedload(AuctionFranchiseAnalysis.franchise))
            .where(AuctionFranchiseAnalysis.analysis_run_id == run_id)
            .order_by(AuctionFranchiseAnalysis.final_rank.asc(), AuctionFranchiseAnalysis.deterministic_score.desc())
        )
        .unique()
        .all()
    )

    peer_standings = [
        {
            "rank": row.final_rank,
            "is_tied": row.is_tied,
            "franchise_code": row.franchise.code,
            "score": str(row.deterministic_score),
            "squad_size": row.scoring_inputs_snapshot.get("squad_size", 0),
        }
        for row in franchise_rows
    ]

    pending_ai_items: list[tuple[uuid.UUID, dict[str, Any]]] = []
    for row in franchise_rows:
        if row.ai_status == "COMPLETED" and row.ai_analysis_json is not None:
            continue
        snap = row.scoring_inputs_snapshot
        if is_v2_run and int(snap.get("squad_size", 0)) == 0:
            empty_ai = _build_empty_squad_deterministic_ai_payload(
                franchise_code=row.franchise.code,
                franchise_name=row.franchise.name,
                final_rank=row.final_rank,
                is_tied=row.is_tied,
                remaining_purse_inr=int(snap.get("remaining_purse_inr", 0)),
            )
            row.ai_status = "COMPLETED"
            row.ai_model = "deterministic-empty-squad-v2"
            row.ai_error = None
            row.ai_analysis_json = empty_ai.model_dump()
            continue
        prompt_payload = build_sanitized_gemini_prompt_payload(
            mode_code=mode_code,
            mode_display_name=mode_display_name,
            season_year=None,
            rule_summary=rule_summary,
            franchise_code=row.franchise.code,
            franchise_name=row.franchise.name,
            final_rank=row.final_rank,
            is_tied=row.is_tied,
            deterministic_score=str(row.deterministic_score),
            rule_compliant=bool(snap.get("rule_compliant", False)),
            purse_summary={
                "initial_purse_inr": int(snap.get("initial_purse_inr", 0)),
                "total_spent_inr": int(snap.get("total_spent_inr", 0)),
                "remaining_purse_inr": int(snap.get("remaining_purse_inr", 0)),
            },
            category_scores=row.category_scores,
            data_coverage=row.data_coverage,
            roster_summary=list(snap.get("roster") or []),
            peer_leaderboard=peer_standings,
            scoring_context={
                "scoring_profile_name": scoring_profile_name,
                "scoring_profile_version": scoring_profile_version,
            }
            if is_v2_run
            else None,
        )
        pending_ai_items.append((row.id, prompt_payload))

    # Release connection to pool BEFORE making any external Gemini network requests.
    db.commit()
    db.close()

    def _with_short_session(fn: Callable[[Session], Any]) -> Any:
        if session_factory is not None:
            with session_factory() as short_db:
                return fn(short_db)
        try:
            return fn(db)
        finally:
            db.close()

    for analysis_row_id, prompt_payload in pending_ai_items:
        ai_res = generate_franchise_gemini_analysis(
            prompt_payload,
            settings=cfg,
            generator_fn=generator_fn,
        )

        def _persist_row_ai(wdb: Session) -> None:
            target = wdb.scalar(
                select(AuctionFranchiseAnalysis).where(
                    AuctionFranchiseAnalysis.id == analysis_row_id
                )
            )
            if target is None:
                return
            target.ai_status = ai_res.status
            target.ai_model = ai_res.model
            target.ai_error = ai_res.error
            target.ai_analysis_json = (
                ai_res.payload.model_dump() if ai_res.payload is not None else None
            )
            wdb.commit()

        _with_short_session(_persist_row_ai)

    def _finalize_run(wdb: Session) -> tuple[AuctionAnalysisRun, SimulationRoomEvent]:
        statuses = set(
            wdb.scalars(
                select(AuctionFranchiseAnalysis.ai_status).where(
                    AuctionFranchiseAnalysis.analysis_run_id == run_id
                )
            ).all()
        )
        if statuses == {"COMPLETED"}:
            ai_overall = "COMPLETED"
        elif "COMPLETED" in statuses:
            ai_overall = "PARTIAL"
        elif statuses == {"UNAVAILABLE"}:
            ai_overall = "UNAVAILABLE"
        else:
            ai_overall = "FAILED"

        run_final = wdb.scalar(
            select(AuctionAnalysisRun).where(AuctionAnalysisRun.id == run_id)
        )
        assert run_final is not None
        run_final.status = "COMPLETED"
        run_final.ai_overall_status = ai_overall
        run_final.completed_at = datetime.now(timezone.utc)
        completed_ev = append_room_event(
            wdb,
            room_id=room_config_id_val,
            event_type="AUCTION_ANALYSIS_COMPLETED",
            from_state="COMPLETED",
            to_state="COMPLETED",
            actor_id="system",
            actor_role="system",
            reason=f"Completed auction analysis v{run_final.analysis_version} (AI status: {ai_overall}).",
            metadata_json={
                "analysis_run_id": str(run_final.id),
                "analysis_version": run_final.analysis_version,
                "ai_overall_status": ai_overall,
            },
        )
        wdb.commit()
        wdb.expunge(completed_ev)
        wdb.expunge(run_final)
        return run_final, completed_ev

    run_final, completed_ev = _with_short_session(_finalize_run)
    publish_committed_room_events([completed_ev])
    return run_final


def process_pending_analysis_runs(
    db: Session,
    *,
    settings: Settings | None = None,
    generator_fn: Callable[..., str] | None = None,
    stale_processing_seconds: int = 180,
    session_factory: Callable[[], Session] | None = None,
) -> list[uuid.UUID]:
    """Claim pending analysis runs via FOR UPDATE SKIP LOCKED and execute them safely."""
    now = datetime.now(timezone.utc)
    stale_cutoff = now - timedelta(seconds=stale_processing_seconds)
    stale_runs = db.scalars(
        select(AuctionAnalysisRun).where(
            AuctionAnalysisRun.status == "PROCESSING",
            AuctionAnalysisRun.started_at < stale_cutoff,
        )
    ).all()
    for sr in stale_runs:
        sr.status = "PENDING"
    if stale_runs:
        db.commit()

    processed_ids: list[uuid.UUID] = []
    while True:
        next_run = db.scalar(
            select(AuctionAnalysisRun)
            .where(AuctionAnalysisRun.status == "PENDING")
            .order_by(AuctionAnalysisRun.triggered_at.asc())
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if next_run is None:
            db.rollback()
            db.close()
            break
        run_id = next_run.id
        next_run.status = "PROCESSING"
        next_run.started_at = next_run.started_at or now
        db.commit()
        db.close()

        execute_analysis_run(
            db,
            run_id,
            settings=settings,
            generator_fn=generator_fn,
            session_factory=session_factory,
        )
        processed_ids.append(run_id)
    return processed_ids


def _serialize_run(
    run: AuctionAnalysisRun,
    *,
    room: SimulationRoomConfig,
    profile: AuctionScoringProfile,
) -> AuctionAnalysisRunRead:
    return AuctionAnalysisRunRead(
        id=run.id,
        room_id=room.id,
        room_code=room.room_code,
        room_status=room.status,
        scoring_profile_version=run.scoring_profile_version,
        scoring_profile_name=profile.profile_name,
        scoring_weights={k: int(v) for k, v in profile.scoring_weights.items()},
        analysis_version=run.analysis_version,
        status=run.status,
        ai_overall_status=run.ai_overall_status,
        tie_breaker_policy=run.tie_breaker_policy,
        triggered_at=run.triggered_at,
        started_at=run.started_at,
        completed_at=run.completed_at,
        failure_reason=run.failure_reason,
    )


def _serialize_franchise_entry(row: AuctionFranchiseAnalysis) -> AnalysisLeaderboardEntryRead:
    snap = row.scoring_inputs_snapshot
    categories: dict[str, CategoryScoreBreakdownRead] = {}
    for key, raw in row.category_scores.items():
        categories[key] = CategoryScoreBreakdownRead(
            key=raw.get("key", key),
            label=raw.get("label", CATEGORY_LABELS.get(key, key)),
            score=Decimal(str(raw.get("score_decimal", raw.get("score", "0.00")))),
            max_weight=int(raw.get("max_weight", DEFAULT_SCORING_WEIGHTS.get(key, 0))),
            coverage_ratio=Decimal(str(raw.get("coverage_ratio", "0"))),
            confidence=str(raw.get("confidence", "LIMITED")),
            notes=list(raw.get("notes") or []),
        )
    cov_raw = row.data_coverage
    total_p = int(cov_raw.get("total_players", 0))
    v_roles = int(cov_raw.get("verified_roles_count", 0))
    v_nats = int(cov_raw.get("verified_nationalities_count", 0))
    s_players = int(cov_raw.get("players_with_season_stats_count", 0))
    if "overall_coverage_pct" in cov_raw and "confidence_tier" in cov_raw and "evidence_sufficient" in cov_raw:
        overall_pct = Decimal(str(cov_raw["overall_coverage_pct"]))
        conf_tier = str(cov_raw["confidence_tier"])
        ev_sufficient = bool(cov_raw["evidence_sufficient"])
    else:
        _, _, _, overall_pct, conf_tier, ev_sufficient = _compute_evidence_metrics(
            total_players=total_p,
            verified_roles=v_roles,
            verified_nats=v_nats,
            stats_players=s_players,
            min_squad_size=18,
        )
    coverage = DataCoverageSummaryRead(
        total_players=total_p,
        verified_roles_count=v_roles,
        verified_nationalities_count=v_nats,
        players_with_season_stats_count=s_players,
        role_coverage_pct=Decimal(str(cov_raw.get("role_coverage_pct", "0.00"))),
        nationality_coverage_pct=Decimal(str(cov_raw.get("nationality_coverage_pct", "0.00"))),
        stats_coverage_pct=Decimal(str(cov_raw.get("stats_coverage_pct", "0.00"))),
        overall_coverage_pct=overall_pct,
        confidence_tier=conf_tier,
        evidence_sufficient=ev_sufficient,
        limitations=list(cov_raw.get("limitations") or []),
    )
    ai_payload = (
        GeminiFranchiseAnalysisOutput.model_validate(row.ai_analysis_json)
        if row.ai_analysis_json is not None
        else None
    )
    return AnalysisLeaderboardEntryRead(
        final_rank=row.final_rank,
        is_tied=row.is_tied,
        franchise=FranchiseSummary.model_validate(row.franchise),
        deterministic_score=Decimal(str(row.deterministic_score)),
        rule_compliant=bool(snap.get("rule_compliant", False)),
        squad_size=int(snap.get("squad_size", 0)),
        overseas_count=int(snap.get("overseas_count", 0)),
        retained_count=int(snap.get("retained_count", 0)),
        auction_purchased_count=int(snap.get("auction_purchased_count", 0)),
        rtm_purchased_count=int(snap.get("rtm_purchased_count", 0)),
        remaining_purse_inr=int(snap.get("remaining_purse_inr", 0)),
        total_spent_inr=int(snap.get("total_spent_inr", 0)),
        category_scores=categories,
        data_coverage=coverage,
        ai_status=row.ai_status,
        ai_model=row.ai_model,
        ai_error=row.ai_error,
        ai_analysis=ai_payload,
    )


def _get_latest_room_analysis_run(
    db: Session,
    *,
    room_id: uuid.UUID,
) -> AuctionAnalysisRun | None:
    completed = db.scalar(
        select(AuctionAnalysisRun)
        .options(
            joinedload(AuctionAnalysisRun.scoring_profile),
            joinedload(AuctionAnalysisRun.franchise_analyses).joinedload(
                AuctionFranchiseAnalysis.franchise
            ),
        )
        .where(
            AuctionAnalysisRun.room_config_id == room_id,
            AuctionAnalysisRun.status == "COMPLETED",
        )
        .order_by(AuctionAnalysisRun.analysis_version.desc())
    )
    if completed is not None:
        return completed
    return db.scalar(
        select(AuctionAnalysisRun)
        .options(
            joinedload(AuctionAnalysisRun.scoring_profile),
            joinedload(AuctionAnalysisRun.franchise_analyses).joinedload(
                AuctionFranchiseAnalysis.franchise
            ),
        )
        .where(AuctionAnalysisRun.room_config_id == room_id)
        .order_by(AuctionAnalysisRun.analysis_version.desc())
    )


def get_auction_analysis_leaderboard(
    db: Session,
    *,
    room_id: uuid.UUID,
    current_user: AuthenticatedUser | None,
) -> AuctionAnalysisLeaderboardResponse:
    room = authorize_room_member_read(db, room_id=room_id, current_user=current_user)
    if room.status != "COMPLETED":
        return AuctionAnalysisLeaderboardResponse(
            analysis_available=False,
            run=None,
            leaderboard=[],
            notice=f"Auction analysis begins automatically once the room completes (current state: {room.status}).",
        )

    run = _get_latest_room_analysis_run(db, room_id=room.id)
    if run is None:
        return AuctionAnalysisLeaderboardResponse(
            analysis_available=False,
            run=None,
            leaderboard=[],
            notice="Post-auction analysis job is being queued.",
        )

    entries = [
        _serialize_franchise_entry(row)
        for row in sorted(
            run.franchise_analyses,
            key=lambda r: (r.final_rank, r.franchise.code),
        )
    ]
    return AuctionAnalysisLeaderboardResponse(
        analysis_available=len(entries) > 0,
        run=_serialize_run(run, room=room, profile=run.scoring_profile),
        leaderboard=entries,
        notice=(
            None
            if run.status == "COMPLETED"
            else "Deterministic scoring and AI evaluation are currently running."
        ),
    )


def get_complete_auction_analysis(
    db: Session,
    *,
    room_id: uuid.UUID,
    current_user: AuthenticatedUser | None,
) -> AuctionCompleteAnalysisResponse:
    room = authorize_room_member_read(db, room_id=room_id, current_user=current_user)
    lb = get_auction_analysis_leaderboard(db, room_id=room.id, current_user=current_user)
    return AuctionCompleteAnalysisResponse(
        analysis_available=lb.analysis_available,
        mode_code=room.mode.code,
        mode_display_name=room.mode.display_name,
        rule_profile_name=room.rule_profile.name,
        rule_profile_version=room.rule_profile.version,
        run=lb.run,
        leaderboard=lb.leaderboard,
        analyses=lb.leaderboard,
        notice=lb.notice,
    )


def get_franchise_analysis_detail(
    db: Session,
    *,
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser | None,
) -> FranchiseAnalysisDetailResponse:
    room, franchise, _ = authorize_franchise_access(
        db,
        room_id=room_id,
        franchise_code=franchise_code,
        current_user=current_user,
    )
    if room.status != "COMPLETED":
        raise RuleConflictError(
            f"Franchise analysis is only available once the auction completes (current state: {room.status})."
        )

    run = _get_latest_room_analysis_run(db, room_id=room.id)
    if run is None or not run.franchise_analyses:
        raise RuleNotFoundError("Auction analysis results are not available yet for this room.")

    match = next(
        (r for r in run.franchise_analyses if r.franchise_id == franchise.id),
        None,
    )
    if match is None:
        raise RuleNotFoundError(
            f"Franchise '{franchise.code}' was not included in analysis run v{run.analysis_version}."
        )

    return FranchiseAnalysisDetailResponse(
        run=_serialize_run(run, room=room, profile=run.scoring_profile),
        analysis=_serialize_franchise_entry(match),
        total_franchises=len(run.franchise_analyses),
        squad_players_summary=list(match.scoring_inputs_snapshot.get("roster") or []),
    )
