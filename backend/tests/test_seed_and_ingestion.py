import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.seed import seed_initial_data
from app.ingestion import (
    DataSourceInput,
    HistoricalIngestionService,
    load_records_from_csv,
    load_records_from_json,
)
from app.models import (
    AuctionPlayerEntry,
    DataImportJob,
    Franchise,
    Player,
    PlayerSeason,
    PlayerSeasonStatistics,
    Season,
    SeasonFranchise,
)


def test_seed_historical_seasons_and_franchises_is_idempotent(db_session: Session) -> None:
    first = seed_initial_data(db_session)
    second = seed_initial_data(db_session)

    assert first == second
    assert second.eras_total == 2
    assert second.seasons_total == 20  # 2008..2026 (19) + provisional 2027 (1)
    assert second.franchises_total == 17
    assert second.season_franchises_total == 176

    # Verify historical identity preservation across seasons.
    def team_codes_for_edition(edition_code: str) -> set[str]:
        season = db_session.scalar(select(Season).where(Season.edition_code == edition_code))
        assert season is not None
        links = db_session.scalars(
            select(SeasonFranchise).where(SeasonFranchise.season_id == season.id)
        ).all()
        franchise_ids = [link.franchise_id for link in links]
        return {
            f.code
            for f in db_session.scalars(select(Franchise).where(Franchise.id.in_(franchise_ids))).all()
        }

    assert team_codes_for_edition("ipl_2011") == {
        "CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "DCH", "KTK", "PWI"
    }
    assert team_codes_for_edition("ipl_2015") == {
        "CSK", "MI", "RCB", "KKR", "RR", "DD", "KXIP", "SRH"
    }
    assert team_codes_for_edition("ipl_2016") == {
        "MI", "RCB", "KKR", "DD", "KXIP", "SRH", "RPS", "GL"
    }
    assert "DC" in team_codes_for_edition("ipl_2019")
    assert "DD" not in team_codes_for_edition("ipl_2019")
    assert "PBKS" in team_codes_for_edition("ipl_2021")
    assert "KXIP" not in team_codes_for_edition("ipl_2021")
    assert len(team_codes_for_edition("ipl_2026")) == 10

    provisional_2027 = db_session.scalar(
        select(Season).where(Season.edition_code == "ipl_2027_provisional")
    )
    assert provisional_2027 is not None
    assert provisional_2027.status == "provisional"
    assert provisional_2027.data_status == "UNVERIFIED"
    links_2027 = db_session.scalars(
        select(SeasonFranchise).where(SeasonFranchise.season_id == provisional_2027.id)
    ).all()
    assert len(links_2027) == 10
    assert all(link.participation_type == "provisional" and not link.is_historical for link in links_2027)


def test_ingestion_csv_json_idempotency_and_error_reporting(
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Unit Test Synthetic Fixture",
        publisher="Test Suite",
        license_information="Internal test fixture only",
        reliability_status="VERIFIED",
    )

    csv_file = tmp_path / "players.csv"
    csv_file.write_text(
        "full_name,display_name,date_of_birth,nationality_code,primary_identity_reference,"
        "season_edition_code,role,season_team_code,eligibility_status,source_status\n"
        "Fixture Batter One,F. Batter,1993-04-01,IN,fix_p1,ipl_2015,batter,CSK,eligible,VERIFIED\n"
        "Fixture Batter One,F. Batter,1993-04-01,IN,fix_p1,ipl_2022,batter,CSK,retained,VERIFIED\n"
        "Bad Team Player,B. Player,1994-01-01,IN,fix_bad,ipl_2015,bowler,GT,eligible,VERIFIED\n",
        encoding="utf-8",
    )

    rows = load_records_from_csv(csv_file)
    report_1 = service.import_player_seasons(rows, source, "players_fixture.csv")
    report_2 = service.import_player_seasons(rows, source, "players_fixture.csv")

    assert report_1.records_processed == 3
    assert report_1.records_created == 2
    assert report_1.records_rejected == 1  # GT did not play in 2015
    assert report_1.import_status == "completed_with_errors"

    assert report_2.records_created == 0
    assert report_2.records_updated == 2
    assert report_2.records_rejected == 1

    assert len(db_session.scalars(select(Player)).all()) == 1
    assert len(db_session.scalars(select(PlayerSeason)).all()) == 2

    # JSON auction import with SOLD, UNSOLD, and invalid float price rejection.
    json_file = tmp_path / "auctions.json"
    json_file.write_text(
        json.dumps(
            [
                {
                    "season_edition_code": "ipl_2022",
                    "event_name": "2022 Mega Auction",
                    "event_type": "mega_auction",
                    "full_name": "Fixture Batter One",
                    "primary_identity_reference": "fix_p1",
                    "base_price_inr": 20000000,
                    "auction_status": "SOLD",
                    "final_price_inr": 80000000,
                    "winning_franchise_code": "CSK",
                    "sequence_number": 1,
                    "source_status": "VERIFIED",
                },
                {
                    "season_edition_code": "ipl_2015",
                    "event_name": "2015 Auction",
                    "event_type": "mini_auction",
                    "full_name": "Fixture Unsold Player",
                    "primary_identity_reference": "fix_p2",
                    "base_price_inr": "",
                    "auction_status": "UNSOLD",
                    "final_price_inr": "",
                    "source_status": "VERIFIED",
                },
                {
                    "season_edition_code": "ipl_2015",
                    "event_name": "2015 Auction",
                    "event_type": "mini_auction",
                    "full_name": "Float Reject Player",
                    "base_price_inr": "100.50",
                    "auction_status": "UNKNOWN",
                },
            ]
        ),
        encoding="utf-8",
    )

    auction_rows = load_records_from_json(json_file)
    a_rep_1 = service.import_auction_entries(auction_rows, source, "auctions_fixture.json")
    a_rep_2 = service.import_auction_entries(auction_rows, source, "auctions_fixture.json")

    assert a_rep_1.records_created == 2
    assert a_rep_1.records_rejected == 1  # float rejected
    assert a_rep_2.records_created == 0
    assert a_rep_2.records_updated == 2

    entries = db_session.scalars(select(AuctionPlayerEntry)).all()
    assert len(entries) == 2
    unsold = next(e for e in entries if e.auction_status == "UNSOLD")
    assert unsold.base_price_inr is None  # missing blank preserved as NULL, not 0

    # Stats import preserves missing metrics as NULL and tracks import job provenance.
    stats_report = service.import_player_season_statistics(
        [
            {
                "season_edition_code": "ipl_2022",
                "full_name": "Fixture Batter One",
                "primary_identity_reference": "fix_p1",
                "matches_played": 14,
                "runs": 512,
                "strike_rate": "142.22",
                "wickets": "NA",
                "source_status": "VERIFIED",
            }
        ],
        source,
        "stats_fixture.json",
    )
    assert stats_report.records_created == 1
    stat_row = db_session.scalar(select(PlayerSeasonStatistics))
    assert stat_row is not None
    assert stat_row.runs == 512
    assert stat_row.wickets is None

    jobs = db_session.scalars(select(DataImportJob)).all()
    assert len(jobs) == 5
