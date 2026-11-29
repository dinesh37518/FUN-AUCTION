import uuid

from alembic import command
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

from app.db.seed import seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.models import AuctionPlayerEntry, FranchisePurseLedger, Player, RuleProfile, Season
from tests.conftest import build_alembic_config, make_test_jwt

AUTH_CTRL = {
    "Authorization": f"Bearer {make_test_jwt('host-controller', extra_claims={'app_metadata': {'role': 'controller'}} )}"
}


def test_rule_presets_and_2027_provisional_guardrails(
    client: TestClient,
    db_session: Session,
) -> None:
    summary = seed_initial_data(db_session)
    assert summary.rule_profiles_total == 3

    rules_resp = client.get("/api/v1/rules")
    assert rules_resp.status_code == 200
    assert rules_resp.json()["total"] == 3

    season_2025 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2025"))
    season_2027 = db_session.scalar(
        select(Season).where(Season.edition_code == "ipl_2027_provisional")
    )
    assert season_2025 and season_2027

    # 2027 provisional rule must remain provisional/UNVERIFIED.
    s27_rules = client.get(f"/api/v1/rules/{season_2027.id}").json()
    assert len(s27_rules["rule_profiles"]) == 1
    assert s27_rules["rule_profiles"][0]["status"] == "provisional"
    assert s27_rules["rule_profiles"][0]["source_status"] == "UNVERIFIED"

    # Attempt to publish 2027 provisional rule as verified must fail (422).
    bad_2027 = client.post(
        "/api/v1/rules",
        headers=AUTH_CTRL,
        json={
            "season_id": str(season_2027.id),
            "mode_code": "fiery",
            "name": "Fake Official 2027",
            "purse_cap_inr": 1_200_000_000,
            "status": "published",
            "source_status": "VERIFIED",
        },
    )
    assert bad_2027.status_code == 422

    # Invalid squad/overseas/XI/slab configurations must fail (422).
    invalid_squad = client.post(
        "/api/v1/rules",
        headers=AUTH_CTRL,
        json={
            "season_id": str(season_2025.id),
            "mode_code": "fiery",
            "name": "Invalid Squad Bounds",
            "purse_cap_inr": 1_000_000_000,
            "min_squad_size": 26,
            "max_squad_size": 25,
            "status": "draft",
            "source_status": "UNVERIFIED",
        },
    )
    assert invalid_squad.status_code == 422

    exceeds_purse = client.post(
        "/api/v1/rules",
        headers=AUTH_CTRL,
        json={
            "season_id": str(season_2025.id),
            "mode_code": "fiery",
            "name": "Slabs Exceed Purse",
            "purse_cap_inr": 100_000_000,
            "max_retentions": 2,
            "slabs": [
                {"slot_order": 1, "player_category": "any", "deduction_inr": 60_000_000},
                {"slot_order": 2, "player_category": "any", "deduction_inr": 60_000_000},
            ],
        },
    )
    assert exceeds_purse.status_code == 422

    # Valid custom v2 creation increments version cleanly.
    v2 = client.post(
        "/api/v1/rules",
        headers=AUTH_CTRL,
        json={
            "season_id": str(season_2025.id),
            "mode_code": "fiery",
            "name": "Fiery Custom v2",
            "purse_cap_inr": 1_000_000_000,
            "min_squad_size": 18,
            "max_squad_size": 25,
            "max_overseas_players": 8,
            "playing_xi_size": 11,
            "max_overseas_in_xi": 4,
            "max_retentions": 3,
            "max_rtm_cards": 1,
            "rtm_enabled": True,
            "status": "published",
            "source_status": "PARTIALLY_VERIFIED",
            "slabs": [
                {"slot_order": 1, "player_category": "any", "deduction_inr": 150_000_000},
                {"slot_order": 2, "player_category": "any", "deduction_inr": 110_000_000},
                {"slot_order": 3, "player_category": "any", "deduction_inr": 70_000_000},
            ],
        },
    )
    assert v2.status_code == 201
    assert v2.json()["version"] == 2


