from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import json
import uuid

from fastapi.testclient import TestClient
import pytest
import redis
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db.seed import seed_initial_data
from app.ingestion import DataSourceInput, HistoricalIngestionService
from app.main import create_app
from app.models import (
    AuctionAnalysisRun,
    AuctionScoringProfile,
    Franchise,
    Player,
    Season,
    SimulationFranchiseState,
    SimulationRoomConfig,
)
from app.realtime import (
    RealtimeRoomManager,
    get_http_rate_limiter,
    get_realtime_manager,
    set_realtime_manager,
)
from app.services import (
    DEFAULT_SCORING_WEIGHTS,
    enqueue_completion_analysis_run,
    execute_analysis_run,
    reconcile_room_franchises_purses,
)
from tests.conftest import TEST_JWT_SECRET, jwt_headers, make_test_jwt

ADMIN_CTRL_HEADERS = {
    "Authorization": f"Bearer {make_test_jwt('ctrl-p671', extra_claims={'app_metadata': {'role': 'controller'}})}"
}


def _participant_headers(franchise_code: str) -> dict[str, str]:
    return jwt_headers(f"franchise:{franchise_code}")


def test_rd01_redis_socket_timeouts_prevent_hang_and_reset_cleanly(monkeypatch) -> None:
    manager = RealtimeRoomManager(
        redis_url="redis://127.0.0.1:6399/0",
        redis_pubsub_enabled=True,
        redis_socket_timeout_seconds=0.35,
        redis_socket_connect_timeout_seconds=0.25,
    )
    created_kwargs: list[dict] = []

    class HangingRedisClient:
        def __init__(self) -> None:
            self.closed = False

        def publish(self, _channel: str, _msg: str) -> int:
            raise redis.exceptions.TimeoutError("Simulated blackholed TCP stall")

        def smembers(self, _key: str):
            raise redis.exceptions.TimeoutError("Simulated stalled presence read")

        def close(self) -> None:
            self.closed = True

    def _fake_from_url(_url: str, **kwargs):
        created_kwargs.append(kwargs)
        return HangingRedisClient()

    monkeypatch.setattr(redis.Redis, "from_url", staticmethod(_fake_from_url))

    # Timeout during publish must fail fast, reset poisoned sync socket, and NOT crash.
    ok = manager.publish_to_redis_sync(uuid.uuid4(), {"event_type": "BID_ACCEPTED"}, channel_kind="events")
    assert ok is False
    assert manager._redis_sync is None
    assert manager._ever_missed_redis is True
    assert created_kwargs[0]["socket_timeout"] == 0.35
    assert created_kwargs[0]["socket_connect_timeout"] == 0.25

    # Presence sync also fails gracefully back to local records and resets socket cleanly.
    pres = manager.get_distributed_room_presence_sync(str(uuid.uuid4()))
    assert pres == []
    assert manager._redis_sync is None


