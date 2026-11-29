from datetime import date
from decimal import Decimal
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.session import get_session_factory
from app.ingestion.schemas import DataSourceInput, ImportJobReport
from app.ingestion.service import HistoricalIngestionService
from app.models import AuctionEvent, AuctionPlayerEntry

COUNTRY_CODE_MAP = {
    "india": "IN",
    "australia": "AU",
    "england": "GB",
    "scotland": "GB",
    "south africa": "ZA",
    "new zealand": "NZ",
    "west indies": "WI",
    "sri lanka": "LK",
    "pakistan": "PK",
    "bangladesh": "BD",
    "afghanistan": "AF",
    "ireland": "IE",
    "netherlands": "NL",
    "zimbabwe": "ZW",
    "nepal": "NP",
    "singapore": "SG",
    "namibia": "NA",
    "united arab emirates": "AE",
    "uae": "AE",
    "united states": "US",
    "usa": "US",
    "canada": "CA",
    "hong kong": "HK",
    "oman": "OM",
}

WIKI_TEAM_CODE_MAP = {
    "chennai super kings": "CSK",
    "mumbai indians": "MI",
    "royal challengers bangalore": "RCB",
    "royal challengers bengaluru": "RCB",
    "kolkata knight riders": "KKR",
    "rajasthan royals": "RR",
    "delhi daredevils": "DD",
    "delhi capitals": "DC",
    "kings xi punjab": "KXIP",
    "punjab kings": "PBKS",
    "deccan chargers": "DCH",
    "sunrisers hyderabad": "SRH",
    "kochi tuskers kerala": "KTK",
    "pune warriors": "PWI",
    "pune warriors india": "PWI",
    "rising pune supergiant": "RPS",
    "rising pune supergiants": "RPS",
    "gujarat lions": "GL",
    "gujarat titans": "GT",
    "lucknow super giants": "LSG",
}

WIKI_ROLE_MAP = {
    "batsman": "batter",
    "batter": "batter",
    "bowler": "bowler",
    "all-rounder": "all_rounder",
    "all rounder": "all_rounder",
    "allrounder": "all_rounder",
    "wicketkeeper": "wicket_keeper",
    "wicket-keeper": "wicket_keeper",
    "wicket keeper": "wicket_keeper",
    "wicketkeeper-batsman": "wicket_keeper",
    "wicket-keeper batter": "wicket_keeper",
}

EVENT_TYPE_BY_YEAR = {
    2008: ("IPL 2008 Inaugural Player Auction", "inaugural_auction"),
    2011: ("IPL 2011 Mega Auction", "mega_auction"),
    2014: ("IPL 2014 Mega Auction", "mega_auction"),
    2018: ("IPL 2018 Mega Auction", "mega_auction"),
    2022: ("IPL 2022 Mega Auction", "mega_auction"),
    2025: ("IPL 2025 Mega Auction", "mega_auction"),
}


class WikiTableGridParser(HTMLParser):
    """Parse MediaWiki HTML wikitables while expanding rowspan and colspan attributes."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._in_table = False
        self._in_tr = False
        self._in_cell = False
        self._skip_depth = 0
        self._rows: list[list[tuple[str, int, int]]] = []
        self._cur_row: list[tuple[str, int, int]] = []
        self._cell_buf: list[str] = []
        self._cell_attrs: dict[str, str | None] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_d = dict(attrs)
        if tag == "table" and "wikitable" in (attrs_d.get("class") or ""):
            self._in_table = True
            self._rows = []
        elif self._in_table and tag == "style":
            self._skip_depth += 1
        elif self._in_table and tag == "tr":
            self._in_tr = True
            self._cur_row = []
        elif self._in_tr and tag in ("th", "td"):
            self._in_cell = True
            self._cell_buf = []
            self._cell_attrs = attrs_d

    def handle_endtag(self, tag: str) -> None:
        if tag == "style" and self._skip_depth > 0:
            self._skip_depth -= 1
        elif tag == "table" and self._in_table:
            self._in_table = False
            self.tables.append(self._expand_grid(self._rows))
        elif tag == "tr" and self._in_tr:
            self._in_tr = False
            if self._cur_row:
                self._rows.append(self._cur_row)
        elif tag in ("th", "td") and self._in_cell:
            self._in_cell = False
            txt = re.sub(r"\[\d+\]|\[a\]|\[b\]|\[c\]", "", "".join(self._cell_buf))
            txt = re.sub(r"\s+", " ", txt).strip()
            rs = int(self._cell_attrs.get("rowspan") or 1)
            cs = int(self._cell_attrs.get("colspan") or 1)
            self._cur_row.append((txt, rs, cs))

    def handle_data(self, data: str) -> None:
        if self._in_cell and self._skip_depth == 0:
            self._cell_buf.append(data)

    @staticmethod
    def _expand_grid(raw_rows: list[list[tuple[str, int, int]]]) -> list[list[str]]:
        grid: list[list[str]] = []
        spans: dict[tuple[int, int], str] = {}
        for r_idx, row in enumerate(raw_rows):
            out_row: list[str] = []
            c_idx = 0
            for txt, rs, cs in row:
                while (r_idx, c_idx) in spans:
                    out_row.append(spans.pop((r_idx, c_idx)))
                    c_idx += 1
                for dc in range(cs):
                    for dr in range(rs):
                        if dr == 0:
                            out_row.append(txt)
                        else:
                            spans[(r_idx + dr, c_idx + dc)] = txt
                c_idx += cs
            while (r_idx, c_idx) in spans:
                out_row.append(spans.pop((r_idx, c_idx)))
                c_idx += 1
            grid.append(out_row)
        return grid


def _clean_player_name(raw_name: str) -> str:
    cleaned = re.sub(r"[†*#]+", "", raw_name)
    cleaned = re.sub(r"\s*\([^)]*\)$", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _parse_lakhs_value(raw_value: str | None) -> Decimal | None:
    if not raw_value:
        return None
    cleaned = raw_value.replace(",", "").strip()
    if "$" in cleaned or "usd" in cleaned.lower():
        return None
    match = re.search(r"(\d+(?:\.\d+)?)", cleaned)
    if not match:
        return None
    return Decimal(match.group(1))


def _parse_usd_value(raw_value: str | None) -> Decimal | None:
    if not raw_value:
        return None
    cleaned = raw_value.replace(",", "").strip()
    if "₹" in cleaned or "lakh" in cleaned.lower() or "lac" in cleaned.lower():
        return None
    match = re.search(r"(\d+(?:\.\d+)?)", cleaned)
    if not match:
        return None
    return Decimal(match.group(1))


def _parse_lakhs_to_inr(raw_value: str | None) -> int | None:
    val = _parse_lakhs_value(raw_value)
    if val is None:
        return None
    return int(val * Decimal(100_000))


def _is_auction_player_table(headers: list[str]) -> bool:
    joined = " | ".join(h.lower() for h in headers)
    has_player_col = any(h in headers_lower for headers_lower in [joined] for h in ("player", "name"))
    has_bid_or_base = any(
        k in joined for k in ("winning bid", "auctioned price", "sold price", "base price", "reserve price")
    )
    is_summary_or_replacement = any(
        k in joined for k in ("replacement", "funds remaining", "salary cap", "highest bid by the team")
    )
    return has_player_col and has_bid_or_base and not is_summary_or_replacement


def _extract_year_records(year: int, html_text: str) -> list[dict[str, Any]]:
    parser = WikiTableGridParser()
    parser.feed(html_text)

    event_name, event_type = EVENT_TYPE_BY_YEAR.get(
        year, (f"IPL {year} Player Auction", "mini_auction")
    )

    records: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    seq = 0

    for table in parser.tables:
        if len(table) < 2:
            continue
        headers = table[0]
        if not _is_auction_player_table(headers):
            continue

        hdr_lower = [h.lower() for h in headers]
        is_usd_table = any("us$" in h or "usd" in h for h in hdr_lower) or (year <= 2013)
        is_lakhs_table = any("lakh" in h or "lac" in h for h in hdr_lower)

        def _find_col(*candidates: str) -> int | None:
            for idx, col in enumerate(hdr_lower):
                if any(cand in col for cand in candidates):
                    return idx
            return None

        name_col = _find_col("name", "player")
        nat_col = _find_col("country", "nationality", "nat")
        role_col = _find_col("playing role", "speciality", "role")
        base_col = _find_col("base price", "reserve price")
        sold_col = _find_col("winning bid", "auctioned price", "sold price")
        team_col = None
        for idx, col in enumerate(hdr_lower):
            if col in {"team", "franchise"} or col == f"ipl {year} team" or col == f"{year} ipl team":
                team_col = idx
                break

        if name_col is None or team_col is None:
            continue

        for row in table[1:]:
            if len(row) <= max(name_col, team_col):
                continue
            raw_name = row[name_col]
            if not raw_name or raw_name.lower().startswith("set "):
                continue
            player_name = _clean_player_name(raw_name)
            if not player_name or player_name.lower() in {"total", "player", "name"}:
                continue

            raw_team_cell = row[team_col]
            is_rtm = bool(re.search(r"\[rtm\]", raw_team_cell, flags=re.I))
            team_raw = re.sub(r"\[[^\]]*\]", "", raw_team_cell).strip()
            team_lower = team_raw.lower()
            is_unsold = "unsold" in team_lower or (
                sold_col is not None
                and sold_col < len(row)
                and "unsold" in row[sold_col].lower()
            )
            franchise_code = None if is_unsold else WIKI_TEAM_CODE_MAP.get(team_lower)
            if not is_unsold and franchise_code is None:
                continue

            name_key = player_name.lower()
            if name_key in seen_names:
                continue
            seen_names.add(name_key)
            seq += 1

            nat_code = None
            if nat_col is not None and nat_col < len(row):
                nat_code = COUNTRY_CODE_MAP.get(row[nat_col].strip().lower())

            role_val = None
            if role_col is not None and role_col < len(row):
                role_val = WIKI_ROLE_MAP.get(row[role_col].strip().lower())

            base_inr = None
            final_inr = None
            orig_currency = None
            orig_unit = None
            orig_base = None
            orig_final = None

            if is_usd_table:
                orig_currency = "USD"
                orig_unit = "USD_THOUSANDS" if year == 2008 else "USD"
                if base_col is not None and base_col < len(row):
                    orig_base = _parse_usd_value(row[base_col])
                if not is_unsold and sold_col is not None and sold_col < len(row):
                    orig_final = _parse_usd_value(row[sold_col])
            elif is_lakhs_table:
                orig_currency = "INR"
                orig_unit = "INR_LAKHS"
                if base_col is not None and base_col < len(row):
                    orig_base = _parse_lakhs_value(row[base_col])
                    base_inr = _parse_lakhs_to_inr(row[base_col])
                if not is_unsold and sold_col is not None and sold_col < len(row):
                    orig_final = _parse_lakhs_value(row[sold_col])
                    final_inr = _parse_lakhs_to_inr(row[sold_col])

            if is_unsold:
                tx_type = "auction_unsold"
            elif is_rtm:
                tx_type = "rtm_purchase"
            else:
                tx_type = "auction_purchase"

            records.append(
                {
                    "season_edition_code": f"ipl_{year}",
                    "event_name": event_name,
                    "event_type": event_type,
                    "full_name": player_name,
                    "nationality_code": nat_code,
                    "player_category": role_val,
                    "base_price_inr": base_inr,
                    "auction_status": "UNSOLD" if is_unsold else "SOLD",
                    "final_price_inr": None if is_unsold else final_inr,
                    "winning_franchise_code": franchise_code,
                    "sequence_number": seq,
                    "transaction_type": tx_type,
                    "original_currency": orig_currency,
                    "original_price_unit": orig_unit,
                    "original_base_price": orig_base,
                    "original_final_price": None if is_unsold else orig_final,
                    "source_status": "PARTIALLY_VERIFIED",
                }
            )

    return records


def import_wikipedia_auction_archive(
    db: Session,
    cache_dir: Path,
    skip_years_with_existing_entries: bool = True,
    access_date: date | None = None,
) -> list[ImportJobReport]:
    """Import CC BY-SA 4.0 Wikipedia IPL auction tables (2008-2026) while preserving existing years."""
    service = HistoricalIngestionService(db)
    source = DataSourceInput(
        source_name="Wikipedia IPL Auction & Personnel Changes Archive (CC BY-SA 4.0)",
        source_url="https://en.wikipedia.org/wiki/List_of_Indian_Premier_League_personnel_changes",
        publisher="Wikipedia Contributors",
        license_information="Creative Commons Attribution-ShareAlike 4.0 (CC BY-SA 4.0)",
        access_date=access_date or date.today(),
        reliability_status="PARTIALLY_VERIFIED",
    )

    existing_years = {
        int(row[0])
        for row in db.execute(
            select(AuctionEvent.auction_year)
            .join(AuctionPlayerEntry, AuctionPlayerEntry.auction_event_id == AuctionEvent.id)
            .group_by(AuctionEvent.auction_year)
            .having(func.count(AuctionPlayerEntry.id) > 0)
        ).all()
    }

    reports: list[ImportJobReport] = []
    for year in range(2008, 2027):
        if skip_years_with_existing_entries and year in existing_years:
            continue
        json_file = cache_dir / f"{year}.json"
        if not json_file.exists():
            continue
        payload = json.loads(json_file.read_text(encoding="utf-8"))
        if "parse" not in payload:
            continue
        records = _extract_year_records(year, payload["parse"]["text"]["*"])
        if not records:
            continue
        report = service.import_auction_entries(
            records=records,
            source_input=source,
            dataset_name=f"wikipedia_ipl_auction_{year}.json",
        )
        reports.append(report)

    return reports


if __name__ == "__main__":
    import sys

    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m app.ingestion.wikipedia_auctions <wiki_cache_dir>")
    with get_session_factory()() as session:
        reps = import_wikipedia_auction_archive(session, Path(sys.argv[1]))
        for r in reps:
            print(f"{r.dataset_name}: processed={r.records_processed} created={r.records_created} updated={r.records_updated} rejected={r.records_rejected}")
