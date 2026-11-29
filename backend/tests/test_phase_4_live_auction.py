from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import uuid

from alembic import command
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.db.seed import seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.models import (
    AuctionPlayerEntry,
    FranchisePurseLedger,
    Player,
    RuleProfile,
    Season,
    SimulationAuctionLot,
    SimulationFranchiseState,
)
from app.services import (
    RuleConflictError,
    RuleEngineError,
    finalize_auction_lot,
    open_auction_lot,
    place_bid,
    process_lot_timeout,
    reconcile_franchise_purse,
    transition_room_state,
)
from tests.conftest import build_alembic_config, jwt_headers

CTRL_HEADERS = jwt_headers("host-controller")


def _bid_headers(franchise_code: str) -> dict[str, str]:
    return jwt_headers(f"franchise:{franchise_code}")


def _seed_sample_fiery_and_vintage_pool(db_session: Session) -> dict[str, Player]:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Phase 4 Live Fixture",
        license_information="MIT",
        reliability_status="VERIFIED",
    )
    service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "Fiery Retained Icon",
                "nationality_code": "IN",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "CSK",
                "final_price_inr": 150_000_000,
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "Fiery Pace Ace",
                "nationality_code": "AU",
                "player_category": "bowler",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "MI",
                "final_price_inr": 80_000_000,
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "Fiery Allrounder",
                "nationality_code": "IN",
                "player_category": "all_rounder",
                "base_price_inr": 10_000_000,
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2015",
                "event_name": "2015 Auction",
                "full_name": "Vintage Exclusive Bat",
                "nationality_code": "IN",
                "player_category": "batter",
                "base_price_inr": 10_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "RR",
                "final_price_inr": 30_000_000,
                "source_status": "VERIFIED",
            },
        ],
        source,
        "p4_fixture.json",
    )
    names = ["Fiery Retained Icon", "Fiery Pace Ace", "Fiery Allrounder", "Vintage Exclusive Bat"]
    return {
        name: db_session.scalar(select(Player).where(Player.full_name == name))  # type: ignore[misc]
        for name in names
    }


def test_phase_4_state_machine_rule_lock_and_provisional_guardrails(
    client: TestClient,
    db_session: Session,
) -> None:
    players = _seed_sample_fiery_and_vintage_pool(db_session)
    fiery_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    prov_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "IPL 2027 Provisional Placeholder v1")
    )
    assert fiery_rule and prov_rule

    # 1. Provisional rule profile cannot leave DRAFT unless allow_provisional_rules=true.
    prov_room = client.post(
        "/api/v1/simulation-rooms",
        headers=CTRL_HEADERS,
        json={
            "room_code": "PROV-BLOCKED",
            "name": "Prov Room",
            "mode_code": "fiery",
            "rule_profile_id": str(prov_rule.id),
            "allow_provisional_rules": False,
        },
    ).json()
    assert prov_room["status"] == "DRAFT"
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{prov_room['id']}/transition",
            headers=CTRL_HEADERS,
            json={"target_state": "WAITING", "reason": "Test block"},
        ).status_code
        == 409
    )

    # 2. Create room with Fiery Preset v1 and verify unauthorized controller actions return 403.
    room = client.post(
        "/api/v1/simulation-rooms",
        headers=CTRL_HEADERS,
        json={
            "room_code": "SM-ROOM-01",
            "name": "State Machine Room",
            "mode_code": "fiery",
            "rule_profile_id": str(fiery_rule.id),
        },
    ).json()
    room_id = room["id"]

    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            headers=jwt_headers("outsider"),
            json={"target_state": "WAITING", "reason": "Unauthorized"},
        ).status_code
        == 403
    )

    # Cannot jump DRAFT -> LIVE or READY without lots & WAITING step.
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            headers=CTRL_HEADERS,
            json={"target_state": "LIVE", "reason": "Skip ahead"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            headers=CTRL_HEADERS,
            json={"target_state": "WAITING", "reason": "Lobby open"},
        ).status_code
        == 200
    )
    # WAITING -> READY without lots fails (409).
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            headers=CTRL_HEADERS,
            json={"target_state": "READY", "reason": "No lots yet"},
        ).status_code
        == 409
    )

    # Generate lots -> locks retentions; further retention additions rejected (409).
    gen_res = client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        headers=CTRL_HEADERS,
        json={"include_mode_pool": True},
    )
    assert gen_res.status_code == 201
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/retentions",
            headers=CTRL_HEADERS,
            json={
                "franchise_code": "CSK",
                "player_id": str(players["Fiery Retained Icon"].id),
                "slot_order": 1,
                "player_category": "capped",
            },
        ).status_code
        == 409
    )

    ready_res = client.post(
        f"/api/v1/simulation-rooms/{room_id}/transition",
        headers=CTRL_HEADERS,
        json={"target_state": "READY", "reason": "All checks pass"},
    )
    assert ready_res.status_code == 200
    assert ready_res.json()["rule_locked_at"] is not None
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            headers=CTRL_HEADERS,
            json={"target_state": "LIVE", "reason": "Go live"},
        ).status_code
        == 200
    )

    # Cancel transitions to terminal state CANCELLED and blocks any further transitions.
    cancel_res = client.post(
        f"/api/v1/simulation-rooms/{room_id}/transition",
        headers=CTRL_HEADERS,
        json={"target_state": "CANCELLED", "reason": "Aborted cleanly"},
    )
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "CANCELLED"
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            headers=CTRL_HEADERS,
            json={"target_state": "LIVE", "reason": "Cannot resume cancelled"},
        ).status_code
        == 409
    )
    events = client.get(f"/api/v1/simulation-rooms/{room_id}/events").json()
    assert len(events) >= 5
    assert events[-1]["to_state"] == "CANCELLED"
    assert events[-1]["reason"] == "Aborted cleanly"


