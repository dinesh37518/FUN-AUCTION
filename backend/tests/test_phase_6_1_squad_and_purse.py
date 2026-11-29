from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.auth import AuthenticatedUser
from app.db.seed import seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.models import (
    AuctionEvent,
    AuctionMode,
    Franchise,
    FranchisePurseLedger,
    Player,
    PlayerSeason,
    PlayerSeasonStatistics,
    PlayerTeamHistory,
    RetentionSlab,
    RuleProfile,
    Season,
    SimulationAuctionLot,
)
from app.services import (
    RuleForbiddenError,
    RuleUnauthorizedError,
    authorize_room_member_read,
    reconcile_franchise_purse,
)
from tests.conftest import jwt_headers

CTRL_ID = "ctrl-p61-user"
CTRL_HEADERS = jwt_headers(CTRL_ID)


def _bid_headers(franchise_code: str) -> dict[str, str]:
    return jwt_headers(f"franchise:{franchise_code}")


def _seed_phase_6_1_data(db_session: Session) -> dict[str, Player]:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Phase 6.1 Squad Fixture",
        license_information="MIT",
        reliability_status="VERIFIED",
    )
    service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P61 Retained Keeper",
                "nationality_code": "IN",
                "player_category": "wicket_keeper",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "CSK",
                "final_price_inr": 160_000_000,
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P61 Released Batter",
                "nationality_code": "IN",
                "player_category": "batter",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "CSK",
                "final_price_inr": 100_000_000,
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P61 RTM Overseas Allrounder",
                "nationality_code": "AU",
                "player_category": "all_rounder",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "transaction_type": "rtm_purchase",
                "winning_franchise_code": "RCB",
                "final_price_inr": 90_000_000,
                "original_currency": "USD",
                "original_price_unit": "USD_THOUSANDS",
                "original_final_price": "1100",
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P61 Unverified Prospect",
                "nationality_code": None,
                "player_category": "unknown",
                "base_price_inr": 5_000_000,
                "auction_status": "UNSOLD",
                "source_status": "PARTIALLY_VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P61 Unsold Fast Bowler",
                "nationality_code": "ZA",
                "player_category": "bowler",
                "base_price_inr": 15_000_000,
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2014",
                "event_name": "2014 Vintage Auction",
                "full_name": "P61 Vintage Legend",
                "nationality_code": "IN",
                "player_category": "batter",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "MI",
                "final_price_inr": 125_000_000,
                "source_status": "VERIFIED",
            },
        ],
        source,
        f"p61_fixture_{uuid.uuid4().hex[:6]}.json",
    )

    # Mark P61 RTM Overseas Allrounder entry explicitly as rtm_purchase + USD metadata
    db_session.flush()
    players = {p.full_name: p for p in db_session.scalars(select(Player)).all()}
    rtm_player = players["P61 RTM Overseas Allrounder"]
    keeper = players["P61 Retained Keeper"]
    season_2024 = db_session.scalar(select(Season).where(Season.year == 2024))
    rcb = db_session.scalar(select(Franchise).where(Franchise.code == "RCB"))
    mi = db_session.scalar(select(Franchise).where(Franchise.code == "MI"))
    assert season_2024 and rcb and mi

    db_session.execute(
        text(
            "UPDATE auction_player_entries SET transaction_type = 'rtm_purchase', "
            "original_currency = 'USD', original_price_unit = 'USD_THOUSANDS', original_final_price = 1100 "
            "WHERE player_id = :pid"
        ),
        {"pid": rtm_player.id},
    )
    # Clear P61 Unverified Prospect nationality_code so unverified checks trigger deterministically
    unv = players["P61 Unverified Prospect"]
    unv.nationality_code = None

    # Historical team association & season appearances strictly distinct from simulation ownership
    db_session.add(
        PlayerTeamHistory(
            player_id=rtm_player.id,
            season_id=season_2024.id,
            franchise_id=rcb.id,
            association_type="retained",
            source_status="VERIFIED",
        )
    )
    db_session.add(
        PlayerSeasonStatistics(
            player_id=keeper.id,
            season_id=season_2024.id,
            matches_played=14,
            source_status="VERIFIED",
        )
    )
    # Ensure PlayerSeason role matches cleanly for keeper
    ps_keeper = db_session.scalar(
        select(PlayerSeason).where(
            PlayerSeason.player_id == keeper.id,
            PlayerSeason.season_id == season_2024.id,
        )
    )
    if ps_keeper is not None:
        ps_keeper.role = "wicket_keeper"
    ps_rtm = db_session.scalar(
        select(PlayerSeason).where(
            PlayerSeason.player_id == rtm_player.id,
            PlayerSeason.season_id == season_2024.id,
        )
    )
    if ps_rtm is not None:
        ps_rtm.role = "all_rounder"

    db_session.commit()
    return {p.full_name: p for p in db_session.scalars(select(Player)).all()}


