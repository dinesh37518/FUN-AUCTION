from fastapi import APIRouter

from app.api.v1.analysis import router as analysis_router
from app.api.v1.auctions import router as auctions_router
from app.api.v1.health import router as health_router
from app.api.v1.live_auction import router as live_auction_router
from app.api.v1.modes import router as modes_router
from app.api.v1.players import router as players_router
from app.api.v1.rules import router as rules_router
from app.api.v1.seasons import router as seasons_router
from app.api.v1.squad_reports import router as squad_reports_router
from app.api.v1.ws import router as ws_router

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(health_router)
api_v1_router.include_router(modes_router)
api_v1_router.include_router(rules_router)
api_v1_router.include_router(live_auction_router)
api_v1_router.include_router(squad_reports_router)
api_v1_router.include_router(analysis_router)
api_v1_router.include_router(ws_router)
api_v1_router.include_router(seasons_router)
api_v1_router.include_router(players_router)
api_v1_router.include_router(auctions_router)
