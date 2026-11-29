from decimal import Decimal
import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.db.session import get_session_factory
from app.ingestion.wikipedia_auctions import _extract_year_records
from app.models import AuctionEvent, AuctionPlayerEntry


def backfill_audited_auction_metadata(db: Session, wiki_cache_dir: Path | None = None) -> dict[str, int]:
    """
    Idempotently backfill transaction_type and original source currency/price fields
    on all existing auction_player_entries without creating duplicates or deleting rows.
    """
    wiki_lookup: dict[tuple[int, str], dict] = {}
    if wiki_cache_dir is not None:
        for year in range(2008, 2027):
            if year == 2024:
                continue
            jf = wiki_cache_dir / f"{year}.json"
            if not jf.exists():
                continue
            payload = json.loads(jf.read_text(encoding="utf-8"))
            if "parse" not in payload:
                continue
            for rec in _extract_year_records(year, payload["parse"]["text"]["*"]):
                wiki_lookup[(year, rec["full_name"].lower())] = rec

    entries = db.scalars(
        select(AuctionPlayerEntry).options(
            joinedload(AuctionPlayerEntry.auction_event),
            joinedload(AuctionPlayerEntry.player),
        )
    ).all()

    updated = 0
    rtm_detected = 0
    usd_preserved = 0
    inr_verified = 0

    for entry in entries:
        year = entry.auction_event.auction_year
        key = (year, entry.player.full_name.lower())

        if year == 2024:
            # Preserve existing 2024 MIT records; record exact INR original currency/unit.
            entry.transaction_type = (
                "auction_unsold" if entry.auction_status == "UNSOLD" else "auction_purchase"
            )
            entry.original_currency = "INR"
            entry.original_price_unit = "INR"
            entry.original_base_price = (
                Decimal(entry.base_price_inr) if entry.base_price_inr is not None else None
            )
            entry.original_final_price = (
                Decimal(entry.final_price_inr) if entry.final_price_inr is not None else None
            )
            inr_verified += 1
            updated += 1
            continue

        wiki_rec = wiki_lookup.get(key)
        if wiki_rec is not None:
            entry.transaction_type = wiki_rec["transaction_type"]
            entry.original_currency = wiki_rec["original_currency"]
            entry.original_price_unit = wiki_rec["original_price_unit"]
            entry.original_base_price = wiki_rec["original_base_price"]
            entry.original_final_price = wiki_rec["original_final_price"]
            if wiki_rec["transaction_type"] == "rtm_purchase":
                rtm_detected += 1
            if wiki_rec["original_currency"] == "USD":
                # Guarantee INR columns stay NULL for USD years.
                entry.base_price_inr = None
                entry.final_price_inr = None
                usd_preserved += 1
            else:
                inr_verified += 1
            updated += 1
        elif entry.transaction_type == "unknown":
            if entry.auction_status == "SOLD":
                entry.transaction_type = "auction_purchase"
            elif entry.auction_status == "UNSOLD":
                entry.transaction_type = "auction_unsold"
            elif entry.auction_status == "WITHDRAWN":
                entry.transaction_type = "auction_withdrawn"
            updated += 1

    db.commit()
    return {
        "audited_total": len(entries),
        "updated": updated,
        "rtm_detected": rtm_detected,
        "usd_preserved": usd_preserved,
        "inr_verified": inr_verified,
    }


if __name__ == "__main__":
    import sys

    cache_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    with get_session_factory()() as session:
        summary = backfill_audited_auction_metadata(session, cache_dir)
        print(summary)
