"""Phase 6.8 tests for default_balanced_ipl_v2 calibration, compatibility, and UI/API integration.

NOTE: All player records and statistics created in this test module are clearly labeled
SYNTHETIC TEST FIXTURES (prefix 'SYN-P68') and do not modify or fabricate real historical IPL records.
"""

from datetime import timedelta
from decimal import Decimal
import json
from types import SimpleNamespace
import uuid

from alembic import command
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.seed import seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.models import (
    AuctionAnalysisRun,
    AuctionFranchiseAnalysis,
    AuctionScoringProfile,
    Franchise,
    Player,
    RuleProfile,
    Season,
    SimulationFranchiseState,
    SimulationRoomConfig,
)
from app.schemas.arena import SquadPlayerHistorySummary, SquadPlayerItem
from app.services import (
    DEFAULT_SCORING_PROFILE_NAME,
    DEFAULT_SCORING_PROFILE_V2_NAME,
    DEFAULT_SCORING_WEIGHTS,
    enqueue_completion_analysis_run,
    execute_analysis_run,
    generate_franchise_gemini_analysis,
    process_pending_analysis_runs,
)
from app.services.auction_analysis import (
    _PlayerStatsAggregate,
    _score_single_franchise,
    build_sanitized_gemini_prompt_payload,
)
from tests.conftest import build_alembic_config, jwt_headers, make_test_jwt

CTRL_ID = "ctrl-p68-user"
CTRL_HEADERS = jwt_headers(CTRL_ID)


def _bid_headers(code: str) -> dict[str, str]:
    return jwt_headers(f"franchise:{code}")


def _dummy_comp(
    *,
    wk: int = 2,
    bat: int = 6,
    ar: int = 4,
    bowl: int = 6,
    unknown: int = 0,
    retained: int = 2,
    auction: int | None = None,
    rtm: int = 0,
    overseas: int = 6,
    domestic: int | None = None,
    unverified_nat: int = 0,
    unverified_role: int | None = None,
) -> SimpleNamespace:
    total = wk + bat + ar + bowl + unknown
    if auction is None:
        auction = max(0, total - retained - rtm)
    if domestic is None:
        domestic = max(0, total - overseas - unverified_nat)
    if unverified_role is None:
        unverified_role = unknown
    return SimpleNamespace(
        wicketkeepers=wk,
        batters=bat,
        all_rounders=ar,
        bowlers=bowl,
        unknown_unclassified=unknown,
        total_players=total,
        retained_count=retained,
        auction_purchased_count=auction,
        rtm_purchased_count=rtm,
        overseas_count=overseas,
        domestic_count=domestic,
        unverified_nationality_count=unverified_nat,
        unverified_role_count=unverified_role,
    )


def _make_synthetic_players(
    *,
    specs: list[tuple[str, str | None, bool, str | None]],
) -> list[SquadPlayerItem]:
    """Build clearly labeled synthetic SquadPlayerItem objects."""
    items: list[SquadPlayerItem] = []
    for idx, (label, role, is_os, nat) in enumerate(specs):
        items.append(
            SquadPlayerItem(
                player_id=uuid.uuid5(uuid.NAMESPACE_DNS, f"syn-p68-{label}-{idx}"),
                full_name=f"SYN-P68 {label} {idx}",
                display_name=f"SYN-P68 {label} {idx}",
                nationality_code=nat,
                role=role,
                role_display=role or "Unverified Role",
                acquisition_type="retained" if idx < 2 else "auction_purchase",
                acquisition_source_id=uuid.uuid5(uuid.NAMESPACE_DNS, f"syn-src-{label}-{idx}"),
                acquisition_price_inr=60_000_000,
                is_overseas=is_os,
                is_overseas_in_room=is_os,
                simulation_franchise_code="SYN1",
                simulation_franchise_name="Synthetic Super Giants",
                historical_context=SquadPlayerHistorySummary(),
            )
        )
    return items


def _synthetic_rule() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.UUID("99999999-0000-4000-8000-000000000068"),
        version=1,
        min_squad_size=18,
        max_squad_size=25,
        max_overseas_players=8,
        playing_xi_size=11,
        max_overseas_in_xi=4,
    )


def _synthetic_purse(
    *,
    initial: int = 1_200_000_000,
    spent: int = 1_080_000_000,
    reconciled: bool = True,
) -> SimpleNamespace:
    rem = initial - spent
    pct = round((spent / initial) * 100, 2) if initial > 0 else 0
    return SimpleNamespace(
        initial_purse_inr=initial,
        remaining_purse_inr=rem,
        total_spent_inr=spent,
        spending_percentage=pct,
        ledger_reconciled=reconciled,
    )


def _synthetic_fstate(code: str = "CSK", name: str = "Chennai Super Kings") -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid5(uuid.NAMESPACE_DNS, f"syn-state-{code}"),
        franchise_id=uuid.uuid5(uuid.NAMESPACE_DNS, f"syn-fr-{code}"),
        franchise=SimpleNamespace(code=code, name=name),
    )