def _create_room_for_mode(
    client: TestClient,
    db_session: Session,
    *,
    mode_code: str,
    rule_profile_id: str,
    is_private: bool = False,
) -> dict:
    franchises = db_session.scalars(select(Franchise)).all()
    assignments = {f.code: f"franchise:{f.code}" for f in franchises}
    res = client.post(
        "/api/v1/simulation-rooms",
        headers=CTRL_HEADERS,
        json={
            "room_code": f"P61-{uuid.uuid4().hex[:8].upper()}",
            "name": f"Phase 6.1 {mode_code.title()} Room",
            "mode_code": mode_code,
            "rule_profile_id": rule_profile_id,
            "allow_provisional_rules": True,
            "is_private": is_private,
            "franchise_assignments": assignments,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


# 1, 2, 3, 4. Squad Aggregation, Filters, Historical Separation, Validation & Pinning
def test_squad_aggregation_search_filters_missing_attrs_and_pinned_rules(
    client: TestClient, db_session: Session
) -> None:
    players = _seed_phase_6_1_data(db_session)
    fiery_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert fiery_rule is not None

    # Create a custom strict pinned rule (version 50: max_squad_size=12, min_squad_size=11, max_overseas=1)
    fiery_mode = db_session.scalar(select(AuctionMode).where(AuctionMode.code == "fiery"))
    season_2025 = db_session.scalar(select(Season).where(Season.year == 2025))
    assert fiery_mode and season_2025
    pinned_rule = RuleProfile(
        season_id=season_2025.id,
        mode_id=fiery_mode.id,
        version=50,
        name="Pinned Rules v50",
        status="draft",
        is_simulation_preset=True,
        purse_cap_inr=1_200_000_000,
        min_squad_size=11,
        max_squad_size=12,
        max_overseas_players=1,
        playing_xi_size=11,
        max_overseas_in_xi=4,
        max_retentions=5,
        max_rtm_cards=1,
    )
    db_session.add(pinned_rule)
    db_session.flush()
    db_session.add(
        RetentionSlab(
            rule_profile_id=pinned_rule.id,
            slot_order=1,
            player_category="any",
            deduction_inr=180_000_000,
            min_priority=1,
        )
    )
    db_session.flush()
    pinned_rule.status = "published"
    db_session.commit()

    room = _create_room_for_mode(
        client, db_session, mode_code="fiery", rule_profile_id=str(pinned_rule.id)
    )
    room_id = room["id"]

    # Create a newer v51 published rule profile AFTER room creation — validation MUST remain pinned to v50!
    newer_rule = RuleProfile(
        season_id=season_2025.id,
        mode_id=fiery_mode.id,
        version=51,
        name="Newer Rules v51",
        status="published",
        is_simulation_preset=True,
        purse_cap_inr=1_200_000_000,
        min_squad_size=15,
        max_squad_size=25,
        max_overseas_players=8,
        playing_xi_size=11,
        max_overseas_in_xi=4,
        max_retentions=5,
        max_rtm_cards=1,
    )
    db_session.add(newer_rule)
    db_session.commit()

    # Retain 1 keeper for CSK, apply and release a second retention to test refund ledger accuracy
    keeper = players["P61 Retained Keeper"]
    released = players["P61 Released Batter"]
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/retentions",
            headers=_bid_headers("CSK"),
            json={
                "franchise_code": "CSK",
                "player_id": str(keeper.id),
                "slot_order": 1,
                "player_category": "capped",
            },
        ).status_code
        == 201
    )
    rel_res = client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        headers=_bid_headers("CSK"),
        json={
            "franchise_code": "CSK",
            "player_id": str(released.id),
            "slot_order": 2,
            "player_category": "capped",
            "custom_deduction_inr": 140_000_000,
        },
    )
    assert rel_res.status_code == 201
    assert (
        client.delete(
            f"/api/v1/simulation-rooms/{room_id}/retentions/{rel_res.json()['id']}",
            headers=_bid_headers("CSK"),
        ).status_code
        == 200
    )

    # Transition room to LIVE and generate lots (RTM overseas, Unverified, Unsold bowler)
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/transition",
        headers=CTRL_HEADERS,
        json={"target_state": "WAITING", "reason": "open"},
    )
    lots = client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        headers=CTRL_HEADERS,
        json={"include_mode_pool": True, "limit": 10},
    ).json()
    for target in ("READY", "LIVE"):
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            headers=CTRL_HEADERS,
            json={"target_state": target, "reason": target},
        )

    lot_by_player = {l["player"]["full_name"]: l for l in lots if l.get("player")}

    # Sell RTM overseas allrounder to CSK
    rtm_lot = lot_by_player["P61 RTM Overseas Allrounder"]
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{rtm_lot['id']}/open",
            headers=CTRL_HEADERS,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{rtm_lot['id']}/bids",
            headers=_bid_headers("CSK"),
            json={
                "franchise_code": "CSK",
                "bid_amount_inr": rtm_lot["base_price_inr"],
                "idempotency_key": "p61-buy-rtm",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{rtm_lot['id']}/finalize",
            headers=CTRL_HEADERS,
            json={"outcome": "SOLD", "reason": "sold to CSK"},
        ).status_code
        == 200
    )

    # Sell unverified prospect to CSK
    unv_lot = lot_by_player["P61 Unverified Prospect"]
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{unv_lot['id']}/open",
        headers=CTRL_HEADERS,
    )
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{unv_lot['id']}/bids",
        headers=_bid_headers("CSK"),
        json={
            "franchise_code": "CSK",
            "bid_amount_inr": unv_lot["base_price_inr"],
            "idempotency_key": "p61-buy-unv",
        },
    )
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{unv_lot['id']}/finalize",
        headers=CTRL_HEADERS,
        json={"outcome": "SOLD", "reason": "sold to CSK"},
    )

    # Close fast bowler as UNSOLD -> must NOT appear in any squad
    bowler_lot = lot_by_player["P61 Unsold Fast Bowler"]
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{bowler_lot['id']}/open",
        headers=CTRL_HEADERS,
    )
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{bowler_lot['id']}/finalize",
        headers=CTRL_HEADERS,
        json={"outcome": "UNSOLD", "reason": "unsold"},
    )

    # Verify full squad response for CSK
    sq_res = client.get(
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/squad",
        headers=_bid_headers("CSK"),
    )
    assert sq_res.status_code == 200, sq_res.text
    sq = sq_res.json()
    assert sq["total_matching"] == 3
    comp = sq["summary"]["composition"]
    assert comp["total_players"] == 3
    assert comp["retained_count"] == 1
    assert comp["rtm_purchased_count"] == 1
    assert comp["auction_purchased_count"] == 1
    assert comp["wicketkeepers"] == 1
    assert comp["all_rounders"] == 1
    assert comp["unknown_unclassified"] == 1
    assert comp["domestic_count"] == 1
    assert comp["overseas_count"] == 1
    assert comp["unverified_nationality_count"] == 1
    assert comp["unverified_role_count"] == 1

    by_name = {p["full_name"]: p for p in sq["players"]}
    assert "P61 Unsold Fast Bowler" not in by_name
    assert by_name["P61 Retained Keeper"]["acquisition_type"] == "retained"
    assert by_name["P61 Retained Keeper"]["historical_context"]["total_historical_appearances"] == 14
    assert by_name["P61 Unverified Prospect"]["role_display"] == "Role not verified"
    assert by_name["P61 Unverified Prospect"]["is_overseas"] is None
    assert by_name["P61 Unverified Prospect"]["attributes_verified"] is False
    # Historical RCB association remains completely distinct from CSK room ownership
    rtm_item = by_name["P61 RTM Overseas Allrounder"]
    assert rtm_item["simulation_franchise_code"] == "CSK"
    assert rtm_item["acquisition_type"] == "rtm_purchase"
    assert "RCB (2024)" in rtm_item["historical_context"]["historical_franchises"]
    assert rtm_item["historical_context"]["original_currency"] == "USD"

    # Search & filter queries
    assert (
        client.get(
            f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/squad?acquisition_type=retained",
            headers=_bid_headers("CSK"),
        ).json()["total_matching"]
        == 1
    )
    assert (
        client.get(
            f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/squad?acquisition_type=auction_purchased",
            headers=_bid_headers("CSK"),
        ).json()["total_matching"]
        == 2
    )
    assert (
        client.get(
            f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/squad?role=wicket_keeper",
            headers=_bid_headers("CSK"),
        ).json()["total_matching"]
        == 1
    )
    assert (
        client.get(
            f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/squad?nationality_filter=unverified",
            headers=_bid_headers("CSK"),
        ).json()["total_matching"]
        == 1
    )
    assert (
        client.get(
            f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/squad?search=Prospect",
            headers=_bid_headers("CSK"),
        ).json()["total_matching"]
        == 1
    )

    # Validation must use pinned v50 (NOT newer v51!) and report errors + missing-attribute warnings separately
    val = client.get(
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/squad/validate",
        headers=_bid_headers("CSK"),
    ).json()
    assert val["rule_profile_id"] == str(pinned_rule.id)
    assert val["rule_profile_version"] == 50
    assert val["min_squad_size"] == 11
    assert val["max_squad_size"] == 12
    assert val["max_overseas_players"] == 1
    assert val["valid"] is False
    assert any("below pinned min_squad_size (11)" in e for e in val["errors"])
    assert any("Nationality is missing" in w for w in val["warnings"])
    assert any("Player role is unverified" in w for w in val["warnings"])


