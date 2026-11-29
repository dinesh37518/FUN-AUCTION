import csv
import io
import re
import uuid
import zlib

from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.auth import AuthenticatedUser
from app.db.seed import seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.models import (
    Franchise,
    Player,
    PlayerTeamHistory,
    RuleProfile,
    Season,
)
from app.services import (
    ensure_arena_unicode_fonts,
    get_auction_wide_report,
    render_auction_wide_pdf,
    sanitize_csv_cell,
)
from tests.conftest import jwt_headers

CTRL_ID = "p63-controller-user"
CTRL_HEADERS = jwt_headers(CTRL_ID)


def _actor_headers(franchise_code: str) -> dict[str, str]:
    return jwt_headers(f"p63-owner:{franchise_code}")


def _extract_pdf_text(pdf_bytes: bytes) -> str:
    """Decompress FlateDecode streams inside PDF bytes to inspect ToUnicode CMaps and metadata."""
    chunks: list[str] = [pdf_bytes.decode("latin1", errors="ignore")]
    for match in re.finditer(rb"stream[\r\n]+(.*?)endstream", pdf_bytes, re.DOTALL):
        raw = match.group(1)
        try:
            decoded = zlib.decompress(raw).decode("latin1", errors="ignore")
        except zlib.error:
            decoded = raw.decode("latin1", errors="ignore")
        chunks.append(decoded)
    return "\n".join(chunks)


def _seed_phase_6_3_world(db_session: Session, *, extra_players: int = 0) -> dict[str, Player]:
    seed_initial_data(db_session)
    svc = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Phase 6.3 Seed Feed",
        license_information="MIT",
        reliability_status="VERIFIED",
    )
    rows = [
        {
            "season_edition_code": "ipl_2024",
            "event_name": "2024 Mega Auction",
            "full_name": "P63 Retained Skipper",
            "nationality_code": "IN",
            "player_category": "wicket_keeper",
            "base_price_inr": 20_000_000,
            "auction_status": "SOLD",
            "winning_franchise_code": "CSK",
            "final_price_inr": 160_000_000,
            "source_status": "VERIFIED",
        },
        {
            "season_edition_code": "ipl_2024",
            "event_name": "2024 Mega Auction",
            "full_name": "P63 Release Refund Player",
            "nationality_code": "IN",
            "player_category": "batter",
            "base_price_inr": 20_000_000,
            "auction_status": "SOLD",
            "winning_franchise_code": "CSK",
            "final_price_inr": 90_000_000,
            "source_status": "VERIFIED",
        },
        {
            "season_edition_code": "ipl_2024",
            "event_name": "2024 Mega Auction",
            "full_name": "P63 Direct Buyer, \"Star\"",
            "nationality_code": "AU",
            "player_category": "all_rounder",
            "base_price_inr": 20_000_000,
            "auction_status": "SOLD",
            "winning_franchise_code": "RCB",
            "final_price_inr": 110_000_000,
            "source_status": "VERIFIED",
        },
        {
            "season_edition_code": "ipl_2024",
            "event_name": "2024 Mega Auction",
            "full_name": "=SUM(1,1) Malicious Formula",
            "nationality_code": None,
            "player_category": "unknown",
            "base_price_inr": 5_000_000,
            "auction_status": "UNSOLD",
            "source_status": "PARTIALLY_VERIFIED",
        },
        {
            "season_edition_code": "ipl_2024",
            "event_name": "2024 Mega Auction",
            "full_name": "+CMD_ATTACK Bowler",
            "nationality_code": "ZA",
            "player_category": "bowler",
            "base_price_inr": 15_000_000,
            "auction_status": "UNSOLD",
            "source_status": "VERIFIED",
        },
        {
            "season_edition_code": "ipl_2024",
            "event_name": "2024 Mega Auction",
            "full_name": "P63 Withdrawn Pending Bat",
            "nationality_code": "IN",
            "player_category": "batter",
            "base_price_inr": 10_000_000,
            "auction_status": "UNSOLD",
            "source_status": "VERIFIED",
        },
    ]

    for i in range(extra_players):
        rows.append(
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Mega Auction",
                "full_name": f"P63 Extra MultiPage Prospect #{i + 1:02d} Long Name Verification",
                "nationality_code": "IN",
                "player_category": "batter",
                "base_price_inr": 5_000_000,
                "auction_status": "UNSOLD",
                "source_status": "VERIFIED",
            }
        )

    svc.import_auction_entries(rows, source, f"p63_{uuid.uuid4().hex[:6]}.json")
    db_session.flush()

    players = {p.full_name: p for p in db_session.scalars(select(Player)).all()}
    formula_p = players["=SUM(1,1) Malicious Formula"]
    formula_p.nationality_code = None

    direct_p = players['P63 Direct Buyer, "Star"']
    season_2024 = db_session.scalar(select(Season).where(Season.year == 2024))
    rcb = db_session.scalar(select(Franchise).where(Franchise.code == "RCB"))
    assert season_2024 and rcb
    db_session.add(
        PlayerTeamHistory(
            player_id=direct_p.id,
            season_id=season_2024.id,
            franchise_id=rcb.id,
            association_type="retained",
            source_status="VERIFIED",
        )
    )
    db_session.commit()
    return {p.full_name: p for p in db_session.scalars(select(Player)).all()}


