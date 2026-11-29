from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.models import AuctionEvent, AuctionPlayerEntry, DataSource, Season
from app.schemas import (
    AuctionCompletenessReportResponse,
    DataSourceSummary,
    YearAuctionCompletenessItem,
)

NON_AUCTION_MOVEMENTS = {"retained", "traded", "replacement_signing", "other_movement"}


def build_auction_completeness_report(db: Session) -> AuctionCompletenessReportResponse:
    """Compute a year-by-year (2008-2027) auction completeness, movement, and currency audit."""
    seasons = db.scalars(select(Season).order_by(Season.year.asc())).all()
    all_sources = db.scalars(select(DataSource).order_by(DataSource.source_name.asc())).all()
    sources_by_id = {s.id: DataSourceSummary.model_validate(s) for s in all_sources}

    status_rows = db.execute(
        select(
            AuctionEvent.auction_year,
            AuctionPlayerEntry.auction_status,
            AuctionPlayerEntry.source_status,
            AuctionPlayerEntry.transaction_type,
            AuctionPlayerEntry.original_currency,
            func.count(AuctionPlayerEntry.id),
        )
        .join(AuctionPlayerEntry, AuctionPlayerEntry.auction_event_id == AuctionEvent.id)
        .group_by(
            AuctionEvent.auction_year,
            AuctionPlayerEntry.auction_status,
            AuctionPlayerEntry.source_status,
            AuctionPlayerEntry.transaction_type,
            AuctionPlayerEntry.original_currency,
        )
    ).all()

    year_source_rows = db.execute(
        select(AuctionEvent.auction_year, AuctionPlayerEntry.source_id)
        .join(AuctionPlayerEntry, AuctionPlayerEntry.auction_event_id == AuctionEvent.id)
        .where(AuctionPlayerEntry.source_id.is_not(None))
        .distinct()
    ).all()

    by_year_auction_status: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    by_year_verify_status: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    by_year_tx_type: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    by_year_currency: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    by_year_confirmed_purchases: dict[int, int] = defaultdict(int)
    by_year_total: dict[int, int] = defaultdict(int)
    by_year_sources: dict[int, list[DataSourceSummary]] = defaultdict(list)

    for year, a_status, v_status, tx_type, orig_curr, count in status_rows:
        cnt = int(count)
        by_year_total[year] += cnt
        by_year_auction_status[year][a_status] += cnt
        by_year_verify_status[year][v_status] += cnt
        by_year_tx_type[year][tx_type] += cnt
        if orig_curr:
            by_year_currency[year][orig_curr] += cnt
        if a_status == "SOLD" and tx_type in {"auction_purchase", "rtm_purchase"}:
            by_year_confirmed_purchases[year] += cnt

    for year, src_id in year_source_rows:
        if src_id in sources_by_id:
            by_year_sources[year].append(sources_by_id[src_id])

    items: list[YearAuctionCompletenessItem] = []
    years_with_data: list[int] = []
    years_missing_unsold: list[int] = []
    provisional_years: list[int] = []

    for season in seasons:
        yr = season.year
        mode_code = "vintage" if yr <= 2017 else "fiery"
        reg = by_year_total.get(yr, 0)
        sold = by_year_auction_status[yr].get("SOLD", 0)
        unsold = by_year_auction_status[yr].get("UNSOLD", 0)
        withdrawn = by_year_auction_status[yr].get("WITHDRAWN", 0)
        not_sold = by_year_auction_status[yr].get("NOT_SOLD", 0)
        unknown = by_year_auction_status[yr].get("UNKNOWN", 0)

        verified = by_year_verify_status[yr].get("VERIFIED", 0)
        partial = by_year_verify_status[yr].get("PARTIALLY_VERIFIED", 0)
        unverified = by_year_verify_status[yr].get("UNVERIFIED", 0)

        confirmed_purchases = by_year_confirmed_purchases.get(yr, 0)
        rtm_purchases = by_year_tx_type[yr].get("rtm_purchase", 0)
        non_auction = sum(by_year_tx_type[yr].get(t, 0) for t in NON_AUCTION_MOVEMENTS)
        inr_entries = by_year_currency[yr].get("INR", 0)
        usd_entries = by_year_currency[yr].get("USD", 0)

        if season.status == "provisional":
            provisional_years.append(yr)
        if reg > 0:
            years_with_data.append(yr)
        if season.status != "provisional" and unsold == 0:
            years_missing_unsold.append(yr)

        if season.status == "provisional" and reg == 0:
            missing_status = "PROVISIONAL_YEAR"
        elif reg == 0:
            missing_status = "MISSING"
        elif verified == reg and sold > 0 and unsold > 0:
            missing_status = "COMPLETE_VERIFIED_POOL"
        elif unverified == reg:
            missing_status = "UNVERIFIED_RECORDS"
        elif sold > 0 and unsold == 0:
            missing_status = "PARTIAL_SOLD_ONLY"
        else:
            missing_status = "PARTIAL_SOLD_AND_UNSOLD"

        items.append(
            YearAuctionCompletenessItem(
                year=yr,
                edition_code=season.edition_code,
                mode_code=mode_code,
                season_status=season.status,
                data_status=season.data_status,
                registered_players=reg,
                sold_count=sold,
                unsold_count=unsold,
                withdrawn_count=withdrawn,
                not_sold_count=not_sold,
                unknown_count=unknown,
                verified_count=verified,
                partially_verified_count=partial,
                unverified_count=unverified,
                confirmed_auction_purchases=confirmed_purchases,
                rtm_purchases=rtm_purchases,
                non_auction_movements=non_auction,
                inr_entries=inr_entries,
                usd_entries=usd_entries,
                missing_data_status=missing_status,
                sources=sorted(by_year_sources.get(yr, []), key=lambda s: s.source_name),
            )
        )

    return AuctionCompletenessReportResponse(
        total_years=len(items),
        total_registered_players=sum(i.registered_players for i in items),
        total_sold=sum(i.sold_count for i in items),
        total_unsold=sum(i.unsold_count for i in items),
        total_withdrawn=sum(i.withdrawn_count for i in items),
        total_confirmed_auction_purchases=sum(i.confirmed_auction_purchases for i in items),
        total_rtm_purchases=sum(i.rtm_purchases for i in items),
        total_non_auction_movements=sum(i.non_auction_movements for i in items),
        total_inr_entries=sum(i.inr_entries for i in items),
        total_usd_entries=sum(i.usd_entries for i in items),
        total_verified=sum(i.verified_count for i in items),
        total_partially_verified=sum(i.partially_verified_count for i in items),
        total_unverified=sum(i.unverified_count for i in items),
        years_with_auction_data=years_with_data,
        years_missing_full_unsold_pool=years_missing_unsold,
        provisional_years=provisional_years,
        all_sources=list(sources_by_id.values()),
        years=items,
    )


if __name__ == "__main__":
    with get_session_factory()() as session:
        rep = build_auction_completeness_report(session)
        print(rep.model_dump_json(indent=2))
