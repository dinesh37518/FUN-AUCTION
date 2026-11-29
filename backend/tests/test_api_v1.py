from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.seed import seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.models import AuctionEvent, Player, Season


def test_health_eras_seasons_franchises_and_rules_endpoints(
    client: TestClient,
    db_session: Session,
) -> None:
    seed_initial_data(db_session)

    health_resp = client.get("/api/v1/health/db")
    assert health_resp.status_code == 200
    assert health_resp.json() == {"status": "ok", "database": "connected"}

    eras_resp = client.get("/api/v1/eras")
    assert eras_resp.status_code == 200
    assert eras_resp.json()["total"] == 2

    seasons_page = client.get("/api/v1/seasons?limit=5&offset=0")
    assert seasons_page.status_code == 200
    body = seasons_page.json()
    assert body["total"] == 20
    assert len(body["items"]) == 5
    assert body["items"][0]["year"] == 2008

    season_2015 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2015"))
    assert season_2015 is not None

    detail_resp = client.get(f"/api/v1/seasons/{season_2015.id}")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["franchise_count"] == 8

    franchises_resp = client.get("/api/v1/franchises?limit=10&offset=0")
    assert franchises_resp.status_code == 200
    assert franchises_resp.json()["total"] == 17
    assert len(franchises_resp.json()["items"]) == 10

    season_franchises_resp = client.get(f"/api/v1/seasons/{season_2015.id}/franchises")
    assert season_franchises_resp.status_code == 200
    sf_body = season_franchises_resp.json()
    assert sf_body["total"] == 8
    assert all(item["is_historical"] is True for item in sf_body["items"])

    rules_resp = client.get(f"/api/v1/rules/{season_2015.id}")
    assert rules_resp.status_code == 200
    assert len(rules_resp.json()["rule_profiles"]) == 1
    assert rules_resp.json()["rule_profiles"][0]["version"] == 1

    # Unknown season returns 404.
    assert client.get("/api/v1/seasons/00000000-0000-0000-0000-000000000000").status_code == 404


def test_players_auctions_history_and_statistics_filtering(
    client: TestClient,
    db_session: Session,
) -> None:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(source_name="API Test Fixture", reliability_status="VERIFIED")

    service.import_player_seasons(
        [
            {
                "full_name": "API Alpha Batter",
                "nationality_code": "IN",
                "primary_identity_reference": "api_p1",
                "season_edition_code": "ipl_2015",
                "role": "batter",
                "season_team_code": "CSK",
                "source_status": "VERIFIED",
            },
            {
                "full_name": "API Beta Bowler",
                "nationality_code": "AU",
                "primary_identity_reference": "api_p2",
                "season_edition_code": "ipl_2015",
                "role": "bowler",
                "season_team_code": "MI",
                "source_status": "VERIFIED",
            },
        ],
        source,
        "api_players.json",
    )
    service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2015",
                "event_name": "2015 Player Auction",
                "event_type": "mini_auction",
                "full_name": "API Alpha Batter",
                "primary_identity_reference": "api_p1",
                "base_price_inr": 10000000,
                "auction_status": "SOLD",
                "final_price_inr": 45000000,
                "winning_franchise_code": "CSK",
                "source_status": "VERIFIED",
            },
            {
                "season_edition_code": "ipl_2015",
                "event_name": "2015 Player Auction",
                "event_type": "mini_auction",
                "full_name": "API Beta Bowler",
                "primary_identity_reference": "api_p2",
                "base_price_inr": 5000000,
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            },
        ],
        source,
        "api_auctions.json",
    )
    service.import_player_season_statistics(
        [
            {
                "season_edition_code": "ipl_2015",
                "full_name": "API Alpha Batter",
                "primary_identity_reference": "api_p1",
                "matches_played": 16,
                "runs": 540,
                "source_status": "VERIFIED",
            }
        ],
        source,
        "api_stats.json",
    )

    season_2015 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2015"))
    event_2015 = db_session.scalar(select(AuctionEvent).where(AuctionEvent.season_id == season_2015.id))
    alpha = db_session.scalar(select(Player).where(Player.primary_identity_reference == "api_p1"))
    assert season_2015 and event_2015 and alpha

    # Filter players by role and franchise_code.
    batters = client.get("/api/v1/players?role=batter&franchise_code=CSK")
    assert batters.status_code == 200
    assert batters.json()["total"] == 1
    assert batters.json()["items"][0]["full_name"] == "API Alpha Batter"

    # Invalid role filter returns 422.
    assert client.get("/api/v1/players?role=invalid_role").status_code == 422

    # Player detail
    p_detail = client.get(f"/api/v1/players/{alpha.id}")
    assert p_detail.status_code == 200
    assert len(p_detail.json()["seasons"]) == 1

    # Season players
    s_players = client.get(f"/api/v1/seasons/{season_2015.id}/players?role=bowler")
    assert s_players.status_code == 200
    assert s_players.json()["total"] == 1

    # Season auction events
    events_resp = client.get(f"/api/v1/seasons/{season_2015.id}/auction-events")
    assert events_resp.status_code == 200
    assert events_resp.json()["total"] == 1

    # Auction event players filtered by auction_status
    sold_resp = client.get(f"/api/v1/auction-events/{event_2015.id}/players?auction_status=SOLD")
    assert sold_resp.status_code == 200
    assert sold_resp.json()["total"] == 1
    assert sold_resp.json()["items"][0]["final_price_inr"] == 45000000

    unsold_resp = client.get(f"/api/v1/auction-events/{event_2015.id}/players?auction_status=UNSOLD")
    assert unsold_resp.status_code == 200
    assert unsold_resp.json()["total"] == 1

    # Player history & statistics
    hist_resp = client.get(f"/api/v1/players/{alpha.id}/history")
    assert hist_resp.status_code == 200
    assert hist_resp.json()["total"] == 2  # squad_member + auction_bought

    stats_resp = client.get(f"/api/v1/players/{alpha.id}/statistics")
    assert stats_resp.status_code == 200
    assert stats_resp.json()["season_statistics"][0]["runs"] == 540
