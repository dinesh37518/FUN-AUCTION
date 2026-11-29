import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.seed import seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.ingestion.wikipedia_auctions import _extract_year_records, import_wikipedia_auction_archive
from app.models import AuctionPlayerEntry, Season


def test_wikipedia_parser_handles_rowspan_inr_lakhs_and_usd_currencies() -> None:
    html_2008_sample = """
    <table class="wikitable">
      <tr>
        <th>No.</th><th>Name</th><th>Nationality</th><th>Speciality</th>
        <th>Base Price(in US$ thousands)</th><th>Team</th><th>Auctioned Price(in US$ thousands)</th>
      </tr>
      <tr><td>1</td><td>Shane Warne</td><td>Australia</td><td>Bowler</td><td>450</td><td>Rajasthan Royals</td><td>450</td></tr>
      <tr><td>2</td><td>Mohammed Yousuf</td><td>Pakistan</td><td>Batsman</td><td>300</td><td rowspan="2">Unsold</td><td></td></tr>
      <tr><td>3</td><td>Sample Unsold Two</td><td>India</td><td>Bowler</td><td>100</td><td></td></tr>
    </table>
    """
    recs_2008 = _extract_year_records(2008, html_2008_sample)
    assert len(recs_2008) == 3
    assert recs_2008[0]["auction_status"] == "SOLD"
    assert recs_2008[0]["winning_franchise_code"] == "RR"
    # USD auction rows never fabricate INR conversions.
    assert recs_2008[0]["base_price_inr"] is None
    assert recs_2008[0]["final_price_inr"] is None
    # Rowspan expanded Unsold across both rows 2 and 3.
    assert recs_2008[1]["auction_status"] == "UNSOLD"
    assert recs_2008[2]["auction_status"] == "UNSOLD"

    html_2018_sample = """
    <table class="wikitable">
      <tr>
        <th>Set</th><th>Name</th><th>Country</th><th>Playing Role</th>
        <th>Reserve Price (in ₹ Lacs)</th><th>IPL 2018 Team</th><th>Auctioned Price (in ₹ Lacs)</th>
      </tr>
      <tr><td>M1</td><td>Shikhar Dhawan</td><td>India</td><td>Batsman</td><td>200</td><td>Sunrisers Hyderabad[RTM]</td><td>520</td></tr>
    </table>
    """
    recs_2018 = _extract_year_records(2018, html_2018_sample)
    assert len(recs_2018) == 1
    assert recs_2018[0]["winning_franchise_code"] == "SRH"
    assert recs_2018[0]["base_price_inr"] == 20_000_000
    assert recs_2018[0]["final_price_inr"] == 52_000_000
    assert recs_2018[0]["nationality_code"] == "IN"
    assert recs_2018[0]["player_category"] == "batter"


def test_wikipedia_importer_preserves_existing_2024_and_completeness_endpoint(
    client: TestClient,
    db_session: Session,
    tmp_path: Path,
) -> None:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    mit_source = DataSourceInput(
        source_name="Existing 2024 MIT Source",
        license_information="MIT License",
        reliability_status="PARTIALLY_VERIFIED",
    )
    service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2024",
                "event_name": "IPL 2024 Player Auction",
                "event_type": "mini_auction",
                "full_name": "Preserved 2024 Player",
                "auction_status": "SOLD",
                "final_price_inr": 50_000_000,
                "winning_franchise_code": "CSK",
                "source_status": "PARTIALLY_VERIFIED",
            }
        ],
        mit_source,
        "2024_mit.csv",
    )

    # Cached Wikipedia pages for 2015 (Vintage) and 2024 (must be skipped) and 2025 (Fiery).
    (tmp_path / "2015.json").write_text(
        json.dumps(
            {
                "parse": {
                    "text": {
                        "*": """
                        <table class="wikitable">
                          <tr><th>Name</th><th>Nat</th><th>Base Price in ₹ (in lakhs)</th><th>IPL 2015 team</th><th>Auctioned price in ₹ (in lakhs)</th></tr>
                          <tr><td>Michael Hussey</td><td>Australia</td><td>150</td><td>Chennai Super Kings</td><td>150</td></tr>
                        </table>
                        """
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "2024.json").write_text(
        json.dumps(
            {
                "parse": {
                    "text": {
                        "*": """
                        <table class="wikitable">
                          <tr><th>Name</th><th>Country</th><th>Base Price(in ₹ Lacs)</th><th>IPL 2024 Team</th><th>Auctioned Price(in ₹ Lacs)</th></tr>
                          <tr><td>Should Be Skipped 2024</td><td>India</td><td>200</td><td>Mumbai Indians</td><td>500</td></tr>
                        </table>
                        """
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "2025.json").write_text(
        json.dumps(
            {
                "parse": {
                    "text": {
                        "*": """
                        <table class="wikitable">
                          <tr><th>Name</th><th>Country</th><th>Role</th><th>Base price(₹ lakhs)</th><th>2025 IPL team</th><th>Auctioned price(₹ lakhs)</th></tr>
                          <tr><td>Jos Buttler</td><td>England</td><td>Wicket-keeper</td><td>200</td><td>Gujarat Titans</td><td>1575</td></tr>
                        </table>
                        """
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    reports = import_wikipedia_auction_archive(db_session, tmp_path)
    assert len(reports) == 2
    # Idempotent re-run must not duplicate or touch 2024.
    reports_2 = import_wikipedia_auction_archive(db_session, tmp_path)
    assert len(reports_2) == 0

    season_2024 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2024"))
    assert season_2024 is not None
    entries_2024 = db_session.scalars(select(AuctionPlayerEntry)).all()
    assert len(entries_2024) == 3  # 1 preserved 2024 + 1 2015 + 1 2025

    # Mode isolation checks.
    vin = client.get("/api/v1/modes/vintage/players").json()
    assert vin["total"] == 1
    assert vin["items"][0]["auction_year"] == 2015

    fiery = client.get("/api/v1/modes/fiery/players").json()
    assert fiery["total"] == 2
    assert all(item["auction_year"] >= 2018 for item in fiery["items"])

    # Completeness endpoint check.
    comp_res = client.get("/api/v1/auction-completeness")
    assert comp_res.status_code == 200
    comp = comp_res.json()
    assert comp["total_years"] == 20
    assert comp["total_registered_players"] == 3
    y2015 = next(y for y in comp["years"] if y["year"] == 2015)
    assert y2015["missing_data_status"] == "PARTIAL_SOLD_ONLY"
    y2027 = next(y for y in comp["years"] if y["year"] == 2027)
    assert y2027["missing_data_status"] == "PROVISIONAL_YEAR"
    assert y2027["registered_players"] == 0