def test_phase_4_lot_generation_retention_exclusion_custom_pool_and_duplicates(
    client: TestClient,
    db_session: Session,
) -> None:
    players = _seed_sample_fiery_and_vintage_pool(db_session)
    fiery_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert fiery_rule is not None

    custom_player = Player(
        full_name="Explicit Custom Pool Star",
        display_name="E. Custom",
        nationality_code="IN",
    )
    db_session.add(custom_player)
    db_session.commit()

    room = client.post(
        "/api/v1/simulation-rooms",
        headers=CTRL_HEADERS,
        json={
            "room_code": "LOT-GEN-01",
            "name": "Lot Gen Room",
            "mode_code": "fiery",
            "rule_profile_id": str(fiery_rule.id),
        },
    ).json()
    room_id = room["id"]

    # Retain Fiery Retained Icon -> must NOT appear in generated lots.
    ret_res = client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        headers=CTRL_HEADERS,
        json={
            "franchise_code": "CSK",
            "player_id": str(players["Fiery Retained Icon"].id),
            "slot_order": 1,
            "player_category": "capped",
            "is_overseas": False,
        },
    )
    assert ret_res.status_code == 201

    # Explicitly adding retained player to custom_players fails (409).
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/generate-lots",
            headers=CTRL_HEADERS,
            json={
                "include_mode_pool": False,
                "custom_players": [{"player_id": str(players["Fiery Retained Icon"].id)}],
            },
        ).status_code
        == 409
    )

    # Explicitly requesting Vintage player in Fiery historical pool fails (422).
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/generate-lots",
            headers=CTRL_HEADERS,
            json={
                "include_mode_pool": True,
                "player_ids": [str(players["Vintage Exclusive Bat"].id)],
            },
        ).status_code
        == 422
    )

    # Generate valid Fiery lots + explicit custom simulation pool player.
    gen = client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        headers=CTRL_HEADERS,
        json={
            "include_mode_pool": True,
            "custom_players": [
                {
                    "player_id": str(custom_player.id),
                    "base_price_inr": 15_000_000,
                    "is_overseas": False,
                    "player_role": "batter",
                }
            ],
        },
    )
    assert gen.status_code == 201
    gen_items = gen.json()
    lot_pids = {item["player_id"] for item in gen_items}
    assert str(players["Fiery Retained Icon"].id) not in lot_pids
    assert str(players["Vintage Exclusive Bat"].id) not in lot_pids
    assert lot_pids == {
        str(custom_player.id),
        str(players["Fiery Pace Ace"].id),
        str(players["Fiery Allrounder"].id),
    }

    # DB unique constraint prevents duplicate player lots in same room.
    with pytest.raises(Exception):
        with db_session.begin_nested():
            db_session.add(
                SimulationAuctionLot(
                    room_config_id=uuid.UUID(room_id),
                    player_id=players["Fiery Pace Ace"].id,
                    sequence_number=99,
                    base_price_inr=20_000_000,
                )
            )
            db_session.flush()

    # Historical auction_player_entries were never touched.
    assert len(db_session.scalars(select(AuctionPlayerEntry)).all()) == 4