def _balanced_specs(*, unknown_indices: set[int] | None = None, nat_missing_indices: set[int] | None = None) -> list[tuple[str, str | None, bool, str | None]]:
    roles = (
        ["wicket_keeper"] * 2
        + ["batter"] * 6
        + ["all_rounder"] * 4
        + ["bowler"] * 6
    )
    unknown_indices = unknown_indices or set()
    nat_missing_indices = nat_missing_indices or set()
    specs: list[tuple[str, str | None, bool, str | None]] = []
    for i, r in enumerate(roles):
        is_os = i in {1, 5, 7, 11, 13, 17}
        nat = None if i in nat_missing_indices else ("AU" if is_os else "IN")
        role_val = None if i in unknown_indices else r
        specs.append((f"Bal-{i}", role_val, is_os and nat is not None, nat))
    return specs


def test_v2_synthetic_calibration_missing_stats_unknown_roles_overseas_and_ties() -> None:
    """Tests 1-10 & 14: Synthetic benchmarks covering stats, missing stats/roles, overseas, ledger, ties, and determinism."""
    rules = _synthetic_rule()
    f_state = _synthetic_fstate("SYN1", "Synthetic Super Giants")
    purse_ok = _synthetic_purse()
    valid_ok = SimpleNamespace(valid=True, errors=[])

    # A. Verified solid (0.72 avg quality) vs Missing stats vs Verified struggling (0.46 quality)
    players_bal = _make_synthetic_players(specs=_balanced_specs())
    comp_bal = _dummy_comp()

    stats_strong = {
        p.player_id: _PlayerStatsAggregate(
            has_mode_stats=True,
            has_any_stats=True,
            matches=45,
            runs=1400,
            wickets=50,
            batting_avg=Decimal("36.0"),
            strike_rate=Decimal("146.0"),
            economy_rate=Decimal("7.10"),
            bowling_avg=Decimal("21.0"),
            fifties=9,
            hundreds=1,
        )
        for p in players_bal
    }
    stats_moderate_verified = {
        p.player_id: _PlayerStatsAggregate(
            has_mode_stats=True,
            has_any_stats=True,
            matches=24,
            runs=720,
            wickets=24,
            batting_avg=Decimal("26.5"),
            strike_rate=Decimal("131.0"),
            economy_rate=Decimal("8.20"),
            bowling_avg=Decimal("28.5"),
            fifties=3,
            hundreds=0,
        )
        for p in players_bal
    }
    stats_weak_verified = {
        p.player_id: _PlayerStatsAggregate(
            has_mode_stats=True,
            has_any_stats=True,
            matches=12,
            runs=180,
            wickets=4,
            batting_avg=Decimal("11.0"),
            strike_rate=Decimal("98.0"),
            economy_rate=Decimal("11.20"),
            bowling_avg=Decimal("52.0"),
            fifties=0,
            hundreds=0,
        )
        for p in players_bal
    }

    res_strong = _score_single_franchise(
        room=None,  # type: ignore[arg-type]
        rules=rules,  # type: ignore[arg-type]
        franchise_state=f_state,  # type: ignore[arg-type]
        players=players_bal,
        composition=comp_bal,
        validation=valid_ok,
        purse_summary=purse_ok,
        weights=DEFAULT_SCORING_WEIGHTS,
        stats_by_player=stats_strong,
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME,
        profile_version=2,
    )
    res_mod_v2 = _score_single_franchise(
        room=None,  # type: ignore[arg-type]
        rules=rules,  # type: ignore[arg-type]
        franchise_state=f_state,  # type: ignore[arg-type]
        players=players_bal,
        composition=comp_bal,
        validation=valid_ok,
        purse_summary=purse_ok,
        weights=DEFAULT_SCORING_WEIGHTS,
        stats_by_player=stats_moderate_verified,
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME,
        profile_version=2,
    )
    res_nostats_v2 = _score_single_franchise(
        room=None,  # type: ignore[arg-type]
        rules=rules,  # type: ignore[arg-type]
        franchise_state=f_state,  # type: ignore[arg-type]
        players=players_bal,
        composition=comp_bal,
        validation=valid_ok,
        purse_summary=purse_ok,
        weights=DEFAULT_SCORING_WEIGHTS,
        stats_by_player={},
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME,
        profile_version=2,
    )
    res_weak_v2 = _score_single_franchise(
        room=None,  # type: ignore[arg-type]
        rules=rules,  # type: ignore[arg-type]
        franchise_state=f_state,  # type: ignore[arg-type]
        players=players_bal,
        composition=comp_bal,
        validation=valid_ok,
        purse_summary=purse_ok,
        weights=DEFAULT_SCORING_WEIGHTS,
        stats_by_player=stats_weak_verified,
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME,
        profile_version=2,
    )

    # Monotonic calibration invariant under V2: Strong > Verified Moderate (0.62+) > Missing Stats (0.55) > Verified Weak (0.45)
    assert res_strong["deterministic_score"] > res_mod_v2["deterministic_score"]
    assert res_mod_v2["deterministic_score"] > res_nostats_v2["deterministic_score"]
    assert res_nostats_v2["deterministic_score"] > res_weak_v2["deterministic_score"]
    assert res_strong["data_coverage"]["confidence_tier"] == "HIGH"
    assert res_strong["data_coverage"]["evidence_sufficient"] is True
    assert res_nostats_v2["data_coverage"]["stats_coverage_pct"] == "0.00"
    assert res_nostats_v2["data_coverage"]["confidence_tier"] == "MODERATE"

    # B. Missing batting stats only vs Missing bowling stats only
    only_bowl_stats = {p.player_id: stats_strong[p.player_id] for p in players_bal if p.role == "bowler"}
    only_bat_stats = {p.player_id: stats_strong[p.player_id] for p in players_bal if p.role == "batter"}
    res_miss_bat = _score_single_franchise(
        room=None, rules=rules, franchise_state=f_state, players=players_bal,  # type: ignore[arg-type]
        composition=comp_bal, validation=valid_ok, purse_summary=purse_ok,
        weights=DEFAULT_SCORING_WEIGHTS, stats_by_player=only_bowl_stats,
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME, profile_version=2,
    )
    res_miss_bowl = _score_single_franchise(
        room=None, rules=rules, franchise_state=f_state, players=players_bal,  # type: ignore[arg-type]
        composition=comp_bal, validation=valid_ok, purse_summary=purse_ok,
        weights=DEFAULT_SCORING_WEIGHTS, stats_by_player=only_bat_stats,
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME, profile_version=2,
    )
    assert Decimal(res_miss_bat["category_scores"]["batting_strength"]["score_decimal"]) > Decimal("0")
    assert Decimal(res_miss_bowl["category_scores"]["bowling_strength"]["score_decimal"]) > Decimal("0")
    assert Decimal(res_miss_bat["category_scores"]["batting_strength"]["score_decimal"]) < Decimal(res_strong["category_scores"]["batting_strength"]["score_decimal"])

    # C. Missing role metadata: conservative 0.30 allocation avoids -13.58 cliff WITHOUT inflating above verified specialists
    unk_6_idx = {3, 4, 8, 9, 14, 15}
    players_unk6 = _make_synthetic_players(specs=_balanced_specs(unknown_indices=unk_6_idx))
    comp_unk6 = _dummy_comp(wk=2, bat=4, ar=2, bowl=4, unknown=6)
    res_unk6_v1 = _score_single_franchise(
        room=None, rules=rules, franchise_state=f_state, players=players_unk6,  # type: ignore[arg-type]
        composition=comp_unk6, validation=valid_ok, purse_summary=purse_ok,
        weights=DEFAULT_SCORING_WEIGHTS, stats_by_player={},
        profile_name=DEFAULT_SCORING_PROFILE_NAME, profile_version=1,
    )
    res_unk6_v2 = _score_single_franchise(
        room=None, rules=rules, franchise_state=f_state, players=players_unk6,  # type: ignore[arg-type]
        composition=comp_unk6, validation=valid_ok, purse_summary=purse_ok,
        weights=DEFAULT_SCORING_WEIGHTS, stats_by_player={},
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME, profile_version=2,
    )
    all_unk_players = _make_synthetic_players(specs=[("Unk", None, False, None) for _ in range(18)])
    comp_all_unk = _dummy_comp(wk=0, bat=0, ar=0, bowl=0, unknown=18, overseas=0, unverified_nat=18)
    res_all_unk_v2 = _score_single_franchise(
        room=None, rules=rules, franchise_state=f_state, players=all_unk_players,  # type: ignore[arg-type]
        composition=comp_all_unk, validation=valid_ok, purse_summary=purse_ok,
        weights=DEFAULT_SCORING_WEIGHTS, stats_by_player={},
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME, profile_version=2,
    )
    # Safeguard invariant: full verified > 6-unknown V2 > 6-unknown V1 harsh cliff, and all-unknown never beats verified balanced!
    assert res_nostats_v2["deterministic_score"] > res_unk6_v2["deterministic_score"]
    assert res_unk6_v2["deterministic_score"] > res_all_unk_v2["deterministic_score"]
    assert Decimal(res_all_unk_v2["category_scores"]["all_rounder_balance"]["score_decimal"]) <= Decimal("5.00")
    assert Decimal(res_all_unk_v2["category_scores"]["wicketkeeper_coverage"]["score_decimal"]) <= Decimal("2.25")
    # V1 behavior stayed untouched (exact 86.55 for 2 WK / 4 BAT / 2 AR / 4 BOWL / 6 UNK)
    assert res_unk6_v1["deterministic_score"] == Decimal("86.55")
    assert res_unk6_v2["deterministic_score"] > res_unk6_v1["deterministic_score"]

    # D. Sparse squads (2 players) vs Full compliant vs Overseas cap breach vs Unreconciled ledger
    sparse_players = players_bal[:2]
    res_sparse = _score_single_franchise(
        room=None, rules=rules, franchise_state=f_state, players=sparse_players,  # type: ignore[arg-type]
        composition=_dummy_comp(wk=2, bat=0, ar=0, bowl=0, unknown=0, retained=2, auction=0, overseas=1, domestic=1),
        validation=SimpleNamespace(valid=False, errors=["Too few players"]),
        purse_summary=_synthetic_purse(spent=280_000_000),
        weights=DEFAULT_SCORING_WEIGHTS, stats_by_player={},
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME, profile_version=2,
    )
    assert res_sparse["deterministic_score"] < Decimal("35.00")
    assert res_sparse["data_coverage"]["confidence_tier"] == "LIMITED"
    assert res_sparse["data_coverage"]["evidence_sufficient"] is False

    res_os_bad = _score_single_franchise(
        room=None, rules=rules, franchise_state=f_state, players=players_bal,  # type: ignore[arg-type]
        composition=_dummy_comp(overseas=9, domestic=9),
        validation=SimpleNamespace(valid=False, errors=["Overseas limit exceeded"]),
        purse_summary=purse_ok, weights=DEFAULT_SCORING_WEIGHTS, stats_by_player=stats_strong,
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME, profile_version=2,
    )
    assert Decimal(res_os_bad["category_scores"]["overseas_balance"]["score_decimal"]) < Decimal("3.00")

    res_unreconciled = _score_single_franchise(
        room=None, rules=rules, franchise_state=f_state, players=players_bal,  # type: ignore[arg-type]
        composition=comp_bal, validation=SimpleNamespace(valid=False, errors=["Ledger mismatch"]),
        purse_summary=_synthetic_purse(reconciled=False),
        weights=DEFAULT_SCORING_WEIGHTS, stats_by_player=stats_strong,
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME, profile_version=2,
    )
    assert Decimal(res_unreconciled["category_scores"]["purse_utilization"]["score_decimal"]) == Decimal("0.00")
    assert res_unreconciled["deterministic_score"] < res_strong["deterministic_score"]

    # E. Determinism check: identical inputs produce bit-for-bit identical V2 result
    res_strong_repeat = _score_single_franchise(
        room=None, rules=rules, franchise_state=f_state, players=players_bal,  # type: ignore[arg-type]
        composition=comp_bal, validation=valid_ok, purse_summary=purse_ok,
        weights=DEFAULT_SCORING_WEIGHTS, stats_by_player=stats_strong,
        profile_name=DEFAULT_SCORING_PROFILE_V2_NAME, profile_version=2,
    )
    assert res_strong["deterministic_score"] == res_strong_repeat["deterministic_score"]
    assert res_strong["category_scores"] == res_strong_repeat["category_scores"]
    assert res_strong["data_coverage"] == res_strong_repeat["data_coverage"]


