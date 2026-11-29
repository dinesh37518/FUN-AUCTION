from collections.abc import Generator
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import jwt
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.db.session import get_db
from app.main import app
from app.realtime import set_outbox_session_factory, set_realtime_manager

TEST_JWT_SECRET = "phase41-test-supabase-jwt-secret-min-32-bytes-key"


def make_test_jwt(
    sub: str,
    *,
    exp_delta_seconds: int = 3600,
    audience: str | None = "authenticated",
    issuer: str | None = None,
    secret: str = TEST_JWT_SECRET,
    algorithm: str = "HS256",
    extra_claims: dict | None = None,
) -> str:
    now = datetime.now(timezone.utc)
    payload: dict = {
        "sub": sub,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=exp_delta_seconds)).timestamp()),
    }
    if audience is not None:
        payload["aud"] = audience
    if issuer is not None:
        payload["iss"] = issuer
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, secret, algorithm=algorithm)


def jwt_headers(sub: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    hdrs = {"Authorization": f"Bearer {make_test_jwt(sub)}"}
    if extra:
        hdrs.update(extra)
    return hdrs

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _resolve_test_database_url() -> str:
    settings = get_settings()
    test_url = os.environ.get("TEST_DATABASE_URL") or settings.test_database_url
    if not test_url:
        raise RuntimeError("TEST_DATABASE_URL must be configured to run backend tests.")

    parsed = make_url(test_url)
    if parsed.database == "ipl_auction":
        raise RuntimeError("Refusing to run destructive test suite against development database.")
    return test_url


def _ensure_test_database_exists(test_url: str) -> None:
    parsed = make_url(test_url)
    db_name = parsed.database
    if not db_name:
        raise RuntimeError("Test database name missing from TEST_DATABASE_URL.")

    admin_url = parsed.set(database="postgres")
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin_engine.connect() as conn:
            exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :db_name"),
                {"db_name": db_name},
            ).scalar()
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    finally:
        admin_engine.dispose()


def build_alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = _resolve_test_database_url()
    _ensure_test_database_exists(url)
    alembic_cfg = build_alembic_config(url)
    command.downgrade(alembic_cfg, "base")
    command.upgrade(alembic_cfg, "head")
    return url


@pytest.fixture(scope="session")
def test_engine(test_database_url: str):
    engine = create_engine(test_database_url, pool_pre_ping=True)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_session(test_engine) -> Generator[Session, None, None]:
    SessionFactory = sessionmaker(
        bind=test_engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    # Truncate all application tables before each test for isolation.
    with test_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE "
                "simulation_event_outbox, "
                "simulation_room_lot_gen_receipts, simulation_room_memberships, "
                "simulation_bids, simulation_auction_lots, simulation_room_events, "
                "franchise_purse_ledger, retention_choices, simulation_franchise_states, "
                "simulation_room_configs, retention_slabs, "
                "player_match_statistics, player_season_statistics, auction_player_entries, "
                "auction_events, player_team_history, player_seasons, matches, "
                "rule_profiles, data_import_jobs, data_sources, auction_mode_franchises, "
                "auction_modes, season_franchises, players, seasons, franchises, eras "
                "RESTART IDENTITY CASCADE"
            )
        )

    session = SessionFactory()
    set_outbox_session_factory(SessionFactory)
    try:
        yield session
    finally:
        set_outbox_session_factory(None)
        session.close()


@pytest.fixture()
def client(db_session: Session) -> Generator[TestClient, None, None]:
    def override_get_db() -> Generator[Session, None, None]:
        try:
            yield db_session
        finally:
            pass

    base_settings = get_settings()
    test_settings = base_settings.model_copy(
        update={
            "supabase_jwt_secret": TEST_JWT_SECRET,
            "supabase_jwt_audience": "authenticated",
            "dev_allow_header_auth": False,
            "timeout_worker_enabled": False,
            "outbox_worker_enabled": False,
        }
    )

    set_realtime_manager(None)
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()
    set_realtime_manager(None)
