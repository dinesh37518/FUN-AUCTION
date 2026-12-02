import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.rules import _handle_rule_error
from app.auth import AuthenticatedUser, get_current_user
from app.db.session import get_db
from app.schemas import (
    AuctionAnalysisLeaderboardResponse,
    AuctionAnalysisRetryResponse,
    AuctionCompleteAnalysisResponse,
    FranchiseAnalysisDetailResponse,
)
from app.services import (
    RuleEngineError,
    get_auction_analysis_leaderboard,
    get_complete_auction_analysis,
    get_franchise_analysis_detail,
    request_room_analysis_retry,
)

router = APIRouter(tags=["auction-analysis"])


@router.get(
    "/simulation-rooms/{room_id}/analysis/leaderboard",
    response_model=AuctionAnalysisLeaderboardResponse,
)
def get_analysis_leaderboard_endpoint(
    room_id: uuid.UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AuctionAnalysisLeaderboardResponse:
    try:
        return get_auction_analysis_leaderboard(
            db,
            room_id=room_id,
            current_user=current_user,
        )
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/analysis",
    response_model=AuctionCompleteAnalysisResponse,
)
def get_complete_analysis_endpoint(
    room_id: uuid.UUID,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AuctionCompleteAnalysisResponse:
    try:
        return get_complete_auction_analysis(
            db,
            room_id=room_id,
            current_user=current_user,
        )
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.get(
    "/simulation-rooms/{room_id}/analysis/franchises/{franchise_code}",
    response_model=FranchiseAnalysisDetailResponse,
)
def get_franchise_analysis_endpoint(
    room_id: uuid.UUID,
    franchise_code: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FranchiseAnalysisDetailResponse:
    try:
        return get_franchise_analysis_detail(
            db,
            room_id=room_id,
            franchise_code=franchise_code,
            current_user=current_user,
        )
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc


@router.post(
    "/simulation-rooms/{room_id}/analysis/retry",
    response_model=AuctionAnalysisRetryResponse,
)
def retry_auction_analysis_endpoint(
    room_id: uuid.UUID,
    force_new_version: bool = Query(default=False),
    scoring_profile_name: str | None = Query(default=None),
    scoring_profile_version: int | None = Query(default=None, ge=1),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> AuctionAnalysisRetryResponse:
    try:
        return request_room_analysis_retry(
            db,
            room_id=room_id,
            actor_id=current_user.user_id,
            actor_role="controller",
            force_new_version=force_new_version,
            scoring_profile_name=scoring_profile_name,
            scoring_profile_version=scoring_profile_version,
        )
    except RuleEngineError as exc:
        raise _handle_rule_error(exc) from exc