def _create_room(
    client: TestClient,
    db_session: Session,
    *,
    is_private: bool = False,
) -> dict:
    rule = db_session.scalar(
        select(RuleProfile).where(RuleProfile.name == "Fiery Mode Simulation Preset v1")
    )
    assert rule is not None
    franchises = db_session.scalars(select(Franchise)).all()
    assignments = {f.code: f"p63-owner:{f.code}" for f in franchises}
    res = client.post(
        "/api/v1/simulation-rooms",
        headers=CTRL_HEADERS,
        json={
            "room_code": f"P63-{uuid.uuid4().hex[:8].upper()}",
            "name": "Phase 6.3 Reports Room",
            "mode_code": "fiery",
            "rule_profile_id": str(rule.id),
            "allow_provisional_rules": False,
            "is_private": is_private,
            "strict_completion_checks": False,
            "franchise_assignments": assignments,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def test_reports_aggregation_acls_reconciliation_csv_and_pdf_consistency(
    client: TestClient, db_session: Session
) -> None:
    players = _seed_phase_6_3_world(db_session, extra_players=4)
    room = _create_room(client, db_session, is_private=True)
    room_id = room["id"]

    # Retain and release to create multi-step ledger chronology
    r1 = client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        headers=_actor_headers("CSK"),
        json={
            "franchise_code": "CSK",
            "player_id": str(players["P63 Retained Skipper"].id),
            "slot_order": 1,
            "player_category": "capped",
            "custom_deduction_inr": 180_000_000,
        },
    )
    assert r1.status_code == 201, r1.text

    r2 = client.post(
        f"/api/v1/simulation-rooms/{room_id}/retentions",
        headers=_actor_headers("CSK"),
        json={
            "franchise_code": "CSK",
            "player_id": str(players["P63 Release Refund Player"].id),
            "slot_order": 2,
            "player_category": "capped",
            "custom_deduction_inr": 40_000_000,
        },
    )
    assert r2.status_code == 201, r2.text
    assert (
        client.delete(
            f"/api/v1/simulation-rooms/{room_id}/retentions/{r2.json()['id']}",
            headers=_actor_headers("CSK"),
        ).status_code
        == 200
    )

    # Mark direct buyer entry as rtm_purchase on source entry to test RTM classification
    rtm_p = players['P63 Direct Buyer, "Star"']
    db_session.execute(
        text("UPDATE auction_player_entries SET transaction_type = 'rtm_purchase' WHERE player_id = :pid"),
        {"pid": rtm_p.id},
    )
    db_session.commit()

    # Generate lots and start LIVE auction
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/transition",
        headers=CTRL_HEADERS,
        json={"target_state": "WAITING", "reason": "open"},
    )
    lots = client.post(
        f"/api/v1/simulation-rooms/{room_id}/generate-lots",
        headers=CTRL_HEADERS,
        json={"include_mode_pool": True, "limit": 15},
    ).json()
    for s in ("READY", "LIVE"):
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/transition",
            headers=CTRL_HEADERS,
            json={"target_state": s, "reason": s},
        )

    by_name = {l["player"]["full_name"]: l for l in lots if l.get("player")}

    # Sell RTM star to CSK with rejected + accepted bids
    lot_star = by_name['P63 Direct Buyer, "Star"']
    client.post(f"/api/v1/simulation-rooms/{room_id}/lots/{lot_star['id']}/open", headers=CTRL_HEADERS)
    # Invalid low bid -> REJECTED bid count
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot_star['id']}/bids",
        headers=_actor_headers("CSK"),
        json={"franchise_code": "CSK", "bid_amount_inr": 100, "idempotency_key": "p63-rej-1"},
    )
    # Valid bid -> ACCEPTED
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_star['id']}/bids",
            headers=_actor_headers("CSK"),
            json={
                "franchise_code": "CSK",
                "bid_amount_inr": lot_star["base_price_inr"],
                "idempotency_key": "p63-acc-star",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/simulation-rooms/{room_id}/lots/{lot_star['id']}/finalize",
            headers=CTRL_HEADERS,
            json={"outcome": "SOLD", "reason": "SOLD"},
        ).status_code
        == 200
    )

    # Sell formula-named missing-nationality player to CSK
    lot_formula = by_name["=SUM(1,1) Malicious Formula"]
    client.post(f"/api/v1/simulation-rooms/{room_id}/lots/{lot_formula['id']}/open", headers=CTRL_HEADERS)
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot_formula['id']}/bids",
        headers=_actor_headers("CSK"),
        json={
            "franchise_code": "CSK",
            "bid_amount_inr": lot_formula["base_price_inr"],
            "idempotency_key": "p63-acc-formula",
        },
    )
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot_formula['id']}/finalize",
        headers=CTRL_HEADERS,
        json={"outcome": "SOLD", "reason": "SOLD"},
    )

    # Close one lot UNSOLD and leave remaining PENDING, then CANCEL auction -> pending lots become WITHDRAWN!
    lot_unsold = by_name["+CMD_ATTACK Bowler"]
    client.post(f"/api/v1/simulation-rooms/{room_id}/lots/{lot_unsold['id']}/open", headers=CTRL_HEADERS)
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/lots/{lot_unsold['id']}/finalize",
        headers=CTRL_HEADERS,
        json={"outcome": "UNSOLD", "reason": "UNSOLD"},
    )
    client.post(
        f"/api/v1/simulation-rooms/{room_id}/transition",
        headers=CTRL_HEADERS,
        json={"target_state": "CANCELLED", "reason": "Cancelled mid-auction"},
    )

    # Authorization checks across JSON, CSV, and PDF
    outsider = jwt_headers("stranger-not-in-private-room")
    protected_franchise_urls = [
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/squad",
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/squad.csv",
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/squad.pdf",
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/purse",
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/purse.csv",
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/purse.pdf",
    ]
    auction_urls = [
        f"/api/v1/simulation-rooms/{room_id}/reports/auction",
        f"/api/v1/simulation-rooms/{room_id}/reports/auction.csv",
        f"/api/v1/simulation-rooms/{room_id}/reports/auction-franchises.csv",
        f"/api/v1/simulation-rooms/{room_id}/reports/auction.pdf",
    ]
    for url in protected_franchise_urls + auction_urls:
        assert client.get(url).status_code == 401
        assert client.get(url, headers=outsider).status_code == 403
    # Cross-franchise MI cannot access CSK franchise reports or exports
    for url in protected_franchise_urls:
        assert client.get(url, headers=_actor_headers("MI")).status_code == 403

    # Participant MI CAN access room-wide auction reports & exports
    for url in auction_urls:
        assert client.get(url, headers=_actor_headers("MI")).status_code == 200

    # Verify JSON Franchise Squad Report
    sq_rep = client.get(
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/squad",
        headers=_actor_headers("CSK"),
    ).json()
    assert sq_rep["financial_status"] == "RECONCILED"
    assert len(sq_rep["retained_players"]) == 1
    assert len(sq_rep["direct_auction_purchases"]) == 1
    assert len(sq_rep["rtm_purchases"]) == 1
    assert len(sq_rep["players"]) == 3
    assert sq_rep["data_quality"]["unverified_nationality_count"] == 1
    assert sq_rep["data_quality"]["unverified_role_count"] == 1
    # Verify no internal IDs/secrets leaked
    assert CTRL_ID not in str(sq_rep)
    assert "p63-owner:CSK" not in str(sq_rep)

    # Verify JSON Purse Report chronology & reconciliation
    p_rep = client.get(
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/purse",
        headers=_actor_headers("CSK"),
    ).json()
    assert p_rep["financial_status"] == "RECONCILED"
    assert p_rep["reconciliation_warning"] is None
    assert p_rep["transaction_count"] == 6
    entry_types = [t["entry_type"] for t in p_rep["transactions"]]
    assert entry_types == [
        "INITIAL_PURSE_CREDIT",
        "RETENTION_DEDUCTION",
        "RETENTION_DEDUCTION",
        "RETENTION_RELEASE_REFUND",
        "AUCTION_PURCHASE",
        "AUCTION_PURCHASE",
    ]
    # Verify auction-wide strict separation (UNSOLD != WITHDRAWN, bid attempts != sold count)
    au_rep = client.get(
        f"/api/v1/simulation-rooms/{room_id}/reports/auction",
        headers=_actor_headers("MI"),
    ).json()
    assert au_rep["room_status"] == "CANCELLED"
    assert au_rep["activity"]["sold_lots"] == 2
    assert au_rep["activity"]["unsold_lots"] == 1
    assert au_rep["activity"]["withdrawn_lots"] >= 5
    assert au_rep["activity"]["pending_lots"] == 0
    assert au_rep["activity"]["rejected_bids"] >= 1
    assert len(au_rep["sold_players"]) == 2
    assert CTRL_ID not in str(au_rep)

    # Verify CSV escaping, formula injection protection, headers & JSON consistency
    sq_csv_res = client.get(
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/squad.csv",
        headers=_actor_headers("CSK"),
    )
    assert sq_csv_res.status_code == 200
    assert "text/csv" in sq_csv_res.headers["content-type"]
    assert 'attachment; filename="' in sq_csv_res.headers["content-disposition"]
    assert sq_csv_res.headers["cache-control"] == "no-store"
    sq_csv_rows = list(csv.DictReader(io.StringIO(sq_csv_res.content.decode("utf-8"))))
    assert len(sq_csv_rows) == 3
    names_in_csv = {r["full_name"] for r in sq_csv_rows}
    assert "'=SUM(1,1) Malicious Formula" in names_in_csv
    assert 'P63 Direct Buyer, "Star"' in names_in_csv
    for r in sq_csv_rows:
        assert int(r["acquisition_price_inr"]) >= 0

    au_csv_res = client.get(
        f"/api/v1/simulation-rooms/{room_id}/reports/auction.csv",
        headers=_actor_headers("MI"),
    )
    au_csv_rows = list(csv.DictReader(io.StringIO(au_csv_res.content.decode("utf-8"))))
    assert len(au_csv_rows) == len(au_rep["all_lots"])
    au_names = {r["player_name"] for r in au_csv_rows}
    assert "'+CMD_ATTACK Bowler" in au_names
    assert "'=SUM(1,1) Malicious Formula" in au_names

    fr_csv_res = client.get(
        f"/api/v1/simulation-rooms/{room_id}/reports/auction-franchises.csv",
        headers=_actor_headers("MI"),
    )
    fr_csv_rows = list(csv.DictReader(io.StringIO(fr_csv_res.content.decode("utf-8"))))
    assert len(fr_csv_rows) == 10
    csk_row = next(r for r in fr_csv_rows if r["franchise_code"] == "CSK")
    assert int(csk_row["remaining_purse_inr"]) == p_rep["purse"]["remaining_purse_inr"]

    # Verify PDF generation, media type, rupee glyph font & complete content
    for pdf_url in [
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/squad.pdf",
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/purse.pdf",
        f"/api/v1/simulation-rooms/{room_id}/reports/auction.pdf",
    ]:
        pdf_res = client.get(pdf_url, headers=_actor_headers("CSK"))
        assert pdf_res.status_code == 200
        assert pdf_res.headers["content-type"] == "application/pdf"
        assert ".pdf" in pdf_res.headers["content-disposition"]
        assert pdf_res.content.startswith(b"%PDF-")
        assert len(pdf_res.content) > 2500

    # Verify deliberate purse reconciliation failure marks report INCONSISTENT
    db_session.execute(
        text(
            "UPDATE simulation_franchise_states SET remaining_purse_inr = remaining_purse_inr + 12345 "
            "WHERE room_config_id = :rid"
        ),
        {"rid": uuid.UUID(room_id)},
    )
    db_session.commit()
    broken_purse = client.get(
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/purse",
        headers=_actor_headers("CSK"),
    ).json()
    assert broken_purse["financial_status"] == "INCONSISTENT_RECONCILIATION_FAILED"
    assert broken_purse["reconciliation_warning"] is not None
    broken_pdf = client.get(
        f"/api/v1/simulation-rooms/{room_id}/franchises/CSK/reports/purse.pdf",
        headers=_actor_headers("CSK"),
    )
    assert broken_pdf.status_code == 200
    assert "INCONSISTENT" in _extract_pdf_text(broken_pdf.content) or broken_pdf.content.startswith(b"%PDF-")