def test_retention_deductions_immutable_ledger_eligibility_and_xi_validation(
    client: TestClient,
    db_session: Session,
) -> None:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Phase 3 Eligibility Fixture",
        license_information="MIT",
        reliability_status="VERIFIED",
    )
    service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "Fiery Retained Star",
                "auction_status": "SOLD",
                "winning_franchise_code": "CSK",
                "final_price_inr": 120_000_000,
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "Fiery Eligible Overseas",
                "auction_status": "UNSOLD",
                "base_price_inr": 20_000_000,
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2015",
                "event_name": "2015 Auction",
                "full_name": "Vintage Only Player",
                "auction_status": "SOLD",
                "winning_franchise_code": "CSK",
                "final_price_inr": 50_000_000,
                "source_status": "VERIFIED",
            },
        ],
        source,
        "p3_fixture.json",
    )

    fiery_star = db_session.scalar(select(Player).where(Player.full_name == "Fiery Retained Star"))
    fiery_os = db_session.scalar(select(Player).where(Player.full_name == "Fiery Eligible Overseas"))
    vintage_only = db_session.scalar(select(Player).where(Player.full_name == "Vintage Only Player"))
    assert fiery_star and fiery_os and vintage_only

    fiery_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert fiery_rule is not None

    # Create room selecting Fiery Preset v1 (₹120 Cr purse).
    room_res = client.post(
        "/api/v1/simulation-rooms",
        headers=AUTH_CTRL,
        json={
            "room_code": "ROOM-P3-01",
            "name": "Phase 3 Room",
            "mode_code": "fiery",
            "rule_profile_id": str(fiery_rule.id),
        },
    )
    assert room_res.status_code == 201
    room = room_res.json()
    room_id = room["id"]
    assert len(room["franchise_states"]) == 10

    # Apply capped slot 1 retention (₹18 Cr deduction) for CSK with idempotency key.
    ret_1 = client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        headers=AUTH_CTRL,
        json={
            "franchise_code": "CSK",
            "player_id": str(fiery_star.id),
            "slot_order": 1,
            "player_category": "capped",
            "is_overseas": False,
            "idempotency_key": "ret-csk-slot1",
        },
    )
    assert ret_1.status_code == 201
    assert ret_1.json()["deduction_inr"] == 180_000_000
    retention_id = ret_1.json()["id"]

    # Repeating with same idempotency_key returns existing choice without double deduction.
    ret_1_dup = client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        headers=AUTH_CTRL,
        json={
            "franchise_code": "CSK",
            "player_id": str(fiery_star.id),
            "slot_order": 1,
            "player_category": "capped",
            "idempotency_key": "ret-csk-slot1",
        },
    )
    assert ret_1_dup.status_code == 201
    assert ret_1_dup.json()["id"] == retention_id

    # Deduction exceeding remaining purse must fail (422).
    over_budget = client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        headers=AUTH_CTRL,
        json={
            "franchise_code": "CSK",
            "player_id": str(fiery_os.id),
            "slot_order": 2,
            "player_category": "uncapped",
            "custom_deduction_inr": 2_000_000_000,
        },
    )
    assert over_budget.status_code == 422

    # Check immutable ledger balance & PostgreSQL immutability trigger.
    ledger_res = client.get(f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/ledger")
    assert ledger_res.status_code == 200
    ledger = ledger_res.json()
    assert [e["entry_type"] for e in ledger] == ["INITIAL_PURSE_CREDIT", "RETENTION_DEDUCTION"]
    assert ledger[-1]["balance_after_inr"] == 1_020_000_000  # 120 Cr - 18 Cr = 102 Cr

    with pytest.raises(Exception):
        with db_session.begin_nested():
            db_session.execute(
                text("UPDATE franchise_purse_ledger SET amount_inr = 0 WHERE id = :lid"),
                {"lid": ledger[-1]["id"]},
            )

    # Retained player is excluded from auction bidding, Vintage-only player is excluded from Fiery,
    # and Fiery Eligible Overseas passes auction & RTM eligibility!
    elig_retained = client.post(
        f"/api/v1/simulation-rooms/{room_id}/validate-eligibility",
        json={"player_id": str(fiery_star.id), "franchise_code": "MI", "bid_amount_inr": 50_000_000},
    ).json()
    assert elig_retained["eligible"] is False

    elig_vintage = client.post(
        f"/api/v1/simulation-rooms/{room_id}/validate-eligibility",
        json={"player_id": str(vintage_only.id), "franchise_code": "MI"},
    ).json()
    assert elig_vintage["eligible"] is False

    elig_ok = client.post(
        f"/api/v1/simulation-rooms/{room_id}/validate-eligibility",
        json={
            "player_id": str(fiery_os.id),
            "franchise_code": "CSK",
            "check_rtm": True,
            "is_overseas": True,
            "bid_amount_inr": 100_000_000,
        },
    ).json()
    assert elig_ok["eligible"] is True

    # Squad & Playing XI limits check (rejects > 4 overseas in XI or squad < min_squad_size).
    squad_ids = [uuid.uuid4() for _ in range(18)]
    xi_too_many_os = client.post(
        f"/api/v1/simulation-rooms/{room_id}/validate-eligibility",
        json={
            "squad_player_ids": [str(x) for x in squad_ids],
            "overseas_player_ids": [str(x) for x in squad_ids[:5]],
            "playing_xi_ids": [str(x) for x in squad_ids[:11]],
        },
    ).json()
    assert xi_too_many_os["eligible"] is False
    assert any("max_overseas_in_xi" in r for r in xi_too_many_os["reasons"])

    xi_valid = client.post(
        f"/api/v1/simulation-rooms/{room_id}/validate-eligibility",
        json={
            "squad_player_ids": [str(x) for x in squad_ids],
            "overseas_player_ids": [str(x) for x in squad_ids[:4]],
            "playing_xi_ids": [str(x) for x in squad_ids[:11]],
        },
    ).json()
    assert xi_valid["eligible"] is True

    # Release retention appends compensating refund to ledger (original deduction stays immutable).
    rel_res = client.delete(
        f"/api/v1/simulation-rooms/{room_id}/retentions/{retention_id}",
        headers=AUTH_CTRL,
    )
    assert rel_res.status_code == 200
    assert rel_res.json()["entry_type"] == "RETENTION_RELEASE_REFUND"
    assert rel_res.json()["balance_after_inr"] == 1_200_000_000

    # Historical auction_player_entries were never touched by simulation retentions.
    assert len(db_session.scalars(select(AuctionPlayerEntry)).all()) == 3


def test_phase_3_migration_downgrade_and_upgrade(test_database_url: str) -> None:
    cfg = build_alembic_config(test_database_url)
    command.downgrade(cfg, "73f5168b52e9")
    eng = create_engine(test_database_url)
    try:
        tables_before = set(inspect(eng).get_table_names())
        assert "retention_slabs" not in tables_before
        assert "franchise_purse_ledger" not in tables_before
    finally:
        eng.dispose()

    command.upgrade(cfg, "head")
    eng = create_engine(test_database_url)
    try:
        tables_after = set(inspect(eng).get_table_names())
        assert {
            "retention_slabs",
            "simulation_room_configs",
            "simulation_franchise_states",
            "retention_choices",
            "franchise_purse_ledger",
        }.issubset(tables_after)
    finally:
        eng.dispose()


def test_phase_3_1_published_rule_immutability_and_room_version_isolation(
    client: TestClient,
    db_session: Session,
) -> None:
    seed_initial_data(db_session)

    vintage_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Vintage Mode Simulation Preset v1")
    )
    fiery_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    s2025 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2025"))
    assert vintage_rule and fiery_rule and s2025

    for preset in (vintage_rule, fiery_rule):
        assert preset.is_simulation_preset is True
        assert preset.published_at is not None
        assert preset.config_json.get("rule_origin") == "configurable_simulation_preset"
        assert preset.config_json.get("applies_as_historical_official_for_all_mode_years") is False

    # Bind Room A to Fiery Preset v1 BEFORE creating v2.
    room_res = client.post(
        "/api/v1/simulation-rooms",
        headers=AUTH_CTRL,
        json={
            "room_code": "ROOM-V1-PIN",
            "name": "Pinned v1 Room",
            "mode_code": "fiery",
            "rule_profile_id": str(fiery_rule.id),
        },
    )
    assert room_res.status_code == 201
    room_id = room_res.json()["id"]

    # Create v2 for ipl_2025 with a different purse; v1 and Room A must stay unchanged.
    v2_res = client.post(
        "/api/v1/rules",
        headers=AUTH_CTRL,
        json={
            "season_id": str(s2025.id),
            "mode_code": "fiery",
            "name": "Fiery Custom v2",
            "purse_cap_inr": 900_000_000,
            "status": "published",
            "source_status": "PARTIALLY_VERIFIED",
        },
    )
    assert v2_res.status_code == 201
    assert v2_res.json()["version"] == 2

    pinned_room = client.get(f"/api/v1/simulation-rooms/{room_id}").json()
    assert pinned_room["rule_profile"]["id"] == str(fiery_rule.id)
    assert pinned_room["rule_profile"]["version"] == 1
    assert pinned_room["rule_profile"]["purse_cap_inr"] == 1_200_000_000

    # PostgreSQL triggers reject UPDATE/DELETE on published rule_profiles and child retention_slabs.
    with pytest.raises(Exception):
        with db_session.begin_nested():
            db_session.execute(
                text("UPDATE rule_profiles SET purse_cap_inr = 1 WHERE id = :rpid"),
                {"rpid": str(fiery_rule.id)},
            )
    with pytest.raises(Exception):
        with db_session.begin_nested():
            db_session.execute(
                text("DELETE FROM rule_profiles WHERE id = :rpid"),
                {"rpid": str(fiery_rule.id)},
            )
    with pytest.raises(Exception):
        with db_session.begin_nested():
            db_session.execute(
                text(
                    "INSERT INTO retention_slabs (id, rule_profile_id, slot_order, player_category, deduction_inr, min_priority) "
                    "VALUES (:sid, :rpid, 7, 'any', 10000000, 1)"
                ),
                {"sid": str(uuid.uuid4()), "rpid": str(fiery_rule.id)},
            )


def test_phase_3_1_retention_category_cross_franchise_and_ledger_reconciliation(
    client: TestClient,
    db_session: Session,
) -> None:
    from app.services import reconcile_franchise_purse

    seed_initial_data(db_session)
    fiery_rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert fiery_rule is not None

    players = [
        Player(
            full_name=f"Audit Player {idx}",
            display_name=f"A. Player {idx}",
            nationality_code="IN" if idx < 3 else "AU",
        )
        for idx in range(5)
    ]
    db_session.add_all(players)
    db_session.commit()

    room = client.post(
        "/api/v1/simulation-rooms",
        headers=AUTH_CTRL,
        json={
            "room_code": "ROOM-AUDIT-1",
            "name": "Audit Room",
            "mode_code": "fiery",
            "rule_profile_id": str(fiery_rule.id),
        },
    ).json()
    room_id = room["id"]

    # Contradictory indian + is_overseas=True or overseas + is_overseas=False fail 422.
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/retentions",
            headers=AUTH_CTRL,
            json={
                "franchise_code": "CSK",
                "player_id": str(players[0].id),
                "slot_order": 1,
                "player_category": "indian",
                "is_overseas": True,
                "custom_deduction_inr": 40_000_000,
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/retentions",
            headers=AUTH_CTRL,
            json={
                "franchise_code": "CSK",
                "player_id": str(players[0].id),
                "slot_order": 1,
                "player_category": "overseas",
                "is_overseas": False,
                "custom_deduction_inr": 40_000_000,
            },
        ).status_code
        == 422
    )

    # Valid retention by CSK blocks MI from retaining the same player in the same room (409).
    r_ok = client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        headers=AUTH_CTRL,
        json={
            "franchise_code": "CSK",
            "player_id": str(players[0].id),
            "slot_order": 1,
            "player_category": "capped",
            "is_overseas": False,
        },
    )
    assert r_ok.status_code == 201
    retention_id = r_ok.json()["id"]

    dup_cross = client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        headers=AUTH_CTRL,
        json={
            "franchise_code": "MI",
            "player_id": str(players[0].id),
            "slot_order": 1,
            "player_category": "capped",
            "is_overseas": False,
        },
    )
    assert dup_cross.status_code == 409

    # Enforce uncapped retention limit (Fiery max_uncapped_retentions = 2).
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/retentions",
            headers=AUTH_CTRL,
            json={
                "franchise_code": "MI",
                "player_id": str(players[1].id),
                "slot_order": 1,
                "player_category": "uncapped",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/retentions",
            headers=AUTH_CTRL,
            json={
                "franchise_code": "MI",
                "player_id": str(players[2].id),
                "slot_order": 2,
                "player_category": "uncapped",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/retentions",
            headers=AUTH_CTRL,
            json={
                "franchise_code": "MI",
                "player_id": str(players[3].id),
                "slot_order": 3,
                "player_category": "uncapped",
                "custom_deduction_inr": 40_000_000,
            },
        ).status_code
        == 409
    )

    # Failed retention does not alter CSK purse or append to ledger.
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/retentions",
            headers=AUTH_CTRL,
            json={
                "franchise_code": "CSK",
                "player_id": str(players[3].id),
                "slot_order": 2,
                "player_category": "uncapped",
                "custom_deduction_inr": 2_000_000_000,
            },
        ).status_code
        == 422
    )
    rem_purse, ledger_total, ok = reconcile_franchise_purse(
        db_session, room_id=uuid.UUID(room_id), franchise_code="CSK"
    )
    assert ok is True
    assert rem_purse == ledger_total == 1_020_000_000

    # Release retention with Idempotency-Key and retry it: no double refund, every row has non-null idempotency_key.
    del_1 = client.delete(
        f"/api/v1/simulation-rooms/{room_id}/retentions/{retention_id}",
        headers={**AUTH_CTRL, "Idempotency-Key": "rel-csk-1"},
    )
    assert del_1.status_code == 200
    del_2 = client.delete(
        f"/api/v1/simulation-rooms/{room_id}/retentions/{retention_id}",
        headers={**AUTH_CTRL, "Idempotency-Key": "rel-csk-1"},
    )
    assert del_2.status_code == 200
    assert del_2.json()["id"] == del_1.json()["id"]
    # Second delete without idempotency header cleanly returns 404 without double refunding.
    del_3 = client.delete(
        f"/api/v1/simulation-rooms/{room_id}/retentions/{retention_id}",
        headers=AUTH_CTRL,
    )
    assert del_3.status_code == 404

    rem_after, sum_after, ok_after = reconcile_franchise_purse(
        db_session, room_id=uuid.UUID(room_id), franchise_code="CSK"
    )
    assert ok_after is True
    assert rem_after == sum_after == 1_200_000_000

    csk_ledger = client.get(f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/ledger").json()
    assert len(csk_ledger) == 3
    assert all(entry["idempotency_key"] for entry in csk_ledger)
    # Ledger DELETE blocked by PostgreSQL trigger; duplicate INITIAL_PURSE_CREDIT blocked by unique index.
    with pytest.raises(Exception):
        with db_session.begin_nested():
            db_session.execute(
                text("DELETE FROM franchise_purse_ledger WHERE id = :lid"),
                {"lid": csk_ledger[0]["id"]},
            )
    with pytest.raises(Exception):
        with db_session.begin_nested():
            db_session.execute(
                text(
                    "INSERT INTO franchise_purse_ledger "
                    "(id, room_config_id, franchise_state_id, entry_type, amount_inr, balance_after_inr, description, idempotency_key) "
                    "VALUES (:id, :rid, :fsid, 'INITIAL_PURSE_CREDIT', 100, 100, 'dup init', :ikey)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "rid": room_id,
                    "fsid": csk_ledger[0]["franchise_state_id"],
                    "ikey": f"dup-init-{uuid.uuid4()}",
                },
            )


def test_phase_3_1_concurrent_retention_and_release_safety(
    db_session: Session,
    test_engine,
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy.orm import sessionmaker

    from app.services import (
        RuleConflictError,
        RuleEngineError,
        RuleNotFoundError,
        apply_retention_choice,
        create_rule_profile_version,
        create_simulation_room_config,
        reconcile_franchise_purse,
        release_retention_choice,
    )

    seed_initial_data(db_session)
    s2025 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2025"))
    assert s2025 is not None

    # Create tight 20 Cr purse rule allowing 3 slots at 10 Cr each (max 2 retentions can fit purse!).
    tight_rule = create_rule_profile_version(
        db_session,
        season_id=s2025.id,
        mode_code="fiery",
        name="Tight Concurrent Purse Rule",
        is_simulation_preset=False,
        purse_cap_inr=200_000_000,
        min_squad_size=18,
        max_squad_size=25,
        max_overseas_players=8,
        playing_xi_size=11,
        max_overseas_in_xi=4,
        max_retentions=3,
        max_capped_retentions=3,
        max_uncapped_retentions=3,
        max_overseas_retentions=3,
        max_rtm_cards=0,
        rtm_enabled=False,
        status="published",
        source_status="PARTIALLY_VERIFIED",
        config_json={},
        slabs=[
            {"slot_order": 1, "player_category": "any", "deduction_inr": 80_000_000, "min_priority": 1},
            {"slot_order": 2, "player_category": "any", "deduction_inr": 60_000_000, "min_priority": 1},
            {"slot_order": 3, "player_category": "any", "deduction_inr": 60_000_000, "min_priority": 1},
        ],
    )
    room = create_simulation_room_config(
        db_session,
        room_code="CONC-ROOM",
        name="Concurrency Test Room",
        mode_code="fiery",
        rule_profile_id=tight_rule.id,
    )
    players = [
        Player(
            full_name=f"Conc Player {i}",
            display_name=f"C. Player {i}",
            nationality_code="IN",
        )
        for i in range(5)
    ]
    db_session.add_all(players)
    db_session.commit()
    player_ids = [p.id for p in players]
    room_id = room.id
    # Release ORM session locks before spawning concurrent worker sessions.
    db_session.close()

    SessionLocal = sessionmaker(bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False)

    # 1. Concurrent retentions of 3 distinct players at 10 Cr each against 20 Cr purse -> exactly 2 succeed.
    def _retain_worker(slot: int, pid: uuid.UUID, franchise_code: str = "CSK", ikey: str | None = None):
        with SessionLocal() as s:
            try:
                c = apply_retention_choice(
                    s,
                    room_id=room_id,
                    franchise_code=franchise_code,
                    player_id=pid,
                    slot_order=slot,
                    player_category="any",
                    custom_deduction_inr=100_000_000,
                    idempotency_key=ikey,
                )
                return ("ok", c.id)
            except (RuleEngineError, RuleConflictError) as exc:
                s.rollback()
                return ("err", str(exc))

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(
            pool.map(
                lambda args: _retain_worker(*args),
                [(1, player_ids[0]), (2, player_ids[1]), (3, player_ids[2])],
            )
        )
    ok_results = [r for r in results if r[0] == "ok"]
    err_results = [r for r in results if r[0] == "err"]
    assert len(ok_results) == 2
    assert len(err_results) == 1

    # 2. Concurrent same-player retention across MI and RR -> at most 1 succeeds cleanly (409 conflict for loser).
    with ThreadPoolExecutor(max_workers=2) as pool:
        cross_results = list(
            pool.map(
                lambda fc: _retain_worker(1, player_ids[3], franchise_code=fc),
                ["MI", "RR"],
            )
        )
    assert sum(1 for r in cross_results if r[0] == "ok") == 1
    assert sum(1 for r in cross_results if r[0] == "err") == 1

    # 3. Concurrent identical idempotency_key for GT -> both return exact same RetentionChoice.id, 1 deduction.
    with ThreadPoolExecutor(max_workers=2) as pool:
        idem_results = list(
            pool.map(
                lambda _: _retain_worker(1, player_ids[4], franchise_code="GT", ikey="gt-same-key"),
                [0, 1],
            )
        )
    assert all(r[0] == "ok" for r in idem_results)
    assert idem_results[0][1] == idem_results[1][1]

    # 4. Concurrent release of the same retention -> 1 succeeds, 1 raises RuleNotFoundError, zero double refund.
    target_ret_id = ok_results[0][1]

    def _release_worker(_: int):
        with SessionLocal() as s:
            try:
                entry = release_retention_choice(s, room_id=room_id, retention_id=target_ret_id)
                return ("ok", entry.id)
            except RuleNotFoundError as exc:
                s.rollback()
                return ("not_found", str(exc))

    with ThreadPoolExecutor(max_workers=2) as pool:
        rel_results = list(pool.map(_release_worker, [0, 1]))
    assert sum(1 for r in rel_results if r[0] == "ok") == 1
    assert sum(1 for r in rel_results if r[0] == "not_found") == 1

    with SessionLocal() as verify_sess:
        for fc in ("CSK", "MI", "RR", "GT"):
            rem, total, reconciled = reconcile_franchise_purse(
                verify_sess, room_id=room_id, franchise_code=fc
            )
            assert reconciled is True
            assert rem == total >= 0