def test_phase_4_bidding_increments_idempotency_and_sold_unsold_ledger(
    client: TestClient,
    db_session: Session,
) -> None:
    players = _seed_sample_fiery_and_vintage_pool(db_session)
    fiery_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert fiery_rule is not None

    # Invalid increment schedule (decreasing tiers) must fail 422.
    assert (
        client.post(
            "/api/v1/simulation-rooms",
            headers=CTRL_HEADERS,
            json={
                "room_code": "BAD-INC",
                "name": "Bad Inc",
                "mode_code": "fiery",
                "rule_profile_id": str(fiery_rule.id),
                "bid_increment_config": {
                    "tiers": [
                        {"up_to_inr": 50_000_000, "increment_inr": 2_000_000},
                        {"up_to_inr": 10_000_000, "increment_inr": 1_000_000},
                    ]
                },
            },
        ).status_code
        == 422
    )

    custom_inc = {
        "schedule_origin": "custom_test_schedule",
        "tiers": [
            {"up_to_inr": 30_000_000, "increment_inr": 5_000_000},
            {"up_to_inr": None, "increment_inr": 10_000_000},
        ],
    }
    room = client.post(
        "/api/v1/simulation-rooms",
        headers=CTRL_HEADERS,
        json={
            "room_code": "BID-ROOM-01",
            "name": "Bidding Room",
            "mode_code": "fiery",
            "rule_profile_id": str(fiery_rule.id),
            "timer_duration_seconds": 30,
            "bid_reset_seconds": 10,
            "bid_increment_config": custom_inc,
        },
    ).json()
    room_id = room["id"]

    client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        headers=CTRL_HEADERS,
        json={"include_mode_pool": True},
    )
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/transition",
        headers=CTRL_HEADERS,
        json={"target_state": "WAITING", "reason": "Wait"},
    )
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/transition",
        headers=CTRL_HEADERS,
        json={"target_state": "READY", "reason": "Ready"},
    )
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/transition",
        headers=CTRL_HEADERS,
        json={"target_state": "LIVE", "reason": "Live"},
    )

    lot1 = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/open-next",
        headers=CTRL_HEADERS,
    ).json()
    lot1_id = lot1["id"]

    # Unauthorized participant cannot bid (403).
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/bids",
            headers=jwt_headers("rogue-user"),
            json={"franchise_code": "CSK", "bid_amount_inr": 20_000_000, "idempotency_key": "unauth-1"},
        ).status_code
        == 403
    )

    # Below base_price_inr rejected (422), purse/bid untouched.
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/bids",
            headers=_bid_headers("CSK"),
            json={"franchise_code": "CSK", "bid_amount_inr": 5_000_000, "idempotency_key": "low-1"},
        ).status_code
        == 422
    )

    # Opening accepted bid at base price (1 Cr for Fiery Allrounder / 2 Cr for Fiery Pace Ace).
    open_bp = lot1["base_price_inr"]
    bid_1 = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/bids",
        headers=_bid_headers("CSK"),
        json={"franchise_code": "CSK", "bid_amount_inr": open_bp, "idempotency_key": "bid-k1"},
    )
    assert bid_1.status_code == 201
    # Duplicate idempotency_key returns same accepted bid without incrementing bid_count.
    bid_1_dup = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/bids",
        headers=_bid_headers("CSK"),
        json={"franchise_code": "CSK", "bid_amount_inr": open_bp, "idempotency_key": "bid-k1"},
    )
    assert bid_1_dup.status_code == 201
    assert bid_1_dup.json()["id"] == bid_1.json()["id"]

    # Self-outbid fails (409).
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/bids",
            headers=_bid_headers("CSK"),
            json={"franchise_code": "CSK", "bid_amount_inr": open_bp + 5_000_000, "idempotency_key": "self-1"},
        ).status_code
        == 409
    )

    # Increment below 5_000_000 fails (422); over remaining purse fails (422).
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/bids",
            headers=_bid_headers("MI"),
            json={"franchise_code": "MI", "bid_amount_inr": open_bp + 1_000_000, "idempotency_key": "bad-inc-1"},
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/bids",
            headers=_bid_headers("MI"),
            json={"franchise_code": "MI", "bid_amount_inr": 2_000_000_000, "idempotency_key": "over-purse-1"},
        ).status_code
        == 422
    )

    # Valid increment bid by MI succeeds.
    winning_bid_inr = open_bp + 5_000_000
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/bids",
            headers=_bid_headers("MI"),
            json={"franchise_code": "MI", "bid_amount_inr": winning_bid_inr, "idempotency_key": "bid-mi-1"},
        ).status_code
        == 201
    )

    # Bid history captured both ACCEPTED and REJECTED attempts.
    bid_hist = client.get(f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/bids").json()
    assert any(b["bid_status"] == "REJECTED" for b in bid_hist)
    assert [b["sequence_in_lot"] for b in bid_hist if b["bid_status"] == "ACCEPTED"] == [1, 2]

    # Finalize lot 1 SOLD -> deducts purse & writes AUCTION_PURCHASE ledger entry cleanly.
    sold_res = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/finalize",
        headers=CTRL_HEADERS,
        json={"outcome": "SOLD", "reason": "Hammer down"},
    )
    assert sold_res.status_code == 200
    assert sold_res.json()["lot_status"] == "SOLD"
    assert sold_res.json()["sold_price_inr"] == winning_bid_inr
    assert sold_res.json()["winning_franchise"]["code"] == "MI"

    # Re-finalizing or bidding on SOLD lot fails (409).
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/finalize",
            headers=CTRL_HEADERS,
            json={"outcome": "SOLD", "reason": "Double finalize"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot1_id}/bids",
            headers=_bid_headers("CSK"),
            json={"franchise_code": "CSK", "bid_amount_inr": winning_bid_inr + 10_000_000, "idempotency_key": "late-bid"},
        ).status_code
        == 409
    )

    # DB unique partial index prevents duplicate AUCTION_PURCHASE entries per lot.
    mi_ledger = client.get(f"/api/v1/simulation-rooms/{room_id}/franchises/MI/ledger").json()
    assert [e["entry_type"] for e in mi_ledger] == ["INITIAL_PURSE_CREDIT", "AUCTION_PURCHASE"]
    with pytest.raises(Exception):
        with db_session.begin_nested():
            db_session.execute(
                text(
                    "INSERT INTO franchise_purse_ledger "
                    "(id, room_config_id, franchise_state_id, entry_type, amount_inr, balance_after_inr, reference_id, description, idempotency_key) "
                    "VALUES (:id, :rid, :fsid, 'AUCTION_PURCHASE', -100, 100, :ref, 'dup', :ikey)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "rid": room_id,
                    "fsid": mi_ledger[-1]["franchise_state_id"],
                    "ref": lot1_id,
                    "ikey": f"dup-buy-{uuid.uuid4()}",
                },
            )

    # Open lot 2 and finalize UNSOLD without any purse deduction.
    lot2 = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/open-next",
        headers=CTRL_HEADERS,
    ).json()
    unsold_res = client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot2['id']}/finalize",
        headers=CTRL_HEADERS,
        json={"outcome": "UNSOLD", "reason": "No bidders"},
    )
    assert unsold_res.status_code == 200
    assert unsold_res.json()["lot_status"] == "UNSOLD"

    summary = client.get(f"/api/v1/simulation-rooms/{room_id}/franchises/summary").json()
    assert summary["all_ledgers_reconciled"] is True
    mi_sum = next(f for f in summary["franchises"] if f["franchise"]["code"] == "MI")
    assert mi_sum["remaining_purse_inr"] == 1_200_000_000 - winning_bid_inr
    assert mi_sum["squad_size"] == 1


