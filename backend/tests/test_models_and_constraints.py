from datetime import date
from decimal import Decimal

from alembic import command
import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.seed import seed_initial_data
from app.models import (
    AuctionEvent,
    AuctionPlayerEntry,
    DataImportJob,
    DataSource,
    Era,
    Franchise,
    Match,
    Player,
    PlayerMatchStatistics,
    PlayerSeason,
    PlayerSeasonStatistics,
    PlayerTeamHistory,
    RuleProfile,
    Season,
    SeasonFranchise,
)
from tests.conftest import build_alembic_config


def test_database_connectivity(db_session: Session) -> None:
    assert db_session.execute(text("SELECT 1")).scalar() == 1


def test_alembic_downgrade_and_upgrade_cycle(test_database_url: str) -> None:
    cfg = build_alembic_config(test_database_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    from sqlalchemy import create_engine

    engine = create_engine(test_database_url)
    try:
        tables = set(inspect(engine).get_table_names())
        expected = {
            "eras",
            "seasons",
            "franchises",
            "season_franchises",
            "players",
            "player_seasons",
            "auction_events",
            "auction_player_entries",
            "player_team_history",
            "matches",
            "player_match_statistics",
            "player_season_statistics",
            "rule_profiles",
            "data_sources",
            "data_import_jobs",
        }
        assert expected.issubset(tables)
    finally:
        engine.dispose()


def test_foreign_keys_and_unique_constraints(db_session: Session) -> None:
    seed_initial_data(db_session)

    season_2015 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2015"))
    season_2019 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2019"))
    csk = db_session.scalar(select(Franchise).where(Franchise.code == "CSK"))
    dc = db_session.scalar(select(Franchise).where(Franchise.code == "DC"))
    assert season_2015 and season_2019 and csk and dc

    # Duplicate Era code must fail.
    db_session.add(Era(code="vintage", name="Duplicate", status="active"))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Duplicate SeasonFranchise for same season + franchise must fail.
    db_session.add(
        SeasonFranchise(
            season_id=season_2015.id,
            franchise_id=csk.id,
            participation_type="historical",
            is_historical=True,
            display_order=99,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Invalid foreign key on Season must fail.
    import uuid

    db_session.add(
        Season(
            era_id=uuid.uuid4(),
            year=2015,
            edition_code="invalid_fk",
            display_name="Invalid",
            status="completed",
            data_status="UNVERIFIED",
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_player_multi_season_auction_history_and_stats_relationships(db_session: Session) -> None:
    seed_initial_data(db_session)
    season_2015 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2015"))
    season_2022 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2022"))
    csk = db_session.scalar(select(Franchise).where(Franchise.code == "CSK"))
    gt = db_session.scalar(select(Franchise).where(Franchise.code == "GT"))
    mi = db_session.scalar(select(Franchise).where(Franchise.code == "MI"))
    assert season_2015 and season_2022 and csk and gt and mi

    # Persistent canonical player across multiple seasons.
    player = Player(
        full_name="Test Reference Player",
        display_name="T. Player",
        date_of_birth=date(1992, 5, 10),
        nationality_code="IN",
        primary_identity_reference="ref_test_player_001",
    )
    db_session.add(player)
    db_session.flush()

    ps_2015 = PlayerSeason(
        player_id=player.id,
        season_id=season_2015.id,
        role="all_rounder",
        is_overseas=False,
        is_capped=True,
        season_team_id=csk.id,
        eligibility_status="retained",
    )
    ps_2022 = PlayerSeason(
        player_id=player.id,
        season_id=season_2022.id,
        role="all_rounder",
        is_overseas=False,
        is_capped=True,
        season_team_id=gt.id,
        eligibility_status="eligible",
    )
    db_session.add_all([ps_2015, ps_2022])
    db_session.flush()

    # Duplicate PlayerSeason for same player + season must fail.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                PlayerSeason(player_id=player.id, season_id=season_2015.id, role="batter")
            )
            db_session.flush()

    # Verify multiple auction events + SOLD/UNSOLD + provenance.
    event_1 = AuctionEvent(
        season_id=season_2015.id,
        auction_year=2015,
        event_name="2015 Player Auction",
        event_type="mini_auction",
        source_status="VERIFIED",
    )
    event_2 = AuctionEvent(
        season_id=season_2022.id,
        auction_year=2022,
        event_name="2022 Mega Auction",
        event_type="mega_auction",
        source_status="VERIFIED",
    )
    db_session.add_all([event_1, event_2])
    db_session.flush()

    entry_unsold = AuctionPlayerEntry(
        auction_event_id=event_1.id,
        player_id=player.id,
        base_price_inr=5_000_000,
        auction_status="UNSOLD",
        final_price_inr=None,
        source_status="VERIFIED",
    )
    entry_sold = AuctionPlayerEntry(
        auction_event_id=event_2.id,
        player_id=player.id,
        base_price_inr=20_000_000,
        auction_status="SOLD",
        final_price_inr=100_000_000,
        winning_franchise_id=gt.id,
        sequence_number=12,
        source_status="VERIFIED",
    )
    db_session.add_all([entry_unsold, entry_sold])
    db_session.flush()

    # Negative monetary price must fail check constraint.
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                AuctionPlayerEntry(
                    auction_event_id=event_2.id,
                    player_id=player.id,
                    base_price_inr=-100,
                    auction_status="UNKNOWN",
                    source_status="UNVERIFIED",
                )
            )
            db_session.flush()

    # Team history, match, match stats, season stats (nullable metrics), rule profile, provenance.
    db_session.add(
        PlayerTeamHistory(
            player_id=player.id,
            season_id=season_2022.id,
            franchise_id=gt.id,
            association_type="auction_bought",
            source_status="VERIFIED",
        )
    )
    match = Match(
        season_id=season_2022.id,
        match_number="1",
        match_date=date(2022, 3, 28),
        venue="Wankhede Stadium",
        home_franchise_id=gt.id,
        away_franchise_id=mi.id,
        match_status="completed",
        source_status="VERIFIED",
        external_match_ref="test_match_2022_01",
    )
    db_session.add(match)
    db_session.flush()

    db_session.add(
        PlayerMatchStatistics(
            match_id=match.id,
            player_id=player.id,
            franchise_id=gt.id,
            runs=42,
            balls_faced=28,
            fours=5,
            sixes=2,
            wickets=1,
            overs_bowled=Decimal("4.0"),
            runs_conceded=29,
            catches=1,
            run_outs=0,
            source_status="VERIFIED",
        )
    )
    db_session.add(
        PlayerSeasonStatistics(
            player_id=player.id,
            season_id=season_2022.id,
            matches_played=14,
            innings=13,
            runs=410,
            batting_average=Decimal("37.27"),
            strike_rate=Decimal("138.98"),
            fifties=3,
            hundreds=0,
            wickets=None,  # Explicitly allow NULL when unavailable
            bowling_average=None,
            economy_rate=None,
            best_bowling_figures=None,
            catches=6,
            source_status="PARTIALLY_VERIFIED",
        )
    )
    db_session.add(
        RuleProfile(
            season_id=season_2015.id,
            version=2,
            config_json={"currency": "INR", "verified": False},
            status="draft",
            source_status="PARTIALLY_VERIFIED",
        )
    )
    src = DataSource(
        source_name="Test Verified Registry",
        publisher="Test Archive",
        reliability_status="VERIFIED",
    )
    db_session.add(src)
    db_session.flush()
    db_session.add(
        DataImportJob(
            source_id=src.id,
            dataset_name="test_dataset.csv",
            season_id=season_2022.id,
            import_status="completed",
            records_processed=1,
            records_created=1,
        )
    )
    db_session.commit()

    refreshed_player = db_session.scalar(select(Player).where(Player.id == player.id))
    assert refreshed_player is not None
    assert len(refreshed_player.player_seasons) == 2
    assert len(refreshed_player.auction_entries) == 2
    assert len(refreshed_player.team_history) == 1
    assert len(refreshed_player.match_statistics) == 1
    assert len(refreshed_player.season_statistics) == 1
    assert refreshed_player.season_statistics[0].wickets is None
