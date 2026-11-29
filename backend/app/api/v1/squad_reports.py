import uuid

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.v1.rules import _handle_rule_error
from app.auth import AuthenticatedUser, get_current_user
from app.db.session import get_db
from app.schemas import (
    AuctionWideReportResponse,
    FranchisePurseReportResponse,
    FranchisePurseSummaryResponse,
    FranchisePurseTransactionsResponse,
    FranchiseSquadReportResponse,
    FranchiseSquadResponse,
    FranchiseSquadSummaryResponse,
    FranchiseSquadValidationResult,
)
from app.services import (
    RuleEngineError,
    export_auction_franchises_csv,
    export_auction_wide_results_csv,
    export_franchise_purse_csv,
    export_franchise_squad_csv,
    get_auction_wide_report,
    get_franchise_purse_report,
    get_franchise_purse_summary,
    get_franchise_purse_transactions,
    get_franchise_squad,
    get_franchise_squad_report,
    get_franchise_squad_summary,
    render_auction_wide_pdf,
    render_franchise_purse_pdf,
    render_franchise_squad_pdf,
    validate_franchise_squad,
)

router = APIRouter(tags=["squad-and-purse"])


@router.get(
    "/simulation-rooms/{room_id}/franchises/{franchise_code}/squad",
    response_model=FranchiseSquadResponse,
)
def get_franchise_squad_endpoint(
    room_id: uuid.UUID,
    franchise_code: str,
    search: str | None = Query(default=None),
    acquisition_type: str | None = Query(default=None),
    role: str | None = Query(default=None),
    nationality_filter: str | None = Query(default=None),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FranchiseSquadResponse:
    try:
        return get_franchise_squad(
            db,
            room_id=room_id,
            franchise_code=franchise_code,
            current_user=current_user,
            search=search,
            acquisition_type=acquisition_type,
            role=role,
            nationality_filter=nationality_filter,
        )
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/franchises/{franchise_code}/squad/summary",
    response_model=FranchiseSquadSummaryResponse,
)
def get_franchise_squad_summary_endpoint(
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FranchiseSquadSummaryResponse:
    try:
        return get_franchise_squad_summary(
            db,
            room_id=room_id,
            franchise_code=franchise_code,
            current_user=current_user,
        )
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/franchises/{franchise_code}/squad/validate",
    response_model=FranchiseSquadValidationResult,
)
def validate_franchise_squad_endpoint(
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FranchiseSquadValidationResult:
    try:
        return validate_franchise_squad(
            db,
            room_id=room_id,
            franchise_code=franchise_code,
            current_user=current_user,
        )
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/franchises/{franchise_code}/purse",
    response_model=FranchisePurseSummaryResponse,
)
def get_franchise_purse_endpoint(
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FranchisePurseSummaryResponse:
    try:
        return get_franchise_purse_summary(
            db,
            room_id=room_id,
            franchise_code=franchise_code,
            current_user=current_user,
        )
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/franchises/{franchise_code}/purse/transactions",
    response_model=FranchisePurseTransactionsResponse,
)
def get_franchise_purse_transactions_endpoint(
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FranchisePurseTransactionsResponse:
    try:
        return get_franchise_purse_transactions(
            db,
            room_id=room_id,
            franchise_code=franchise_code,
            current_user=current_user,
        )
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


def _attachment_response(payload: bytes, *, media_type: str, filename: str) -> Response:
    return Response(
        content=payload,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/simulation-rooms/{room_id}/franchises/{franchise_code}/reports/squad",
    response_model=FranchiseSquadReportResponse,
)
def get_franchise_squad_report_endpoint(
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FranchiseSquadReportResponse:
    try:
        return get_franchise_squad_report(
            db,
            room_id=room_id,
            franchise_code=franchise_code,
            current_user=current_user,
        )
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/franchises/{franchise_code}/reports/squad.csv",
)
def export_franchise_squad_csv_endpoint(
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    try:
        report = get_franchise_squad_report(
            db,
            room_id=room_id,
            franchise_code=franchise_code,
            current_user=current_user,
        )
        data, filename = export_franchise_squad_csv(report)
        return _attachment_response(data, media_type="text/csv; charset=utf-8", filename=filename)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/franchises/{franchise_code}/reports/squad.pdf",
)
def export_franchise_squad_pdf_endpoint(
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    try:
        report = get_franchise_squad_report(
            db,
            room_id=room_id,
            franchise_code=franchise_code,
            current_user=current_user,
        )
        data, filename = render_franchise_squad_pdf(report)
        return _attachment_response(data, media_type="application/pdf", filename=filename)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/franchises/{franchise_code}/reports/purse",
    response_model=FranchisePurseReportResponse,
)
def get_franchise_purse_report_endpoint(
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FranchisePurseReportResponse:
    try:
        return get_franchise_purse_report(
            db,
            room_id=room_id,
            franchise_code=franchise_code,
            current_user=current_user,
        )
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/franchises/{franchise_code}/reports/purse.csv",
)
def export_franchise_purse_csv_endpoint(
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    try:
        report = get_franchise_purse_report(
            db,
            room_id=room_id,
            franchise_code=franchise_code,
            current_user=current_user,
        )
        data, filename = export_franchise_purse_csv(report)
        return _attachment_response(data, media_type="text/csv; charset=utf-8", filename=filename)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/franchises/{franchise_code}/reports/purse.pdf",
)
def export_franchise_purse_pdf_endpoint(
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    try:
        report = get_franchise_purse_report(
            db,
            room_id=room_id,
            franchise_code=franchise_code,
            current_user=current_user,
        )
        data, filename = render_franchise_purse_pdf(report)
        return _attachment_response(data, media_type="application/pdf", filename=filename)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/reports/auction",
    response_model=AuctionWideReportResponse,
)
def get_auction_wide_report_endpoint(
    room_id: uuid.UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AuctionWideReportResponse:
    try:
        return get_auction_wide_report(db, room_id=room_id, current_user=current_user)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/reports/auction.csv",
)
def export_auction_wide_csv_endpoint(
    room_id: uuid.UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    try:
        report = get_auction_wide_report(db, room_id=room_id, current_user=current_user)
        data, filename = export_auction_wide_results_csv(report)
        return _attachment_response(data, media_type="text/csv; charset=utf-8", filename=filename)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/reports/auction-franchises.csv",
)
def export_auction_franchises_csv_endpoint(
    room_id: uuid.UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    try:
        report = get_auction_wide_report(db, room_id=room_id, current_user=current_user)
        data, filename = export_auction_franchises_csv(report)
        return _attachment_response(data, media_type="text/csv; charset=utf-8", filename=filename)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/reports/auction.pdf",
)
def export_auction_wide_pdf_endpoint(
    room_id: uuid.UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    try:
        report = get_auction_wide_report(db, room_id=room_id, current_user=current_user)
        data, filename = render_auction_wide_pdf(report)
        return _attachment_response(data, media_type="application/pdf", filename=filename)
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc
