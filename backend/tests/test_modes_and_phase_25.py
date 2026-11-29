from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from app.db.seed import SIMULATION_FRANCHISE_LINEUP, seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.models import Franchise, Player, Season, SeasonFranchise
from tests.conftest import build_alembic_config


def test_modes_return_exact_ten_franchises_and_preserve_historical_teams(
    client: TestClient,
    db_session: Session,
) -> None:
    seed_initial_data(db_session)

    modes_resp = client.get("/api/v1/modes")
    assert modes_resp.status_code == 200
    assert modes_resp.json()["total"] == 2

    for mode_code, start_y, end_y in [("vintage", 2008, 2017), ("fiery", 2018, 2027)]:
        detail = client.get(f"/api/v1/modes/{mode_code}")
        assert detail.status_code == 200
        data = detail.json()
        assert data["pool_start_year"] == start_y
        assert data["pool_end_year"] == end_y
        assert data["franchise_count"] == 10

        franchises_resp = client.get(f"/api/v1/modes/{mode_code}/franchises")
        assert franchises_resp.status_code == 200
        codes = [f["code"] for f in franchises_resp.json()["items"]]
        assert codes == SIMULATION_FRANCHISE_LINEUP

    assert client.get("/api/v1/modes/firey").status_code == 404

    # Historical 2011 and 2015 franchise records remain untouched.
    s2011 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2011"))
    s2015 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2015"))
    assert s2011 and s2015

    codes_2011 = {
        db_session.scalar(select(Franchise.code).where(Franchise.id == sf.franchise_id))
        for sf in db_session.scalars(
            select(SeasonFranchise).where(SeasonFranchise.season_id == s2011.id)
        ).all()
    }
    assert codes_2011 == {"CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "DCH", "KTK", "PWI"}

    codes_2015 = {
        db_session.scalar(select(Franchise.code).where(Franchise.id == sf.franchise_id))
        for sf in db_session.scalars(
            select(SeasonFranchise).where(SeasonFranchise.season_id == s2015.id)
        ).all()
    }
    assert codes_2015 == {"CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "SRH"}


def test_mode_year_isolation_multi_year_history_and_filters(
    client: TestClient,
    db_session: Session,
) -> None:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Phase 2.5 Test Source",
        license_information="MIT",
        reliability_status="VERIFIED",
    )

    service.import_player_seasons(
        [
            {
                "full_name": "Multi Era Veteran",
                "nationality_code": "IN",
                "primary_identity_reference": "p_multi_01",
                "season_edition_code": "ipl_2011",
                "role": "batter",
                "season_team_code": "DD",
                "source_status": "VERIFIED",
            },
            {
                "full_name": "Multi Era Veteran",
                "nationality_code": "IN",
                "primary_identity_reference": "p_multi_01",
                "season_edition_code": "ipl_2022",
                "role": "batter",
                "season_team_code": "DC",
                "source_status": "VERIFIED",
            },
        ],
        source,
        "ps_test.json",
    )

    # Same player registered in 2011 (Vintage) and 2022 (Fiery), plus unsold 2015 & unverified 2018.
    rep = service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2011",
                "event_name": "2011 IPL Auction",
                "event_type": "mega_auction",
                "full_name": "Multi Era Veteran",
                "primary_identity_reference": "p_multi_01",
                "base_price_inr": 10_000_000,
                "auction_status": "SOLD",
                "final_price_inr": 50_000_000,
                "winning_franchise_code": "DD",
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2015",
                "event_name": "2015 IPL Auction",
                "event_type": "mini_auction",
                "full_name": "Vintage Unsold Bowler",
                "nationality_code": "AU",
                "primary_identity_reference": "p_vin_unsold",
                "player_category": "bowler",
                "base_price_inr": 5_000_000,
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2022",
                "event_name": "2022 IPL Mega Auction",
                "event_type": "mega_auction",
                "full_name": "Multi Era Veteran",
                "primary_identity_reference": "p_multi_01",
                "base_price_inr": 20_000_000,
                "auction_status": "SOLD",
                "final_price_inr": 75_000_000,
                "winning_franchise_code": "DC",
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2018",
                "event_name": "2018 IPL Mega Auction",
                "event_type": "mega_auction",
                "full_name": "Fiery Unknown Status Player",
                "nationality_code": "GB",
                "primary_identity_reference": "p_fire_unk",
                "base_price_inr": "",
                "auction_status": "",
                "source_status": "UNVERIFIED",
            },
        ],
        source,
        "auction_test.json",
    )
    assert rep.records_created == 4

    # Vintage strictly 2008-2017 (no 2018 or 2022 entries).
    vin_pool = client.get("/api/v1/modes/vintage/players")
    assert vin_pool.status_code == 200
    vin_items = vin_pool.json()["items"]
    assert len(vin_items) == 2
    assert all(2008 <= item["auction_year"] <= 2017 for item in vin_items)

    # Asking Vintage for auction_year=2022 returns 0 rows (no cross-mode leakage).
    vin_2022 = client.get("/api/v1/modes/vintage/players?auction_year=2022")
    assert vin_2022.status_code == 200
    assert vin_2022.json()["total"] == 0

    # Fiery strictly 2018-2027 (no 2011 or 2015 entries).
    fiery_pool = client.get("/api/v1/modes/fiery/players")
    assert fiery_pool.status_code == 200
    fiery_items = fiery_pool.json()["items"]
    assert len(fiery_items) == 2
    assert all(2018 <= item["auction_year"] <= 2027 for item in fiery_items)

    # Unverified blank status remained UNKNOWN, never coerced to UNSOLD.
    unk_item = next(
        i for i in fiery_items if i["player"]["full_name"] == "Fiery Unknown Status Player"
    )
    assert unk_item["auction_status"] == "UNKNOWN"
    assert unk_item["base_price_inr"] is None

    # Filters: nationality, role, base price range, winning franchise, pagination.
    au_unsold = client.get(
        "/api/v1/modes/vintage/players?nationality=AU&role=bowler&auction_status=UNSOLD"
    )
    assert au_unsold.status_code == 200
    assert au_unsold.json()["total"] == 1

    dd_won = client.get(
        "/api/v1/modes/vintage/players?winning_franchise_code=DD&min_base_price_inr=8000000"
    )
    assert dd_won.status_code == 200
    assert dd_won.json()["total"] == 1

    # Filter facets endpoint.
    facets = client.get("/api/v1/modes/vintage/players/filters")
    assert facets.status_code == 200
    f_body = facets.json()
    assert f_body["available_auction_years"] == [2011, 2015]
    assert 2018 not in f_body["configured_years"]

    # Player auction history across multiple events & modes without duplicate Player rows.
    veteran = db_session.scalar(
        select(Player).where(Player.primary_identity_reference == "p_multi_01")
    )
    assert veteran is not None
    hist = client.get(f"/api/v1/players/{veteran.id}/auction-history")
    assert hist.status_code == 200
    h_body = hist.json()
    assert h_body["total_registrations"] == 2
    assert [i["auction_year"] for i in h_body["items"]] == [2011, 2022]
    assert h_body["items"][0]["eligible_modes"] == ["vintage"]
    assert h_body["items"][1]["eligible_modes"] == ["fiery"]

    # Provisional 2027 has 0 invented players/events.
    fiery_facets = client.get("/api/v1/modes/fiery/players/filters").json()
    assert 2027 in fiery_facets["missing_years"]
    assert fiery_facets["has_provisional_2027"] is True