def test_db03_gemini_analysis_releases_db_connections_during_external_calls(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.workers.analysis_worker.AuctionAnalysisWorker.run_once", lambda self: 0)
    seed_initial_data(db_session)
    service = HistoricalIngestionService(db_session)
    source = DataSourceInput(
        source_name="Phase 6.7.1 DB03 Fixture",
        license_information="MIT",
        reliability_status="VERIFIED",
    )
    service.import_auction_entries(
        [
            {
                "season_edition_code": "ipl_2024",
                "event_name": "2024 Auction",
                "full_name": "P671 Gemini Release Batter",
                "nationality_code": "IN",
                "player_category": "batter",
                "base_price_inr": 10_000_000,
                "auction_status": "SOLD",
                "winning_franchise_code": "CSK",
                "final_price_inr": 20_000_000,
                "source_status": "VERIFIED",
            }
        ],
        source,
        f"p671_db03_{uuid.uuid4().hex[:6]}.json",
    )
    db_session.commit()

    rule = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2025"))
    assert rule is not None
    rules_resp = client.get(f"/api/v1/rules/{rule.id}").json()
    fiery_rule_id = rules_resp["rule_profiles"][0]["id"]

    room = client.post(
        "/api/v1/simulation-rooms",
        json={
            "room_code": f"DB03-{uuid.uuid4().hex[:5].upper()}",
            "name": "DB03 Release Room",
            "mode_code": "fiery",
            "rule_profile_id": fiery_rule_id,
            "strict_completion_checks": False,
            "scoring_profile_name": "default_balanced_ipl_v1",
            "scoring_profile_version": 1,
        },
        headers=ADMIN_CTRL_HEADERS,
    ).json()
    rid = room["id"]
    for target in ("WAITING",):
        client.post(
            f"/api/v1/simulation-rooms/{rid}/transition",
            json={"target_state": target, "reason": "Setup"},
            headers=ADMIN_CTRL_HEADERS,
        )
    p = db_session.scalar(select(Player).where(Player.full_name == "P671 Gemini Release Batter"))
    assert p is not None
    client.post(
        f"/api/v1/simulation-rooms/{rid}/generate-lots",
        json={"include_mode_pool": True, "player_ids": [str(p.id)], "idempotency_key": f"l-{uuid.uuid4().hex[:6]}"},
        headers=ADMIN_CTRL_HEADERS,
    )
    for target in ("READY", "LIVE", "COMPLETED"):
        client.post(
            f"/api/v1/simulation-rooms/{rid}/transition",
            json={"target_state": target, "reason": "Complete"},
            headers=ADMIN_CTRL_HEADERS,
        )

    run = db_session.scalar(
        select(AuctionAnalysisRun).where(AuctionAnalysisRun.room_config_id == uuid.UUID(rid))
    )
    assert run is not None

    checked_out_during_gemini: list[int] = []
    engine = db_session.get_bind()

    def _mock_gemini_check_pool(**kwargs) -> str:
        checked_out_during_gemini.append(engine.pool.checkedout())
        data = json.loads(kwargs["prompt_json"])
        tf = data["target_franchise"]
        return json.dumps(
            {
                "overall_assessment": f"Structured evaluation completed cleanly for franchise {tf['code']}.",
                "key_strengths": ["Purse preserved cleanly"],
                "key_weaknesses": ["Incomplete squad"],
                "batting_assessment": "Minimal verified batting depth recorded.",
                "bowling_assessment": "Minimal verified bowling depth recorded.",
                "squad_balance_assessment": "Incomplete role coverage in simulation.",
                "auction_strategy_assessment": "Conservative bidding posture observed.",
                "purse_utilization_assessment": "Significant unused capital remaining.",
                "ranking_explanation": f"Rank {tf['final_rank']} from score {tf['authoritative_deterministic_score_out_of_100']}.",
                "improvement_recommendations": ["Fill roster slots cleanly."],
            }
        )

    completed = execute_analysis_run(
        db_session,
        run.id,
        settings=get_settings().model_copy(update={"gemini_api_key": "dummy-key"}),
        generator_fn=_mock_gemini_check_pool,
    )
    assert completed.status == "COMPLETED"
    assert completed.ai_overall_status == "COMPLETED"
    assert len(checked_out_during_gemini) == 10
    assert all(cnt == 0 for cnt in checked_out_during_gemini)

    # V1 immutability safeguard check: default_balanced_ipl_v1 stays v1 unchanged even with V2 active.
    v1_prof = db_session.scalar(
        select(AuctionScoringProfile).where(
            AuctionScoringProfile.profile_name == "default_balanced_ipl_v1",
            AuctionScoringProfile.version == 1,
        )
    )
    assert v1_prof is not None
    assert v1_prof.version == 1
    assert v1_prof.scoring_weights == DEFAULT_SCORING_WEIGHTS


def test_sec01_sec02_sec03_security_rate_limits_and_headers(
    client: TestClient,
    db_session: Session,
) -> None:
    seed_initial_data(db_session)
    get_http_rate_limiter().reset_local()

    # 1. Security headers + CORS allowlist check on normal GET
    resp = client.get("/api/v1/modes", headers={"Origin": "http://localhost:3000"})
    assert resp.status_code == 200
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "DENY"
    assert resp.headers.get("referrer-policy") == "strict-origin-when-cross-origin"
    assert resp.headers.get("permissions-policy")
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"

    evil_cors = client.options(
        "/api/v1/modes",
        headers={
            "Origin": "https://evil-attacker.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert "access-control-allow-origin" not in evil_cors.headers

    # 2. Production OpenAPI docs disabled and fail-closed startup configuration checks
    prod_settings_bad = get_settings().model_copy(
        update={
            "environment": "production",
            "dev_allow_header_auth": True,
            "supabase_jwt_secret": TEST_JWT_SECRET,
            "cors_origins": ["https://arena.example.com"],
        }
    )
    bad_app = create_app(prod_settings_bad)
    with pytest.raises(RuntimeError, match="DEV_ALLOW_HEADER_AUTH"):
        with TestClient(bad_app):
            pass

    prod_settings_ok = get_settings().model_copy(
        update={
            "environment": "production",
            "dev_allow_header_auth": False,
            "supabase_jwt_secret": TEST_JWT_SECRET,
            "supabase_jwt_audience": "authenticated",
            "cors_origins": ["https://arena.example.com"],
            "timeout_worker_enabled": False,
            "outbox_worker_enabled": False,
            "analysis_worker_enabled": False,
            "redis_pubsub_enabled": False,
        }
    )
    prod_app = create_app(prod_settings_ok)
    with TestClient(prod_app) as prod_client:
        assert prod_client.get("/docs").status_code == 404
        assert prod_client.get("/redoc").status_code == 404
        assert prod_client.get("/openapi.json").status_code == 404
        h = prod_client.get("/health")
        assert h.status_code == 200
        assert "max-age=31536000" in (h.headers.get("strict-transport-security") or "")

    # 3. SEC-02 Rules API authorization: unauthenticated 401, regular/spoofed user 403, admin/controller 201
    s2025 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2025"))
    assert s2025 is not None
    rule_body = {
        "season_id": str(s2025.id),
        "mode_code": "fiery",
        "name": "Unauthorized Rule Test",
        "purse_cap_inr": 1_200_000_000,
    }
    assert client.post("/api/v1/rules", json=rule_body).status_code == 401
    assert (
        client.post(
            "/api/v1/rules",
            json=rule_body,
            headers=jwt_headers("regular-participant-user"),
        ).status_code
        == 403
    )
    # Client-editable user_metadata must NEVER grant admin privileges!
    spoof_tok = make_test_jwt("spoof-user", extra_claims={"user_metadata": {"role": "admin"}})
    assert (
        client.post(
            "/api/v1/rules",
            json=rule_body,
            headers={"Authorization": f"Bearer {spoof_tok}"},
        ).status_code
        == 403
    )
    assert (
        client.post("/api/v1/rules", json=rule_body, headers=ADMIN_CTRL_HEADERS).status_code == 201
    )

    # 4. SEC-03 HTTP Rate Limiting: concurrent requests, 429 on heavy burst, Redis outage fallback, isolated actor keys
    tight_settings = get_settings().model_copy(
        update={
            "supabase_jwt_secret": TEST_JWT_SECRET,
            "supabase_jwt_audience": "authenticated",
            "dev_allow_header_auth": False,
            "http_rate_limit_enabled": True,
            "http_rate_limit_window_seconds": 60,
            "http_rate_limit_read_max": 3,
            "http_rate_limit_bid_max": 5,
            "http_rate_limit_write_max": 2,
            "redis_url": "redis://127.0.0.1:6399/0",  # Force graceful fallback to local limiter
            "redis_pubsub_enabled": True,
            "redis_socket_timeout_seconds": 0.25,
            "redis_socket_connect_timeout_seconds": 0.25,
            "timeout_worker_enabled": False,
            "outbox_worker_enabled": False,
            "analysis_worker_enabled": False,
        }
    )
    rl_app = create_app(tight_settings)
    get_http_rate_limiter().reset_local()
    with TestClient(rl_app) as rl_client:
        u1_hdr = jwt_headers("rl-user-one")
        u2_hdr = jwt_headers("rl-user-two")
        assert rl_client.get("/health").status_code == 200
        for _ in range(3):
            assert rl_client.get("/api/v1/modes", headers=u1_hdr).status_code == 200
        throttled = rl_client.get("/api/v1/modes", headers=u1_hdr)
        assert throttled.status_code == 429
        assert int(throttled.headers["retry-after"]) >= 1
        # Independent participant user 2 is isolated and succeeds cleanly
        assert rl_client.get("/api/v1/modes", headers=u2_hdr).status_code == 200

        def _hit(_i: int) -> int:
            return rl_client.get("/api/v1/modes", headers=jwt_headers("rl-conc")).status_code

        with ThreadPoolExecutor(max_workers=5) as ex:
            codes = list(ex.map(_hit, range(6)))
        assert codes.count(200) == 3
        assert codes.count(429) == 3

    # 5. SEC-01 WebSocket Origin validation
    rules_resp = client.get(f"/api/v1/rules/{s2025.id}").json()
    fiery_rule_id = rules_resp["rule_profiles"][0]["id"]
    ws_room = client.post(
        "/api/v1/simulation-rooms",
        json={
            "room_code": f"WSSEC-{uuid.uuid4().hex[:5].upper()}",
            "name": "WS Origin Room",
            "mode_code": "fiery",
            "rule_profile_id": fiery_rule_id,
        },
        headers=ADMIN_CTRL_HEADERS,
    ).json()
    ws_path = f"/api/v1/ws/simulation-rooms/{ws_room['id']}"
    ws_tok = make_test_jwt("ctrl-p671")

    with pytest.raises(Exception):
        with client.websocket_connect(
            ws_path,
            subprotocols=["ipl-auction-v1", f"bearer.{ws_tok}"],
            headers={"Origin": "https://untrusted-site.example"},
        ):
            pass

    with client.websocket_connect(
        ws_path,
        subprotocols=["ipl-auction-v1", f"bearer.{ws_tok}"],
        headers={"Origin": "http://localhost:3000"},
    ) as ws:
        frame = ws.receive_json()
        assert frame["event_type"] == "ROOM_SYNC"


def test_db04_batch_purse_reconciliation_reports_mismatch_honestly(
    client: TestClient,
    db_session: Session,
) -> None:
    seed_initial_data(db_session)
    s2025 = db_session.scalar(select(Season).where(Season.edition_code == "ipl_2025"))
    assert s2025 is not None
    rules_resp = client.get(f"/api/v1/rules/{s2025.id}").json()
    fiery_rule_id = rules_resp["rule_profiles"][0]["id"]

    room = client.post(
        "/api/v1/simulation-rooms",
        json={
            "room_code": f"DB04-{uuid.uuid4().hex[:5].upper()}",
            "name": "Batch Reconcile Room",
            "mode_code": "fiery",
            "rule_profile_id": fiery_rule_id,
        },
        headers=ADMIN_CTRL_HEADERS,
    ).json()
    rid = uuid.UUID(room["id"])

    summary_ok = client.get(
        f"/api/v1/simulation-rooms/{rid}/franchises/summary", headers=ADMIN_CTRL_HEADERS
    ).json()
    assert summary_ok["all_ledgers_reconciled"] is True
    assert len(summary_ok["franchises"]) == 10

    # Deliberately introduce drift on CSK state in test DB: reconciliation must REPORT False, NOT mutate!
    csk = db_session.scalar(select(Franchise).where(Franchise.code == "CSK"))
    assert csk is not None
    csk_state = db_session.scalar(
        select(SimulationFranchiseState).where(
            SimulationFranchiseState.room_config_id == rid,
            SimulationFranchiseState.franchise_id == csk.id,
        )
    )
    assert csk_state is not None
    original_rem = csk_state.remaining_purse_inr
    csk_state.remaining_purse_inr = original_rem - 5_000_000
    db_session.commit()

    batch = reconcile_room_franchises_purses(db_session, room_id=rid)
    assert batch[csk_state.id] == (original_rem - 5_000_000, original_rem, False)

    summary_bad = client.get(
        f"/api/v1/simulation-rooms/{rid}/franchises/summary", headers=ADMIN_CTRL_HEADERS
    ).json()
    assert summary_bad["all_ledgers_reconciled"] is False
    csk_row = next(r for r in summary_bad["franchises"] if r["franchise"]["code"] == "CSK")
    assert csk_row["ledger_reconciled"] is False
    # Verify remaining_purse_inr was NOT silently overwritten to match ledger_sum_inr
    assert csk_row["remaining_purse_inr"] == original_rem - 5_000_000
    assert csk_row["ledger_sum_inr"] == original_rem