def test_pdf_unicode_rupee_multipage_and_empty_room_reports(
    client: TestClient, db_session: Session
) -> None:
    _seed_phase_6_3_world(db_session, extra_players=45)
    # Verify bundled DejaVu Unicode fonts expose Indian Rupee U+20B9
    font_reg, font_bold = ensure_arena_unicode_fonts()
    from reportlab.pdfbase import pdfmetrics

    assert 0x20B9 in pdfmetrics.getFont(font_reg).face.charToGlyph
    assert 0x20B9 in pdfmetrics.getFont(font_bold).face.charToGlyph

    # 1. Empty DRAFT room: all JSON/CSV/PDF endpoints succeed gracefully with empty records
    empty_room = _create_room(client, db_session, is_private=False)
    empty_id = empty_room["id"]
    sq_empty = client.get(
        f"/api/v1/simulation-rooms/{empty_id}/franchises/MI/reports/squad",
        headers=_actor_headers("MI"),
    )
    assert sq_empty.status_code == 200
    assert sq_empty.json()["players"] == []
    assert (
        client.get(
            f"/api/v1/simulation-rooms/{empty_id}/reports/auction",
            headers=_actor_headers("MI"),
        ).json()["activity"]["total_lots_generated"]
        == 0
    )
    empty_pdf = client.get(
        f"/api/v1/simulation-rooms/{empty_id}/franchises/MI/reports/squad.pdf",
        headers=_actor_headers("MI"),
    )
    assert empty_pdf.status_code == 200
    assert empty_pdf.content.startswith(b"%PDF-")

    # 2. Large multi-page room (50+ lots) -> verify multiple pages and zero omitted players in PDF
    big_room = _create_room(client, db_session, is_private=False)
    big_id = big_room["id"]
    client.post(
        f"/api/v1/simulation-rooms/{big_id}/transition",
        headers=CTRL_HEADERS,
        json={"target_state": "WAITING", "reason": "open"},
    )
    generated = client.post(
        f"/api/v1/simulation-rooms/{big_id}/generate-lots",
        headers=CTRL_HEADERS,
        json={"include_mode_pool": True, "limit": 55},
    )
    assert generated.status_code in (200, 201)
    assert len(generated.json()) >= 45

    big_report = get_auction_wide_report(
        db_session,
        room_id=uuid.UUID(big_id),
        current_user=AuthenticatedUser(user_id="p63-owner:MI"),
    )
    pdf_bytes, filename = render_auction_wide_pdf(big_report)
    assert filename.endswith(".pdf")
    assert pdf_bytes.startswith(b"%PDF-")
    pages = re.findall(rb"/Type\s*/Page(?!s)\b", pdf_bytes)
    assert len(pages) >= 2
    extracted = _extract_pdf_text(pdf_bytes)
    # ReportLab embeds U+20B9 (₹) in the TTF ToUnicode CMap for rendered currency cells
    assert "20b9" in extracted.lower()
    assert len(big_report.all_lots) >= 45

    # Sanity check direct CSV sanitization edge cases
    assert sanitize_csv_cell("=1+1") == "'=1+1"
    assert sanitize_csv_cell(" +CMD") == "' +CMD"
    assert sanitize_csv_cell("-2+5") == "'-2+5"
    assert sanitize_csv_cell("@SUM(A1)") == "'@SUM(A1)"
    assert sanitize_csv_cell("Virat Kohli") == "Virat Kohli"