def test_v2_default_room_pinning_empty_short_circuit_gemini_optional_and_v1_compatibility(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tests 11-15: Default V2 on new rooms, 0-player short-circuit, Gemini unavailable/malformed, and V1-vs-V2 retry isolation."""
    monkeypatch.setattr("app.workers.analysis_worker.AuctionAnalysisWorker.run_once", lambda self: 0)
    seed_initial_data(db_session)

    src = DataSourceInput(source_name="SYN-P68 Fixture", license_information="MIT", reliability_status="VERIFIED")
    service = HistoricalIngestionService(db_session)
    service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2025",
                "event_name": "2025 Synthetic Fixture",
                "full_name": "SYN-P68 Retained Keeper",
                "nationality_code": "IN",
                "player_category": "wicket_keeper",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "CSK",
                "final_price_inr": 140_000_000,
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2025",
                "event_name": "2025 Synthetic Fixture",
                "full_name": "SYN-P68 Unknown Mystery",
                "nationality_code": None,
                "player_category": None,
                "base_price_inr": 10_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "MI",
                "final_price_inr": 30_000_000,
                "source_status": "UNVERIFIED",
            },
        ],
        src,
        f"syn_p68_{uuid.uuid4().hex[:6]}.json",
    )
    db_session.commit()

    season_2025 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2025"))
    assert season_2025 is not None
    rules_resp = client.get(f"/api/v1/rules/{season_2025.id}").json()
    rule_id = rules_resp["rule_profiles"][0]["id"]

    players_by_name = {
        p.full_name: p
        for p in db_session.scalars(select(Player).where(Player.full_name.like("SYN-P68 %"))).all()
    }

    # 1. Newly created room without explicit profile pins V2 automatically
    room_res = client.post(
        "/api/v1/simulation-rooms",
        json={
            "room_code": f"P68V2-{uuid.uuid4().hex[:5].upper()}",
            "name": "Phase 6.8 V2 Default Room",
            "mode_code": "fiery",
            "rule_profile_id": rule_id,
            "strict_completion_checks": False,
        },
        headers=CTRL_HEADERS,
    )
    assert room_res.status_code == 201, room_res.text
    room_id = room_res.json()["id"]

    # Check pinned V2 profile in DB
    room_obj = db_session.scalar(select(SimulationRoomConfig).where(SimulationRoomConfig.id == uuid.UUID(room_id)))
    assert room_obj is not None and room_obj.scoring_profile is not None
    assert room_obj.scoring_profile.profile_name == DEFAULT_SCORING_PROFILE_V2_NAME
    assert room_obj.scoring_profile.version == 2

    # Retain keeper for CSK, bid & sell mystery player to MI, leaving 8 empty teams
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        json={
            "franchise_code": "CSK",
            "player_id": str(players_by_name["SYN-P68 Retained Keeper"].id),
            "slot_order": 1,
            "player_category": "capped",
            "is_overseas": False,
            "idempotency_key": f"r-{uuid.uuid4().hex[:6]}",
        },
        headers=CTRL_HEADERS,
    )
    client.post(f"/api/v1/simulation-rooms/{room_id}/transition", json={"target_state": "WAITING", "reason": "Open"}, headers=CTRL_HEADERS)
    gen_r = client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        json={"include_mode_pool": True, "custom_players": [], "player_ids": [str(players_by_name["SYN-P68 Unknown Mystery"].id)], "idempotency_key": f"g-{uuid.uuid4().hex[:6]}"},
        headers=CTRL_HEADERS,
    )
    assert gen_r.status_code == 201, gen_r.text
    for target in ("READY", "LIVE"):
        client.post(f"/api/v1/simulation-rooms/{room_id}/transition", json={"target_state": target, "reason": target}, headers=CTRL_HEADERS)
    lot = client.post(f"/api/v1/simulation-rooms/{room_id}/lots/open-next", headers=CTRL_HEADERS).json()
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot['id']}/bids",
        json={"franchise_code": "MI", "bid_amount_inr": 15_000_000, "idempotency_key": f"b-{uuid.uuid4().hex[:6]}"},
        headers=_bid_headers("MI"),
    )
    client.post(f"/api/v1/simulation-rooms/{room_id}/lots/{lot['id']}/finalize", json={"outcome": "SOLD", "reason": "Sold MI"}, headers=CTRL_HEADERS)
    assert client.post(f"/api/v1/simulation-rooms/{room_id}/transition", json={"target_state": "COMPLETED", "reason": "Done"}, headers=CTRL_HEADERS).status_code == 200

    # 2. Gemini calls are skipped cleanly for the 8 empty 0-player teams (only 2 prompts sent!)
    captured_prompts: list[str] = []

    def _mock_gemini_v2(*, api_key: str, model_name: str, prompt_json: str, timeout_seconds: float) -> str:
        captured_prompts.append(prompt_json)
        data = json.loads(prompt_json)
        tf = data["target_franchise"]
        return json.dumps(
            {
                "overall_assessment": f"{tf['code']} evaluated strictly on deterministic V2 score {tf['authoritative_deterministic_score_out_of_100']}.",
                "key_strengths": ["Clear auction discipline."],
                "key_weaknesses": ["Limited squad size."],
                "batting_assessment": "Minimal verified batting volume in sparse simulation.",
                "bowling_assessment": "Minimal verified bowling depth in sparse simulation.",
                "squad_balance_assessment": "Partial squad requires additional auctions.",
                "auction_strategy_assessment": "Targeted single acquisition executed.",
                "purse_utilization_assessment": "Large remaining capital cleanly reconciled.",
                "ranking_explanation": f"Rank #{tf['final_rank']} from immutable deterministic score.",
                "improvement_recommendations": ["Fill minimum squad slots."],
            }
        )

    processed = process_pending_analysis_runs(
        db_session,
        settings=get_settings().model_copy(update={"gemini_api_key": "dummy-key"}),
        generator_fn=_mock_gemini_v2,
    )
    assert len(processed) == 1
    assert len(captured_prompts) == 2

    complete = client.get(f"/api/v1/simulation-rooms/{room_id}/analysis", headers=CTRL_HEADERS).json()
    assert complete["run"]["scoring_profile_name"] == DEFAULT_SCORING_PROFILE_V2_NAME
    assert complete["run"]["scoring_profile_version"] == 2
    assert complete["run"]["ai_overall_status"] == "COMPLETED"
    empty_rows = [e for e in complete["leaderboard"] if e["squad_size"] == 0]
    assert len(empty_rows) == 8
    assert all(e["ai_model"] == "deterministic-empty-squad-v2" for e in empty_rows)
    assert all(e["data_coverage"]["confidence_tier"] == "INSUFFICIENT" for e in empty_rows)
    assert all(e["final_rank"] == 3 and e["is_tied"] is True for e in empty_rows)

    # 3. Gemini malformed response never mutates deterministic score or leaderboard order
    bad_ai = generate_franchise_gemini_analysis(
        build_sanitized_gemini_prompt_payload(
            mode_code="fiery",
            mode_display_name="Fiery Mode",
            season_year=2025,
            rule_summary={"min_squad_size": 18},
            franchise_code="MI",
            franchise_name="Mumbai Indians",
            final_rank=2,
            is_tied=False,
            deterministic_score="18.00",
            rule_compliant=False,
            purse_summary={"initial_purse_inr": 1200000000, "total_spent_inr": 15000000, "remaining_purse_inr": 1185000000},
            category_scores={},
            data_coverage={},
            roster_summary=[],
            peer_leaderboard=[],
        ),
        settings=get_settings().model_copy(update={"gemini_api_key": "k", "gemini_max_retries": 0}),
        generator_fn=lambda **_kw: '{"deterministic_score": 100.0, "final_rank": 1}',
    )
    assert bad_ai.status == "FAILED" and bad_ai.payload is None

    # 4. Gemini unavailable keeps deterministic ranking intact cleanly
    room_nokey = client.post(
        "/api/v1/simulation-rooms",
        json={
            "room_code": f"P68NK-{uuid.uuid4().hex[:5].upper()}",
            "name": "Phase 6.8 NoKey Room",
            "mode_code": "fiery",
            "rule_profile_id": rule_id,
            "strict_completion_checks": False,
        },
        headers=CTRL_HEADERS,
    ).json()
    nk_id = room_nokey["id"]
    client.post(
        f"/api/v1/simulation-rooms/{nk_id}/retentions",
        json={
            "franchise_code": "CSK",
            "player_id": str(players_by_name["SYN-P68 Unknown Mystery"].id),
            "slot_order": 1,
            "player_category": "capped",
            "is_overseas": False,
            "idempotency_key": f"rnk-{uuid.uuid4().hex[:6]}",
        },
        headers=CTRL_HEADERS,
    )
    client.post(f"/api/v1/simulation-rooms/{nk_id}/transition", json={"target_state": "WAITING", "reason": "Open"}, headers=CTRL_HEADERS)
    client.post(
        f"/api/v1/simulation-rooms/{nk_id}/generate-lots",
        json={"include_mode_pool": True, "custom_players": [], "player_ids": [str(players_by_name["SYN-P68 Retained Keeper"].id)], "idempotency_key": f"gnk-{uuid.uuid4().hex[:6]}"},
        headers=CTRL_HEADERS,
    )
    for target in ("READY", "LIVE", "COMPLETED"):
        client.post(f"/api/v1/simulation-rooms/{nk_id}/transition", json={"target_state": target, "reason": target}, headers=CTRL_HEADERS)

    process_pending_analysis_runs(db_session, settings=get_settings().model_copy(update={"gemini_api_key": None}))
    nk_res = client.get(f"/api/v1/simulation-rooms/{nk_id}/analysis", headers=CTRL_HEADERS).json()
    assert nk_res["run"]["status"] == "COMPLETED"
    assert nk_res["run"]["ai_overall_status"] == "PARTIAL"
    assert nk_res["leaderboard"][0]["franchise"]["code"] == "CSK"
    assert nk_res["leaderboard"][0]["ai_status"] == "UNAVAILABLE"

    # 5. Legacy V1 room stays pinned to V1 AND explicit V2 retry adds immutable v2 without altering v1
    v1_room = client.post(
        "/api/v1/simulation-rooms",
        json={
            "room_code": f"P68L1-{uuid.uuid4().hex[:5].upper()}",
            "name": "Phase 6.8 Legacy V1 Room",
            "mode_code": "fiery",
            "rule_profile_id": rule_id,
            "strict_completion_checks": False,
            "scoring_profile_name": DEFAULT_SCORING_PROFILE_NAME,
            "scoring_profile_version": 1,
        },
        headers=CTRL_HEADERS,
    ).json()
    l1_id = v1_room["id"]
    client.post(
        f"/api/v1/simulation-rooms/{l1_id}/retentions",
        json={
            "franchise_code": "CSK",
            "player_id": str(players_by_name["SYN-P68 Unknown Mystery"].id),
            "slot_order": 1,
            "player_category": "capped",
            "is_overseas": False,
            "idempotency_key": f"rl1-{uuid.uuid4().hex[:6]}",
        },
        headers=CTRL_HEADERS,
    )
    client.post(f"/api/v1/simulation-rooms/{l1_id}/transition", json={"target_state": "WAITING", "reason": "Open"}, headers=CTRL_HEADERS)
    client.post(
        f"/api/v1/simulation-rooms/{l1_id}/generate-lots",
        json={"include_mode_pool": True, "custom_players": [], "player_ids": [str(players_by_name["SYN-P68 Retained Keeper"].id)], "idempotency_key": f"gl1-{uuid.uuid4().hex[:6]}"},
        headers=CTRL_HEADERS,
    )
    for target in ("READY", "LIVE", "COMPLETED"):
        client.post(f"/api/v1/simulation-rooms/{l1_id}/transition", json={"target_state": target, "reason": target}, headers=CTRL_HEADERS)
    process_pending_analysis_runs(db_session, settings=get_settings().model_copy(update={"gemini_api_key": None}))
    v1_complete = client.get(f"/api/v1/simulation-rooms/{l1_id}/analysis", headers=CTRL_HEADERS).json()
    v1_score_orig = Decimal(str(v1_complete["leaderboard"][0]["deterministic_score"]))
    assert v1_complete["run"]["scoring_profile_name"] == DEFAULT_SCORING_PROFILE_NAME
    assert v1_complete["run"]["scoring_profile_version"] == 1

    up_retry = client.post(
        f"/api/v1/simulation-rooms/{l1_id}/analysis/retry?force_new_version=true&scoring_profile_name=default_balanced_ipl_v2&scoring_profile_version=2",
        headers=CTRL_HEADERS,
    )
    assert up_retry.status_code == 200, up_retry.text
    assert up_retry.json()["analysis_run"]["scoring_profile_version"] == 2
    process_pending_analysis_runs(db_session, settings=get_settings().model_copy(update={"gemini_api_key": None}))

    runs_pair = db_session.scalars(
        select(AuctionAnalysisRun)
        .where(AuctionAnalysisRun.room_config_id == uuid.UUID(l1_id))
        .order_by(AuctionAnalysisRun.analysis_version.asc())
    ).all()
    assert [r.analysis_version for r in runs_pair] == [1, 2]
    assert runs_pair[0].scoring_profile_version == 1
    assert runs_pair[1].scoring_profile_version == 2
    v1_persisted = db_session.scalar(
        select(AuctionFranchiseAnalysis)
        .join(Franchise)
        .where(AuctionFranchiseAnalysis.analysis_run_id == runs_pair[0].id, Franchise.code == "CSK")
    )
    assert v1_persisted is not None and v1_persisted.deterministic_score == v1_score_orig


def test_alembic_d8e3f21b9a04_migration_backfill_and_downgrade_roundtrip(
    test_database_url: str,
    db_session: Session,
) -> None:
    """Verify backward-compatible upgrade backfill pins legacy rooms to V1 and downgrade preserves V1."""
    seed_initial_data(db_session)
    db_session.commit()
    cfg = build_alembic_config(test_database_url)
    engine = create_engine(test_database_url, pool_pre_ping=True)
    try:
        # Downgrade strictly to Phase 6.6 schema (c7b2e19a4f10), insert a legacy room row, then upgrade -> head!
        command.downgrade(cfg, "c7b2e19a4f10")
        with engine.begin() as conn:
            mode_id = conn.execute(
                text("SELECT id FROM auction_modes WHERE code = 'fiery' LIMIT 1")
            ).scalar_one()
            rule_id = conn.execute(
                text("SELECT id FROM rule_profiles LIMIT 1")
            ).scalar_one()
            legacy_room_id = uuid.uuid4()
            conn.execute(
                text(
                    "INSERT INTO simulation_room_configs (id, room_code, name, mode_id, rule_profile_id, status) "
                    "VALUES (:id, 'LEG-MIG1', 'Legacy', :mid, :rid, 'COMPLETED')"
                ),
                {"id": legacy_room_id, "mid": mode_id, "rid": rule_id},
            )

        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            pinned_id = conn.execute(
                text("SELECT scoring_profile_id FROM simulation_room_configs WHERE id = :id"),
                {"id": legacy_room_id},
            ).scalar_one()
            assert str(pinned_id) == "66000000-0000-4000-8000-000000000001"
            active_name = conn.execute(
                text("SELECT profile_name FROM auction_scoring_profiles WHERE active = true")
            ).scalar_one()
            assert active_name == DEFAULT_SCORING_PROFILE_V2_NAME

        # Downgrade when no V2 runs exist cleanly removes V2 profile row & restores V1 active.
        command.downgrade(cfg, "c7b2e19a4f10")
        with engine.connect() as conn:
            active_after_down = conn.execute(
                text("SELECT profile_name FROM auction_scoring_profiles WHERE active = true")
            ).scalar_one()
            assert active_after_down == DEFAULT_SCORING_PROFILE_NAME
            v2_exists_empty = conn.execute(
                text("SELECT COUNT(*) FROM auction_scoring_profiles WHERE id = :id"),
                {"id": uuid.UUID("66000000-0000-4000-8000-000000000002")},
            ).scalar_one()
            assert v2_exists_empty == 0

        # Upgrade back to head, persist BOTH V1 and V2 analysis runs, then downgrade -> ZERO data loss!
        command.upgrade(cfg, "head")
        with engine.begin() as conn:
            v1_run_id = uuid.uuid4()
            v2_run_id = uuid.uuid4()
            v2_room_id = uuid.uuid4()
            conn.execute(
                text(
                    "INSERT INTO simulation_room_configs (id, room_code, name, mode_id, rule_profile_id, scoring_profile_id, status) "
                    "VALUES (:id, 'V2-MIG2', 'V2Room', :mid, :rid, :spid, 'COMPLETED')"
                ),
                {
                    "id": v2_room_id,
                    "mid": mode_id,
                    "rid": rule_id,
                    "spid": uuid.UUID("66000000-0000-4000-8000-000000000002"),
                },
            )
            conn.execute(
                text(
                    "INSERT INTO auction_analysis_runs (id, room_config_id, scoring_profile_id, scoring_profile_version, analysis_version, status, ai_overall_status, idempotency_key) "
                    "VALUES (:id, :rcid, :spid, 1, 1, 'COMPLETED', 'COMPLETED', 'mig-v1-key')"
                ),
                {
                    "id": v1_run_id,
                    "rcid": legacy_room_id,
                    "spid": uuid.UUID("66000000-0000-4000-8000-000000000001"),
                },
            )
            conn.execute(
                text(
                    "INSERT INTO auction_analysis_runs (id, room_config_id, scoring_profile_id, scoring_profile_version, analysis_version, status, ai_overall_status, idempotency_key) "
                    "VALUES (:id, :rcid, :spid, 2, 1, 'COMPLETED', 'COMPLETED', 'mig-v2-key')"
                ),
                {
                    "id": v2_run_id,
                    "rcid": v2_room_id,
                    "spid": uuid.UUID("66000000-0000-4000-8000-000000000002"),
                },
            )

        command.downgrade(cfg, "c7b2e19a4f10")
        with engine.connect() as conn:
            preserved_runs = conn.execute(
                text("SELECT COUNT(*) FROM auction_analysis_runs WHERE id IN (:v1id, :v2id)"),
                {"v1id": v1_run_id, "v2id": v2_run_id},
            ).scalar_one()
            assert preserved_runs == 2
            v2_active_flag = conn.execute(
                text("SELECT active FROM auction_scoring_profiles WHERE id = :id"),
                {"id": uuid.UUID("66000000-0000-4000-8000-000000000002")},
            ).scalar_one()
            assert v2_active_flag is False
            active_restored = conn.execute(
                text("SELECT profile_name FROM auction_scoring_profiles WHERE active = true")
            ).scalar_one()
            assert active_restored == DEFAULT_SCORING_PROFILE_NAME

        command.upgrade(cfg, "head")
    finally:
        engine.dispose()


def test_v2_multiplayer_websocket_realtime_completion_and_leaderboard_e2e(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Multiplayer WS + HTTP E2E verifying V2 analysis sync events across concurrent clients."""
    monkeypatch.setattr("app.workers.analysis_worker.AuctionAnalysisWorker.run_once", lambda self: 0)
    seed_initial_data(db_session)
    src = DataSourceInput(source_name="SYN-P68 MP E2E", license_information="MIT", reliability_status="VERIFIED")
    svc = HistoricalIngestionService(db_session)
    svc.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2025",
                "event_name": "2025 Synthetic MP",
                "full_name": "SYN-P68 MP Allrounder",
                "nationality_code": "IN",
                "player_category": "all_rounder",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "CSK",
                "final_price_inr": 80_000_000,
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2025",
                "event_name": "2025 Synthetic MP",
                "full_name": "SYN-P68 MP Bowler",
                "nationality_code": "AU",
                "player_category": "bowler",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "MI",
                "final_price_inr": 70_000_000,
                "source_status": "VERIFIED",
            },
        ],
        src,
        f"syn_mp_{uuid.uuid4().hex[:6]}.json",
    )
    db_session.commit()

    season_2025 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2025"))
    assert season_2025 is not None
    rule_id = client.get(f"/api/v1/rules/{season_2025.id}").json()["rule_profiles"][0]["id"]
    p_map = {p.full_name: p for p in db_session.scalars(select(Player).where(Player.full_name.like("SYN-P68 MP %"))).all()}

    room = client.post(
        "/api/v1/simulation-rooms",
        json={
            "room_code": f"P68MP-{uuid.uuid4().hex[:5].upper()}",
            "name": "Phase 6.8 Multiplayer E2E",
            "mode_code": "fiery",
            "rule_profile_id": rule_id,
            "strict_completion_checks": False,
        },
        headers=CTRL_HEADERS,
    ).json()
    rid = room["id"]

    client.post(f"/api/v1/simulation-rooms/{rid}/transition", json={"target_state": "WAITING", "reason": "Open"}, headers=CTRL_HEADERS)
    client.post(
        f"/api/v1/simulation-rooms/{rid}/generate-lots",
        json={
            "include_mode_pool": True,
            "custom_players": [],
            "player_ids": [str(p_map["SYN-P68 MP Allrounder"].id), str(p_map["SYN-P68 MP Bowler"].id)],
            "idempotency_key": f"mp-{uuid.uuid4().hex[:6]}",
        },
        headers=CTRL_HEADERS,
    )
    for target in ("READY", "LIVE"):
        client.post(f"/api/v1/simulation-rooms/{rid}/transition", json={"target_state": target, "reason": target}, headers=CTRL_HEADERS)

    csk_tok = make_test_jwt("franchise:CSK")
    mi_tok = make_test_jwt("franchise:MI")
    with client.websocket_connect(
        f"/api/v1/ws/simulation-rooms/{rid}?franchise_code=CSK",
        headers={"Authorization": f"Bearer {csk_tok}", "Origin": "http://localhost:3000"},
    ) as ws_csk, client.websocket_connect(
        f"/api/v1/ws/simulation-rooms/{rid}?franchise_code=MI",
        headers={"Authorization": f"Bearer {mi_tok}", "Origin": "http://localhost:3000"},
    ) as ws_mi:
        assert ws_csk.receive_json()["event_type"] == "ROOM_SYNC"
        assert ws_mi.receive_json()["event_type"] == "ROOM_SYNC"

        for team, amt in (("CSK", 25_000_000), ("MI", 30_000_000)):
            lot = client.post(f"/api/v1/simulation-rooms/{rid}/lots/open-next", headers=CTRL_HEADERS).json()
            assert (
                client.post(
                    f"/api/v1/simulation-rooms/{rid}/lots/{lot['id']}/bids",
                    json={"franchise_code": team, "bid_amount_inr": amt, "idempotency_key": f"mpb-{team}-{uuid.uuid4().hex[:5]}"},
                    headers=_bid_headers(team),
                ).status_code
                == 201
            )
            assert (
                client.post(
                    f"/api/v1/simulation-rooms/{rid}/lots/{lot['id']}/finalize",
                    json={"outcome": "SOLD", "reason": f"Sold {team}"},
                    headers=CTRL_HEADERS,
                ).status_code
                == 200
            )

        assert (
            client.post(
                f"/api/v1/simulation-rooms/{rid}/transition",
                json={"target_state": "COMPLETED", "reason": "Complete MP E2E"},
                headers=CTRL_HEADERS,
            ).status_code
            == 200
        )

        seen_events_csk: list[str] = []
        for _ in range(30):
            ev = ws_csk.receive_json()
            if ev.get("event_type"):
                seen_events_csk.append(ev["event_type"])
            if "AUCTION_ANALYSIS_STARTED" in seen_events_csk:
                break
        assert "AUCTION_COMPLETED" in seen_events_csk
        assert "AUCTION_ANALYSIS_STARTED" in seen_events_csk

        process_pending_analysis_runs(
            db_session,
            settings=get_settings().model_copy(update={"gemini_api_key": None}),
        )

        # Verify MI receives AUCTION_ANALYSIS_COMPLETED over its independent WebSocket
        seen_events_mi: list[str] = []
        for _ in range(30):
            ev = ws_mi.receive_json()
            if ev.get("event_type"):
                seen_events_mi.append(ev["event_type"])
            if "AUCTION_ANALYSIS_COMPLETED" in seen_events_mi:
                break
        assert "AUCTION_ANALYSIS_COMPLETED" in seen_events_mi

    lb = client.get(f"/api/v1/simulation-rooms/{rid}/analysis", headers=_bid_headers("CSK")).json()
    assert lb["run"]["scoring_profile_name"] == DEFAULT_SCORING_PROFILE_V2_NAME
    assert lb["run"]["scoring_profile_version"] == 2
    assert len(lb["leaderboard"]) == 10
    by_code = {e["franchise"]["code"]: e for e in lb["leaderboard"]}
    assert by_code["CSK"]["squad_size"] == 1
    assert by_code["MI"]["squad_size"] == 1
    assert by_code["CSK"]["data_coverage"]["confidence_tier"] == "LIMITED"
    assert by_code["RCB"]["ai_model"] == "deterministic-empty-squad-v2"