# 5. Purse Reconciliation, Refunds & Decimal Precision + Transaction Player Resolution
def test_purse_summary_transactions_and_decimal_precision(
    client: TestClient, db_session: Session
) -> None:
    players = _seed_phase_6_1_data(db_session)
    fiery_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert fiery_rule is not None
    room = _create_room_for_mode(
        client, db_session, mode_code="fiery", rule_profile_id=str(fiery_rule.id)
    )
    room_id = room["id"]

    keeper = players["P61 Retained Keeper"]
    released = players["P61 Released Batter"]
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        headers=_bid_headers("CSK"),
        json={
            "franchise_code": "CSK",
            "player_id": str(keeper.id),
            "slot_order": 1,
            "player_category": "capped",
            "custom_deduction_inr": 180_000_000,
        },
    )
    r2 = client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        headers=_bid_headers("CSK"),
        json={
            "franchise_code": "CSK",
            "player_id": str(released.id),
            "slot_order": 2,
            "player_category": "capped",
            "custom_deduction_inr": 120_000_000,
        },
    ).json()
    client.delete(
        f"/api/v1/simulation-rooms/{room_id}/retentions/{r2['id']}",
        headers=_bid_headers("CSK"),
    )

    client.post(
        f"/api/v1/simulation-rooms/{room_id}/transition",
        headers=CTRL_HEADERS,
        json={"target_state": "WAITING", "reason": "open"},
    )
    lots = client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        headers=CTRL_HEADERS,
        json={"include_mode_pool": True, "limit": 5},
    ).json()
    for st in ("READY", "LIVE"):
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            headers=CTRL_HEADERS,
            json={"target_state": st, "reason": st},
        )
    bowler_lot = next(l for l in lots if l["player"]["full_name"] == "P61 Unsold Fast Bowler")
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{bowler_lot['id']}/open",
        headers=CTRL_HEADERS,
    )
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{bowler_lot['id']}/bids",
        headers=_bid_headers("CSK"),
        json={
            "franchise_code": "CSK",
            "bid_amount_inr": 15_000_000,
            "idempotency_key": "purse-buy-1",
        },
    )
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{bowler_lot['id']}/finalize",
        headers=CTRL_HEADERS,
        json={"outcome": "SOLD", "reason": "sold"},
    )

    tx_res = client.get(
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/purse/transactions",
        headers=_bid_headers("CSK"),
    )
    assert tx_res.status_code == 200, tx_res.text
    data = tx_res.json()
    purse = data["purse"]
    assert purse["initial_purse_inr"] == 1_200_000_000
    assert purse["retention_deductions_inr"] == 300_000_000
    assert purse["refunds_inr"] == 120_000_000
    assert purse["auction_spending_inr"] == 15_000_000
    assert purse["total_spent_inr"] == 195_000_000
    assert purse["remaining_purse_inr"] == 1_005_000_000
    assert purse["ledger_reconciled"] is True
    assert Decimal(str(purse["spending_percentage"])) == Decimal("16.25")

    txs = data["transactions"]
    assert len(txs) == 5
    tx_by_type = {t["entry_type"]: t for t in txs}
    assert tx_by_type["RETENTION_RELEASE_REFUND"]["player_name"] == "P61 Released Batter"
    assert tx_by_type["AUCTION_PURCHASE"]["player_name"] == "P61 Unsold Fast Bowler"