def test_phase_4_timer_pause_resume_restart_persistence_and_timeout(
    client: TestClient,
    db_session: Session,
    test_engine,
) -> None:
    _seed_sample_fiery_and_vintage_pool(db_session)
    fiery_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert fiery_rule is not None

    room = client.post(
        "/api/v1/simulation-rooms",
        headers=CTRL_HEADERS,
        json={
            "room_code": "TIMER-ROOM-01",
            "name": "Timer Room",
            "mode_code": "fiery",
            "rule_profile_id": str(fiery_rule.id),
            "timer_duration_seconds": 30,
            "bid_reset_seconds": 12,
        },
    ).json()
    room_id = uuid.UUID(room["id"])

    client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        headers=CTRL_HEADERS,
        json={"include_mode_pool": True},
    )
    db_session.close()

    SessionLocal = sessionmaker(bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False)
    t0 = datetime(2026, 11, 26, 12, 0, 0, tzinfo=timezone.utc)

    with SessionLocal() as s:
        transition_room_state(
            s, room_id=room_id, target_state="WAITING", actor_id="host-controller", actor_role="controller", reason="w", now_override=t0
        )
        transition_room_state(
            s, room_id=room_id, target_state="READY", actor_id="host-controller", actor_role="controller", reason="r", now_override=t0
        )
        transition_room_state(
            s, room_id=room_id, target_state="LIVE", actor_id="host-controller", actor_role="controller", reason="l", now_override=t0
        )
        lot = open_auction_lot(
            s, room_id=room_id, actor_id="host-controller", actor_role="controller", now_override=t0
        )
        assert lot.timer_deadline_at == t0 + timedelta(seconds=30)
        lot_id = lot.id

    # Bid at t0+25s extends timer from +30s to +37s (t0+25+12), invalid bid at t0+26s keeps +37s.
    with SessionLocal() as s:
        place_bid(
            s,
            room_id=room_id,
            lot_id=lot_id,
            franchise_code="CSK",
            bid_amount_inr=20_000_000,
            actor_id="franchise:CSK",
            actor_role="participant",
            idempotency_key="t-bid-1",
            now_override=t0 + timedelta(seconds=25),
        )
        lot_after = s.scalar(select(SimulationAuctionLot).where(SimulationAuctionLot.id == lot_id))
        assert lot_after and lot_after.timer_deadline_at == t0 + timedelta(seconds=37)

        with pytest.raises(RuleEngineError):
            place_bid(
                s,
                room_id=room_id,
                lot_id=lot_id,
                franchise_code="MI",
                bid_amount_inr=20_000_000,  # too low after CSK already bid 20M
                actor_id="franchise:MI",
                actor_role="participant",
                idempotency_key="t-bid-bad",
                now_override=t0 + timedelta(seconds=26),
            )
        lot_unchanged = s.scalar(select(SimulationAuctionLot).where(SimulationAuctionLot.id == lot_id))
        assert lot_unchanged and lot_unchanged.timer_deadline_at == t0 + timedelta(seconds=37)

    # Pause at t0+27s -> freezes 10_000 ms remaining; simulated restart 2 minutes later preserves 10s!
    with SessionLocal() as s:
        transition_room_state(
            s,
            room_id=room_id,
            target_state="PAUSED",
            actor_id="host-controller",
            actor_role="controller",
            reason="Technical break",
            now_override=t0 + timedelta(seconds=27),
        )
        paused_lot = s.scalar(select(SimulationAuctionLot).where(SimulationAuctionLot.id == lot_id))
        assert paused_lot and paused_lot.lot_status == "PAUSED"
        assert paused_lot.paused_remaining_ms == 10_000
        assert paused_lot.timer_deadline_at is None

    t_restart = t0 + timedelta(minutes=5)
    with SessionLocal() as s:
        transition_room_state(
            s,
            room_id=room_id,
            target_state="LIVE",
            actor_id="host-controller",
            actor_role="controller",
            reason="Resume after restart",
            now_override=t_restart,
        )
        resumed = s.scalar(select(SimulationAuctionLot).where(SimulationAuctionLot.id == lot_id))
        assert resumed and resumed.lot_status == "OPEN"
        assert resumed.timer_deadline_at == t_restart + timedelta(milliseconds=10_000)

        # Processing timeout early fails; processing at deadline transitions to SOLD!
        with pytest.raises(RuleConflictError):
            process_lot_timeout(
                s,
                room_id=room_id,
                lot_id=lot_id,
                actor_id="host-controller",
                actor_role="controller",
                now_override=t_restart + timedelta(seconds=5),
            )
        timed_out = process_lot_timeout(
            s,
            room_id=room_id,
            lot_id=lot_id,
            actor_id="host-controller",
            actor_role="controller",
            now_override=t_restart + timedelta(seconds=10),
        )
        assert timed_out.lot_status == "SOLD"
        assert timed_out.sold_price_inr == 20_000_000


