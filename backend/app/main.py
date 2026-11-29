import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_v1_router
from app.config import get_settings
from app.realtime import get_realtime_manager
from app.workers import (
    create_analysis_worker_from_settings,
    create_outbox_worker_from_settings,
    create_timeout_worker_from_settings,
)

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    worker = None
    outbox_worker = None
    analysis_worker = None
    settings_provider = _app.dependency_overrides.get(get_settings, get_settings)
    cfg = settings_provider()
    manager = get_realtime_manager()
    await manager.start(asyncio.get_running_loop())
    if cfg.outbox_worker_enabled:
        outbox_worker = create_outbox_worker_from_settings()
        await outbox_worker.start()
    if cfg.timeout_worker_enabled:
        worker = create_timeout_worker_from_settings()
        await worker.start()
    if cfg.analysis_worker_enabled:
        analysis_worker = create_analysis_worker_from_settings()
        await analysis_worker.start()
    try:
        yield
    finally:
        if analysis_worker is not None:
            await analysis_worker.stop()
        if worker is not None:
            await worker.stop()
        if outbox_worker is not None:
            await outbox_worker.stop()
        await manager.stop()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="Development API scaffold for IPL Auction Arena.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

app.include_router(api_v1_router)


@app.get("/", tags=["system"])
def root():
    return {"name": settings.app_name, "status": "running"}


@app.get("/health", tags=["system"])
def health():
    return {"status": "ok"}
