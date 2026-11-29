import csv
from datetime import date
from pathlib import Path

from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.ingestion.schemas import DataSourceInput, ImportJobReport
from app.ingestion.service import HistoricalIngestionService

TEAM_ABBR_2024 = {
    "CSK": "CSK",
    "DC": "DC",
    "GT": "GT",
    "KKR": "KKR",
    "LSG": "LSG",
    "MI": "MI",
    "PK": "PBKS",
    "PBKS": "PBKS",
    "RR": "RR",
    "RCB": "RCB",
    "SH": "SRH",
    "SRH": "SRH",
}

ROLE_MAP_2024 = {
    "Batter": "batter",
    "Bowler": "bowler",
    "All-Rounder": "all_rounder",
    "Wicket-Keeper": "wicket_keeper",
}


def parse_mit_2024_auction_csv(csv_path: Path) -> list[dict]:
    """
    Parse the MIT-licensed IPL 2024 auction CSV while removing the duplicated trailing
    summary block and preserving NULL base/final prices where unavailable.
    """
    seen_players: set[str] = set()
    records: list[dict] = []

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        for seq, row in enumerate(csv.DictReader(handle), start=1):
            player_name = (row.get("PLAYERS") or "").strip()
            team_raw = (row.get("TEAM") or "").strip()
            price_raw = (row.get("PRICE") or "").strip()

            # The upstream CSV appends a malformed formatted duplicate block at the end
            # where PRICE contains commas and players repeat with swapped nationalities.
            if "," in price_raw or not player_name:
                continue
            key = player_name.lower()
            if key in seen_players:
                continue
            seen_players.add(key)

            price_int = int(price_raw) if price_raw.isdigit() else None
            is_unsold = team_raw.lower() in {"un-sold", "unsold"}
            franchise_code = None if is_unsold else TEAM_ABBR_2024.get(team_raw)
            role = ROLE_MAP_2024.get((row.get("TYPE") or "").strip(), "unknown")

            nationality_flag = (row.get("NATIONALITY") or "").strip().lower()
            nationality_code = "IN" if nationality_flag == "indian" else None

            records.append(
                {
                    "season_edition_code": "ipl_2024",
                    "event_name": "IPL 2024 Player Auction",
                    "event_type": "mini_auction",
                    "auction_date": "2023-12-19",
                    "location": "Dubai",
                    "full_name": player_name,
                    "nationality_code": nationality_code,
                    "player_category": role,
                    # Upstream file has one PRICE column: sold price for SOLD, reserve price for UNSOLD.
                    "base_price_inr": price_int if is_unsold else None,
                    "auction_status": "UNSOLD" if is_unsold else "SOLD",
                    "final_price_inr": None if is_unsold else price_int,
                    "winning_franchise_code": franchise_code,
                    "sequence_number": seq,
                    "transaction_type": "auction_unsold" if is_unsold else "auction_purchase",
                    "original_currency": "INR",
                    "original_price_unit": "INR",
                    "original_base_price": price_int if is_unsold else None,
                    "original_final_price": None if is_unsold else price_int,
                    "source_status": "PARTIALLY_VERIFIED",
                }
            )

    return records


def import_mit_2024_auction(
    db: Session,
    csv_path: Path,
    access_date: date | None = None,
) -> ImportJobReport:
    """Import deduplicated MIT-licensed 2024 IPL auction records with provenance."""
    records = parse_mit_2024_auction_csv(csv_path)
    service = HistoricalIngestionService(db)
    source = DataSourceInput(
        source_name="abhi227070 IPL 2024 Auction Dataset (MIT)",
        source_url="https://github.com/abhi227070/IPL-2024-SOLD-PLAYER-DATA-ANALYSIS",
        publisher="abhi227070 (GitHub)",
        license_information="MIT License",
        access_date=access_date or date.today(),
        reliability_status="PARTIALLY_VERIFIED",
    )
    return service.import_auction_entries(
        records=records,
        source_input=source,
        dataset_name="ipl_2024_auction_mit_deduplicated.csv",
    )


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m app.ingestion.auction_2024_mit <csv_path>")
    with get_session_factory()() as session:
        rep = import_mit_2024_auction(session, Path(sys.argv[1]))
        print(rep.model_dump_json())