# 6. Duplicate Ownership Detection, Vintage Mode Support, Strict Authorization & Concurrency
def test_duplicate_ownership_vintage_mode_authorization_and_concurrency(
    client: TestClient, db_session: Session, test_engine
) -> None:
    players = _seed_phase_6_1_data(db_session)
    vintage_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Vintage Mode Simulation Preset v1")
    )
    assert vintage_rule is not None

    room = _create_room_for_mode(
        client,
        db_session,
        mode_code="vintage",
        rule_profile_id=str(vintage_rule.id),
        is_private=True,
    )
    room_id = room["id"]
    rid_uuid = uuid.UUID(room_id)
    v_legend = players["P61 Vintage Legend"]

    # Retain V_Legend for CSK
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/retentions",
            headers=_bid_headers("CSK"),
            json={
                "franchise_code": "CSK",
                "player_id": str(v_legend.id),
                "slot_order": 1,
                "player_category": "capped",
            },
        ).status_code
        == 201
    )

    # Authorization policy checks across all 5 endpoints + authorize_room_member_read
    for path in (
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/squad",
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/squad/summary",
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/squad/validate",
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/purse",
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/purse/transactions",
    ):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=_bid_headers("MI")).status_code == 403
        assert client.get(path, headers=jwt_headers("outsider-user")).status_code == 403
        assert client.get(path, headers=_bid_headers("CSK")).status_code == 200
        assert client.get(path, headers=CTRL_HEADERS).status_code == 200

    # authorize_room_member_read allows MI/CSK/controller, rejects outsider/unauth
    assert authorize_room_member_read(
        db_session, room_id=rid_uuid, current_user=AuthenticatedUser(user_id="franchise:MI")
    ).id == rid_uuid
    try:
        authorize_room_member_read(
            db_session, room_id=rid_uuid, current_user=AuthenticatedUser(user_id="outsider")
        )
        raise AssertionError("Expected RuleForbiddenError for outsider")
    except RuleForbiddenError:
        pass
    try:
        authorize_room_member_read(db_session, room_id=rid_uuid, current_user=None)
        raise AssertionError("Expected RuleUnauthorizedError for None user")
    except RuleUnauthorizedError:
        pass

    # Inject corrupted duplicate SOLD lot for the retained V_Legend on CSK -> validator catches duplicate!
    csk = db_session.scalar(select(Franchise).where(Franchise.code == "CSK"))
    assert csk is not None
    db_session.add(
        SimulationAuctionLot(
            room_config_id=rid_uuid,
            player_id=v_legend.id,
            pool_origin="historical_mode_pool",
            is_overseas=False,
            player_role="batter",
            sequence_number=99,
            base_price_inr=20_000_000,
            lot_status="SOLD",
            sold_price_inr=20_000_000,
            winning_franchise_id=csk.id,
        )
    )
    db_session.commit()

    val_dup = client.get(
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/squad/validate",
        headers=CTRL_HEADERS,
    ).json()
    assert val_dup["valid"] is False
    assert str(v_legend.id) in val_dup["duplicate_player_ids"]
    assert any("Duplicate" in e for e in val_dup["errors"])

    # Concurrent read consistency check using separate PostgreSQL sessions
    SessionFactory = sessionmaker(bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False)

    def _concurrent_reconcile(_: int) -> bool:
        with SessionFactory() as s:
            _, _, ok = reconcile_franchise_purse(s, room_id=rid_uuid, franchise_code="CSK")
            return ok

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(pool.map(_concurrent_reconcile, range(6)))