def test_duplicate_player_reconciliation_and_phase_25_migration_cycle(
    db_session: Session,
    test_database_url: str,
) -> None:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(source_name="Dedup Test Source", reliability_status="VERIFIED")

    # Import same player twice without primary_identity_reference conflicts.
    r1 = service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2014",
                "event_name": "2014 Auction",
                "full_name": "Consistent Identity Player",
                "nationality_code": "IN",
                "auction_status": "SOLD",
                "winning_franchise_code": "CSK",
                "final_price_inr": 15_000_000,
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2015",
                "event_name": "2015 Auction",
                "full_name": "Consistent Identity Player",
                "nationality_code": "IN",
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            },
        ],
        source,
        "dedup.json",
    )
    assert r1.records_created == 2
    assert len(db_session.scalars(select(Player)).all()) == 1
    # Release any active transaction locks before running out-of-session Alembic DDL.
    db_session.commit()
    db_session.close()

    # Verify in-place rename migration preserves PK and FK links, and reverses cleanly.
    from sqlalchemy import create_engine, text

    cfg = build_alembic_config(test_database_url)
    command.downgrade(cfg, "f085a04cd9f7")

    eng = create_engine(test_database_url)
    try:
        with eng.connect() as conn:
            legacy_row = conn.execute(
                text("SELECT id, code, display_name FROM auction_modes WHERE code = 'firey'")
            ).one()
            legacy_id = legacy_row[0]
            assert legacy_row[2] == "Firey Mode"
    finally:
        eng.dispose()

    command.upgrade(cfg, "head")
    eng = create_engine(test_database_url)
    try:
        with eng.connect() as conn:
            renamed_row = conn.execute(
                text("SELECT id, code, display_name FROM auction_modes WHERE code = 'fiery'")
            ).one()
            assert renamed_row[0] == legacy_id
            assert renamed_row[2] == "Fiery Mode"
            fk_count = conn.execute(
                text("SELECT COUNT(*) FROM auction_mode_franchises WHERE mode_id = :mid"),
                {"mid": legacy_id},
            ).scalar()
            assert fk_count == 10
    finally:
        eng.dispose()

    # Verify incremental downgrade to Phase 2 revision and upgrade back to head.
    command.downgrade(cfg, "9aabef7a558a")
    eng = create_engine(test_database_url)
    try:
        tables_before = set(inspect(eng).get_table_names())
        assert "auction_modes" not in tables_before
        assert "seasons" in tables_before
    finally:
        eng.dispose()

    command.upgrade(cfg, "head")
    eng = create_engine(test_database_url)
    try:
        tables_after = set(inspect(eng).get_table_names())
        assert "auction_modes" in tables_after
        assert "auction_mode_franchises" in tables_after
    finally:
        eng.dispose()
