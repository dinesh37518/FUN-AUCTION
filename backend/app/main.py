import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.router import api_v1_router
from app.auth.security import (
    is_production_like,
    validate_production_security_settings,
    verify_supabase_jwt,
)
from app.config import Settings, get_settings
from app.realtime import (
    RealtimeRoomManager,
    classify_http_rate_bucket,
    get_http_rate_limiter,
    get_realtime_manager,
)
from app.workers import (
    create_analysis_worker_from_settings,
    create_outbox_worker_from_settings,
    create_timeout_worker_from_settings,
)

settings = get_settings()

ALLOWED_CORS_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
ALLOWED_CORS_HEADERS = [
    "Authorization",
    "Content-Type",
    "Accept",
    "X-Request-ID",
    "X-Dev-Actor-Id",
]


def _resolve_rate_limit_actor_key(request: Request, cfg: Settings) -> str:
    """Resolve stable actor key from verified JWT subject when valid, else client host."""
    auth_hdr = request.headers.get("authorization")
    if auth_hdr:
        parts = auth_hdr.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            try:
                user = verify_supabase_jwt(parts[1].strip(), cfg)
                return f"user:{user.user_id}"
            except Exception:
                pass
    if cfg.environment.strip().lower() == "development" and cfg.dev_allow_header_auth:
        dev_actor = request.headers.get("x-dev-actor-id")
        if dev_actor and dev_actor.strip():
            return f"dev:{dev_actor.strip()}"
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        first_ip = forwarded.split(",")[0].strip()
        if first_ip:
            return f"ip:{first_ip}"
    client_host = request.client.host if request.client else "unknown"
    return f"ip:{client_host}"


def create_app(custom_settings: Settings | None = None) -> FastAPI:
    base_cfg = custom_settings or get_settings()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        worker = None
        outbox_worker = None
        analysis_worker = None
        settings_provider = _app.dependency_overrides.get(get_settings, lambda: base_cfg)
        cfg = settings_provider()
        validate_production_security_settings(cfg)
        if custom_settings is not None:
            manager = RealtimeRoomManager(
                redis_url=cfg.redis_url,
                redis_pubsub_enabled=cfg.redis_pubsub_enabled,
                redis_socket_timeout_seconds=cfg.redis_socket_timeout_seconds,
                redis_socket_connect_timeout_seconds=cfg.redis_socket_connect_timeout_seconds,
            )
            _app.state.realtime_manager = manager
        else:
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

    is_prod_docs_disabled = base_cfg.environment.strip().lower() in {"production", "prod"}
    application = FastAPI(
        title=base_cfg.app_name,
        version=base_cfg.app_version,
        description="IPL Auction Arena API.",
        docs_url=None if is_prod_docs_disabled else "/docs",
        redoc_url=None if is_prod_docs_disabled else "/redoc",
        openapi_url=None if is_prod_docs_disabled else "/openapi.json",
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def security_and_rate_limit_middleware(request: Request, call_next):
        settings_provider = application.dependency_overrides.get(get_settings, lambda: base_cfg)
        effective_cfg = settings_provider()

        bucket_spec = classify_http_rate_bucket(request.method, request.url.path, effective_cfg)
        rl_headers: dict[str, str] = {}
        if bucket_spec is not None and effective_cfg.http_rate_limit_enabled:
            bucket, limit, window = bucket_spec
            actor_key = _resolve_rate_limit_actor_key(request, effective_cfg)
            decision = get_http_rate_limiter().check(
                bucket=bucket,
                actor_key=actor_key,
                limit=limit,
                window_seconds=window,
                settings=effective_cfg,
            )
            rl_headers = {
                "X-RateLimit-Limit": str(decision.limit),
                "X-RateLimit-Remaining": str(decision.remaining),
            }
            if not decision.allowed:
                return JSONResponse(
                    status_code=429,
                    content={"detail": "HTTP rate limit exceeded. Please retry briefly."},
                    headers={
                        **rl_headers,
                        "Retry-After": str(decision.retry_after_seconds),
                    },
                )

        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if is_production_like(effective_cfg) or request.headers.get("x-forwarded-proto") == "https":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        for hk, hv in rl_headers.items():
            response.headers.setdefault(hk, hv)
        return response

    application.add_middleware(
        CORSMiddleware,
        allow_origins=base_cfg.cors_origins,
        allow_credentials=True,
        allow_methods=ALLOWED_CORS_METHODS,
        allow_headers=ALLOWED_CORS_HEADERS,
        expose_headers=[
            "Content-Disposition",
            "X-RateLimit-Limit",
            "X-RateLimit-Remaining",
            "Retry-After",
        ],
    )

    application.include_router(api_v1_router)

    @application.get("/", tags=["system"])
    def root():
        return {"name": base_cfg.app_name, "status": "running"}

    @application.get("/health", tags=["system"])
    def health():
        return {"status": "ok"}

    return application


app = create_app()