def test_phase_4_concurrent_bids_idempotency_and_rollback(
    client: TestClient,
    db_session: Session,
    test_engine,
) -> None:
    _seed_sample_fiery_and_vintage_pool(db_session)
    fiery_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert fiery_rule is not None

    room = client.post(
        "/api/v1/simulation-rooms",
        headers=CTRL_HEADERS,
        json={
            "room_code": "CONC-BID-01",
            "name": "Concurrent Bid Room",
            "mode_code": "fiery",
            "rule_profile_id": str(fiery_rule.id),
        },
    ).json()
    room_id = uuid.UUID(room["id"])

    client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        headers=CTRL_HEADERS,
        json={"include_mode_pool": True},
    )
    db_session.close()

    SessionLocal = sessionmaker(bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False)
    with SessionLocal() as s:
        transition_room_state(
            s, room_id=room_id, target_state="WAITING", actor_id="host-controller", actor_role="controller", reason="w"
        )
        transition_room_state(
            s, room_id=room_id, target_state="READY", actor_id="host-controller", actor_role="controller", reason="r"
        )
        transition_room_state(
            s, room_id=room_id, target_state="LIVE", actor_id="host-controller", actor_role="controller", reason="l"
        )
        lot = open_auction_lot(s, room_id=room_id, actor_id="host-controller", actor_role="controller")
        lot_id = lot.id
        opening_bid = lot.base_price_inr

    # 1. Two franchises concurrently submit identical opening amount -> exactly 1 ACCEPTED, 1 REJECTED.
    def _bid_worker(fc: str, amt: int, key: str):
        with SessionLocal() as s:
            try:
                b = place_bid(
                    s,
                    room_id=room_id,
                    lot_id=lot_id,
                    franchise_code=fc,
                    bid_amount_inr=amt,
                    actor_id=f"franchise:{fc}",
                    actor_role="participant",
                    idempotency_key=key,
                )
                return ("accepted", str(b.id))
            except (RuleEngineError, RuleConflictError) as exc:
                return ("rejected", str(exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(
            pool.map(
                lambda args: _bid_worker(*args),
                [("CSK", opening_bid, "conc-open-csk"), ("MI", opening_bid, "conc-open-mi")],
            )
        )
    assert sum(1 for o in outcomes if o[0] == "accepted") == 1
    assert sum(1 for o in outcomes if o[0] == "rejected") == 1

    # 2. Same idempotency_key from RCB concurrently returns identical accepted bid ID.
    next_bid = opening_bid + 5_000_000
    with ThreadPoolExecutor(max_workers=2) as pool:
        dup_outcomes = list(
            pool.map(
                lambda _: _bid_worker("RCB", next_bid, "rcb-dup-conc-key"),
                [0, 1],
            )
        )
    assert all(o[0] == "accepted" for o in dup_outcomes)
    assert dup_outcomes[0][1] == dup_outcomes[1][1]

    # 3. Simulate constraint failure during SOLD finalization -> full rollback leaves lot OPEN & purse untouched.
    with SessionLocal() as s:
        # Exhaust RCB remaining purse artificially only in DB? Instead simulate max_squad_size=0 via direct state check
        rcb_state = s.scalar(
            select(SimulationFranchiseState).where(
                SimulationFranchiseState.room_config_id == room_id,
                SimulationFranchiseState.franchise_id == s.scalar(
                    select(SimulationAuctionLot.current_highest_franchise_id).where(
                        SimulationAuctionLot.id == lot_id
                    )
                ),
            )
        )
        assert rcb_state is not None
        rcb_state.squad_size = 25
        s.commit()

        with pytest.raises(RuleEngineError):
            finalize_auction_lot(
                s,
                room_id=room_id,
                lot_id=lot_id,
                outcome="SOLD",
                actor_id="host-controller",
                actor_role="controller",
                reason="Squad cap reached -> must rollback",
            )
        s.rollback()

        # Verify lot stayed OPEN, no AUCTION_PURCHASE written, RCB purse remained untouched.
        lot_check = s.scalar(select(SimulationAuctionLot).where(SimulationAuctionLot.id == lot_id))
        assert lot_check and lot_check.lot_status == "OPEN"
        _, _, ok = reconcile_franchise_purse(s, room_id=room_id, franchise_code="RCB")
        assert ok is True


def test_phase_4_migration_downgrade_and_upgrade(test_database_url: str) -> None:
    cfg = build_alembic_config(test_database_url)
    command.downgrade(cfg, "4a28ee5fca56")
    eng = create_engine(test_database_url)
    try:
        tables_before = set(inspect(eng).get_table_names())
        assert "simulation_auction_lots" not in tables_before
        assert "simulation_bids" not in tables_before
        assert "simulation_room_events" not in tables_before
    finally:
        eng.dispose()

    command.upgrade(cfg, "head")
    eng = create_engine(test_database_url)
    try:
        tables_after = set(inspect(eng).get_table_names())
        assert {
            "simulation_auction_lots",
            "simulation_bids",
            "simulation_room_events",
        }.issubset(tables_after)
    finally:
        eng.dispose()
