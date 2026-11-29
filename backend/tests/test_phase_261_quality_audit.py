from decimal import Decimal

from alembic import command
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.seed import seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.ingestion.audit_backfill import backfill_audited_auction_metadata
from app.models import AuctionEvent, AuctionPlayerEntry, Player, Season
from tests.conftest import build_alembic_config


def test_movement_classification_rejects_trades_retentions_and_replacements_as_sold(
    db_session: Session,
) -> None:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Phase 2.6.1 Movement Audit Source",
        license_information="MIT",
        reliability_status="VERIFIED",
    )

    # Validation layer must reject retained, traded, and replacement_signing marked SOLD.
    report = service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2022",
                "event_name": "2022 Auction",
                "full_name": "Retained Player Invalid",
                "auction_status": "SOLD",
                "transaction_type": "retained",
                "winning_franchise_code": "CSK",
            },
            {
                "season_edition_code": "ipl_2022",
                "event_name": "2022 Auction",
                "full_name": "Traded Player Invalid",
                "auction_status": "SOLD",
                "transaction_type": "traded",
                "winning_franchise_code": "MI",
            },
            {
                "season_edition_code": "ipl_2022",
                "event_name": "2022 Auction",
                "full_name": "Replacement Player Invalid",
                "auction_status": "SOLD",
                "transaction_type": "replacement_signing",
                "winning_franchise_code": "RR",
            },
            {
                "season_edition_code": "ipl_2018",
                "event_name": "2018 Mega Auction",
                "full_name": "RTM Valid Purchase",
                "auction_status": "SOLD",
                "transaction_type": "rtm_purchase",
                "winning_franchise_code": "SRH",
                "base_price_inr": 20_000_000,
                "final_price_inr": 52_000_000,
                "original_currency": "INR",
                "original_price_unit": "INR_LAKHS",
                "original_base_price": "200",
                "original_final_price": "520",
                "source_status": "VERIFIED",
            },
        ],
        source,
        "movement_validation.json",
    )
    assert report.records_processed == 4
    assert report.records_created == 1
    assert report.records_rejected == 3

    # PostgreSQL check constraint must also reject SOLD + traded directly at SQL level.
    event = db_session.scalar(select(AuctionEvent))
    player = db_session.scalar(select(Player))
    assert event and player

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                AuctionPlayerEntry(
                    auction_event_id=event.id,
                    player_id=player.id,
                    auction_status="SOLD",
                    transaction_type="traded",
                    source_status="UNVERIFIED",
                )
            )
            db_session.flush()


def test_currency_preservation_unknown_vs_unsold_and_completeness_distinctions(
    client: TestClient,
    db_session: Session,
) -> None:
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Phase 2.6.1 Currency Source",
        license_information="CC BY-SA 4.0",
        reliability_status="PARTIALLY_VERIFIED",
    )

    rep = service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2008",
                "event_name": "2008 Auction",
                "full_name": "USD Preserved Player",
                "auction_status": "SOLD",
                "transaction_type": "auction_purchase",
                "winning_franchise_code": "DCH",
                "base_price_inr": None,
                "final_price_inr": None,
                "original_currency": "USD",
                "original_price_unit": "USD_THOUSANDS",
                "original_base_price": "450",
                "original_final_price": "1500",
                "source_status": "PARTIALLY_VERIFIED",
            },
            {
                "season_edition_code": "ipl_2008",
                "event_name": "2008 Auction",
                "full_name": "Unknown Status Preserved",
                "auction_status": "",
                "source_status": "UNVERIFIED",
            },
            {
                "season_edition_code": "ipl_2015",
                "event_name": "2015 Auction",
                "full_name": "INR Lakh Exact Player",
                "auction_status": "SOLD",
                "transaction_type": "auction_purchase",
                "winning_franchise_code": "DD",
                "base_price_inr": 15_000_000,
                "final_price_inr": 52_500_000,
                "original_currency": "INR",
                "original_price_unit": "INR_LAKHS",
                "original_base_price": "150",
                "original_final_price": "525",
                "source_status": "VERIFIED",
            },
        ],
        source,
        "currency_test.json",
    )
    assert rep.records_created == 3

    # Verify USD keeps INR columns NULL while preserving exact original USD figures.
    usd_entry = db_session.scalar(
        select(AuctionPlayerEntry)
        .join(Player, Player.id == AuctionPlayerEntry.player_id)
        .where(Player.full_name == "USD Preserved Player")
    )
    assert usd_entry is not None
    assert usd_entry.base_price_inr is None
    assert usd_entry.final_price_inr is None
    assert usd_entry.original_currency == "USD"
    assert usd_entry.original_price_unit == "USD_THOUSANDS"
    assert usd_entry.original_final_price == Decimal("1500.00")

    # Verify blank status stayed UNKNOWN, never coerced to UNSOLD.
    unk_entry = db_session.scalar(
        select(AuctionPlayerEntry)
        .join(Player, Player.id == AuctionPlayerEntry.player_id)
        .where(Player.full_name == "Unknown Status Preserved")
    )
    assert unk_entry is not None
    assert unk_entry.auction_status == "UNKNOWN"
    assert unk_entry.transaction_type == "unknown"

    # Idempotent backfill preserves everything cleanly.
    summary_1 = backfill_audited_auction_metadata(db_session)
    summary_2 = backfill_audited_auction_metadata(db_session)
    assert summary_1["audited_total"] == summary_2["audited_total"] == 3

    # Verify mode isolation & historical team code preservation (DCH, DD).
    vin = client.get("/api/v1/modes/vintage/players?winning_franchise_code=DCH").json()
    assert vin["total"] == 1
    assert vin["items"][0]["original_currency"] == "USD"
    assert vin["items"][0]["historical_winning_franchise"]["code"] == "DCH"

    # Verify completeness distinctions (never claims 2015 is COMPLETE_VERIFIED_POOL without unsold).
    comp = client.get("/api/v1/auction-completeness").json()
    assert comp["total_confirmed_auction_purchases"] == 2
    assert comp["total_usd_entries"] == 1
    assert comp["total_inr_entries"] == 1
    y2015 = next(y for y in comp["years"] if y["year"] == 2015)
    assert y2015["missing_data_status"] == "PARTIAL_SOLD_ONLY"
    y2027 = next(y for y in comp["years"] if y["year"] == 2027)
    assert y2027["missing_data_status"] == "PROVISIONAL_YEAR"


def test_phase_261_migration_downgrade_and_upgrade(test_database_url: str) -> None:
    cfg = build_alembic_config(test_database_url)
    command.downgrade(cfg, "86936f04e786")
    eng = create_engine(test_database_url)
    try:
        cols_before = {c["name"] for c in inspect(eng).get_columns("auction_player_entries")}
        assert "transaction_type" not in cols_before
        assert "original_currency" not in cols_before
    finally:
        eng.dispose()

    command.upgrade(cfg, "head")
    eng = create_engine(test_database_url)
    try:
        cols_after = {c["name"] for c in inspect(eng).get_columns("auction_player_entries")}
        assert "transaction_type" in cols_after
        assert "original_currency" in cols_after
        assert "original_price_unit" in cols_after
        assert "original_base_price" in cols_after
        assert "original_final_price" in cols_after
    finally:
        eng.dispose()
