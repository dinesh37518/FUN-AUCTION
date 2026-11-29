import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import time
from typing import Iterator
import uuid

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, sessionmaker

from app.api.v1.live_auction import build_room_snapshot_data
from app.auth.security import (
    AuthenticatedUser,
    is_jwt_verifier_configured,
    verify_supabase_jwt,
)
from app.config import Settings, get_settings
from app.db.session import get_db, get_session_factory
from app.models import (
    SimulationFranchiseState,
    SimulationRoomConfig,
    SimulationRoomMembership,
)
from app.realtime import build_realtime_envelope, get_realtime_manager
from app.services import (
    RuleEngineError,
    RuleForbiddenError,
    authorize_room_read,
    place_bid,
)

router = APIRouter(tags=["realtime-websocket"])


def _resolve_ws_settings(websocket: WebSocket) -> Settings:
    override = websocket.app.dependency_overrides.get(get_settings)
    if override is not None:
        return override()
    return get_settings()


@contextmanager
def _open_threadsafe_ws_db_session(websocket: WebSocket) -> Iterator[Session]:
    """Open an isolated short-lived SQLAlchemy Session safe for asyncio.to_thread workers."""
    override = websocket.app.dependency_overrides.get(get_db)
    if override is not None:
        gen = override()
        base_session = next(gen)
        try:
            bind = base_session.get_bind()
            LocalSession = sessionmaker(
                bind=bind,
                autocommit=False,
                autoflush=False,
                expire_on_commit=False,
            )
            local = LocalSession()
            try:
                yield local
            finally:
                local.close()
        finally:
            try:
                next(gen)
            except StopIteration:
                pass
        return

    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def _extract_ws_credentials(
    websocket: WebSocket,
    query_token: str | None,
    settings: Settings,
) -> tuple[AuthenticatedUser | None, str | None]:
    """Authenticate WS handshake: Bearer header / Sec-WebSocket-Protocol everywhere; ?token= dev only."""
    raw_token: str | None = None
    accepted_subprotocol: str | None = None

    auth_hdr = websocket.headers.get("authorization")
    if auth_hdr:
        parts = auth_hdr.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            raw_token = parts[1].strip()

    proto_hdr = websocket.headers.get("sec-websocket-protocol")
    if proto_hdr:
        protocols = [p.strip() for p in proto_hdr.split(",") if p.strip()]
        for proto in protocols:
            if proto == "ipl-auction-v1":
                accepted_subprotocol = proto
            elif proto.startswith("bearer.") and raw_token is None:
                raw_token = proto[len("bearer.") :].strip() or None

    is_dev_env = settings.environment.strip().lower() == "development"
    # Restrict query-string JWTs strictly to local development to prevent proxy/access log leaks.
    if raw_token is None and is_dev_env and query_token and query_token.strip():
        raw_token = query_token.strip()

    if not is_dev_env and not is_jwt_verifier_configured(settings):
        return None, accepted_subprotocol

    if raw_token is not None:
        try:
            user = verify_supabase_jwt(raw_token, settings)
            return user, accepted_subprotocol
        except Exception:
            return None, accepted_subprotocol

    dev_actor = websocket.headers.get("x-dev-actor-id")
    if is_dev_env and settings.dev_allow_header_auth and dev_actor and dev_actor.strip():
        return (
            AuthenticatedUser(user_id=dev_actor.strip(), auth_method="dev_header"),
            accepted_subprotocol,
        )

    return None, accepted_subprotocol


def _resolve_db_member_identity(
    db: Session,
    *,
    room: SimulationRoomConfig,
    user: AuthenticatedUser,
    requested_franchise_code: str | None,
) -> tuple[str, str | None]:
    """Derive authoritative room role and franchise ownership strictly from PostgreSQL."""
    is_controller = user.user_id == room.controller_id

    f_states = (
        db.scalars(
            select(SimulationFranchiseState)
            .options(joinedload(SimulationFranchiseState.franchise))
            .where(
                SimulationFranchiseState.room_config_id == room.id,
                SimulationFranchiseState.authorized_actor_id == user.user_id,
            )
        )
        .unique()
        .all()
    )
    owned_codes = [fs.franchise.code for fs in f_states if fs.franchise is not None]

    membership = (
        db.scalars(
            select(SimulationRoomMembership)
            .options(joinedload(SimulationRoomMembership.franchise))
            .where(
                SimulationRoomMembership.room_config_id == room.id,
                SimulationRoomMembership.user_id == user.user_id,
            )
        )
        .unique()
        .one_or_none()
    )
    if membership is not None and membership.franchise is not None:
        if membership.franchise.code not in owned_codes:
            owned_codes.append(membership.franchise.code)

    if requested_franchise_code is not None and requested_franchise_code.strip():
        req_code = requested_franchise_code.strip().upper()
        if req_code not in owned_codes:
            raise RuleForbiddenError(
                f"Authenticated user is not authorized to represent franchise '{req_code}'."
            )
        franchise_code: str | None = req_code
    else:
        franchise_code = owned_codes[0] if owned_codes else None

    if is_controller:
        role = "controller"
    elif owned_codes:
        role = "participant"
    elif membership is not None:
        role = membership.member_role
    else:
        role = "viewer"

    return role, franchise_code


def _authorize_and_identity_sync(
    websocket: WebSocket,
    *,
    room_id: uuid.UUID,
    user: AuthenticatedUser,
    requested_franchise_code: str | None,
) -> tuple[str, str | None]:
    with _open_threadsafe_ws_db_session(websocket) as db:
        room = authorize_room_read(db, room_id, user)
        return _resolve_db_member_identity(
            db,
            room=room,
            user=user,
            requested_franchise_code=requested_franchise_code,
        )


def _revalidate_acl_sync(
    websocket: WebSocket,
    *,
    room_id: uuid.UUID,
    user: AuthenticatedUser,
) -> None:
    with _open_threadsafe_ws_db_session(websocket) as db:
        authorize_room_read(db, room_id, user)


def _snapshot_sync(
    websocket: WebSocket,
    *,
    room_id: uuid.UUID,
    user: AuthenticatedUser,
    since_sequence: int | None,
):
    with _open_threadsafe_ws_db_session(websocket) as db:
        authorize_room_read(db, room_id, user)
        return build_room_snapshot_data(db, room_id=room_id, since_sequence=since_sequence)


def _ws_place_bid_sync(
    websocket: WebSocket,
    *,
    room_id: uuid.UUID,
    user: AuthenticatedUser,
    lot_id: uuid.UUID,
    franchise_code: str,
    bid_amount_inr: int,
    idempotency_key: str,
) -> None:
    with _open_threadsafe_ws_db_session(websocket) as db:
        authorize_room_read(db, room_id, user)
        place_bid(
            db,
            room_id=room_id,
            lot_id=lot_id,
            franchise_code=franchise_code,
            bid_amount_inr=bid_amount_inr,
            idempotency_key=idempotency_key,
            actor_id=user.user_id,
            actor_role="participant",
        )


def _is_ws_origin_allowed(websocket: WebSocket, settings: Settings) -> bool:
    """Validate browser Origin header against CORS_ORIGINS to block CSWSH upgrades."""
    origin_hdr = websocket.headers.get("origin")
    if not origin_hdr or not origin_hdr.strip():
        return not settings.ws_require_origin
    norm_origin = origin_hdr.strip().rstrip("/").lower()
    allowed = {o.strip().rstrip("/").lower() for o in settings.cors_origins if o.strip()}
    if "*" in allowed:
        return True
    return norm_origin in allowed


@router.websocket("/ws/simulation-rooms/{room_id}")
async def simulation_room_websocket(
    websocket: WebSocket,
    room_id: uuid.UUID,
    token: str | None = Query(default=None),
    last_sequence: int | None = Query(default=None, ge=0),
    franchise_code: str | None = Query(default=None),
) -> None:
    """Race-free buffered room WebSocket with Origin validation, Redis presence, and <=15s ACL check."""
    settings = _resolve_ws_settings(websocket)
    if not _is_ws_origin_allowed(websocket, settings):
        await websocket.close(code=4403, reason="WebSocket origin not allowed.")
        return

    current_user, accepted_subprotocol = _extract_ws_credentials(websocket, token, settings)
    if current_user is None:
        await websocket.close(code=4401, reason="Authentication failed.")
        return

    manager = getattr(websocket.app.state, "realtime_manager", None) or get_realtime_manager()
    try:
        member_role, resolved_franchise = await asyncio.to_thread(
            _authorize_and_identity_sync,
            websocket,
            room_id=room_id,
            user=current_user,
            requested_franchise_code=franchise_code,
        )
    except RuleEngineError:
        await websocket.close(code=4403, reason="Forbidden for this room or franchise.")
        return

    ok_cap, cap_reason = manager.can_accept_connection(str(room_id), current_user.user_id)
    if not ok_cap:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=cap_reason or "Limit reached")
        return

    # Step 2 & 3 (H1): Accept & register buffering connection BEFORE querying initial snapshot.
    await websocket.accept(subprotocol=accepted_subprotocol)
    conn = await manager.register_connection(
        websocket=websocket,
        room_id=str(room_id),
        user_id=current_user.user_id,
        member_role=member_role,
        franchise_code=resolved_franchise,
        token_exp=current_user.token_exp,
        buffering=True,
        broadcast_join=False,
    )

    acl_interval = min(15.0, max(0.5, float(settings.ws_acl_recheck_seconds)))
    last_acl_check = time.monotonic()

    try:
        # Optional test barrier hook allowing deterministic concurrency simulation before/after snapshot.
        hook = getattr(websocket.app.state, "ws_before_snapshot_hook", None)
        if callable(hook):
            maybe = hook(str(room_id), conn.connection_id)
            if asyncio.iscoroutine(maybe):
                await maybe

        initial_snapshot = await asyncio.to_thread(
            _snapshot_sync,
            websocket,
            room_id=room_id,
            user=current_user,
            since_sequence=last_sequence,
        )

        hook_after = getattr(websocket.app.state, "ws_after_snapshot_hook", None)
        if callable(hook_after):
            maybe_after = hook_after(str(room_id), conn.connection_id, initial_snapshot.latest_sequence)
            if asyncio.iscoroutine(maybe_after):
                await maybe_after

        merged_presence, presence_source = await manager.get_distributed_room_presence(str(room_id))
        sync_payload = initial_snapshot.model_dump(mode="json")
        sync_payload["presence"] = merged_presence
        sync_payload["presence_source"] = presence_source
        sync_payload["viewer_identity"] = {
            "user_id": current_user.user_id,
            "member_role": member_role,
            "franchise_code": resolved_franchise,
        }
        sync_envelope = build_realtime_envelope(
            room_id=room_id,
            event_type="ROOM_SYNC",
            origin_instance_id=manager.instance_id,
            sequence_number=initial_snapshot.latest_sequence,
            is_ephemeral=True,
            payload=sync_payload,
        )
        # Step 6: Guaranteed ROOM_SYNC as frame #1
        await websocket.send_json(sync_envelope)

        # Step 7-9: Flush buffered events strictly > snapshot latest_sequence and enable live delivery
        await manager.flush_connection_buffer(
            conn.connection_id,
            snapshot_seq=initial_snapshot.latest_sequence,
        )
        await manager.publish_presence(
            room_id=str(room_id),
            event_type="PARTICIPANT_JOINED",
            user_id=current_user.user_id,
            member_role=member_role,
            franchise_code=resolved_franchise,
        )

        while True:
            elapsed_since_acl = time.monotonic() - last_acl_check
            if elapsed_since_acl >= acl_interval:
                if manager.is_connection_token_expired(conn.connection_id):
                    await websocket.send_json(
                        build_realtime_envelope(
                            room_id=room_id,
                            event_type="SESSION_EXPIRED",
                            origin_instance_id=manager.instance_id,
                            sequence_number=None,
                            is_ephemeral=True,
                            payload={"detail": "Session token has expired."},
                        )
                    )
                    await websocket.close(code=4401, reason="Session expired")
                    break
                try:
                    await asyncio.to_thread(
                        _revalidate_acl_sync,
                        websocket,
                        room_id=room_id,
                        user=current_user,
                    )
                except RuleEngineError:
                    await websocket.close(code=4403, reason="Authorization revoked")
                    break
                last_acl_check = time.monotonic()
                elapsed_since_acl = 0.0

            wait_timeout = max(0.25, acl_interval - elapsed_since_acl)
            try:
                data = await asyncio.wait_for(websocket.receive_json(), timeout=wait_timeout)
            except TimeoutError:
                continue

            if manager.is_connection_token_expired(conn.connection_id):
                await websocket.close(code=4401, reason="Session expired")
                break

            if (time.monotonic() - last_acl_check) >= acl_interval:
                try:
                    await asyncio.to_thread(
                        _revalidate_acl_sync,
                        websocket,
                        room_id=room_id,
                        user=current_user,
                    )
                except RuleEngineError:
                    await websocket.close(code=4403, reason="Authorization revoked")
                    break
                last_acl_check = time.monotonic()

            if not await manager.check_distributed_rate_limit(conn.connection_id):
                await websocket.send_json(
                    build_realtime_envelope(
                        room_id=room_id,
                        event_type="RATE_LIMITED",
                        origin_instance_id=manager.instance_id,
                        sequence_number=None,
                        is_ephemeral=True,
                        payload={"detail": "WebSocket message rate limit exceeded."},
                    )
                )
                continue

            if not isinstance(data, dict):
                continue

            msg_type = str(data.get("type") or "").strip().lower()
            if msg_type == "ping":
                await websocket.send_json(
                    build_realtime_envelope(
                        room_id=room_id,
                        event_type="PONG",
                        origin_instance_id=manager.instance_id,
                        sequence_number=None,
                        is_ephemeral=True,
                        payload={"server_timestamp": datetime.now(timezone.utc).isoformat()},
                    )
                )
            elif msg_type == "resync":
                since_raw = data.get("last_sequence")
                since_seq = int(since_raw) if isinstance(since_raw, int) and since_raw >= 0 else None
                try:
                    snap = await asyncio.to_thread(
                        _snapshot_sync,
                        websocket,
                        room_id=room_id,
                        user=current_user,
                        since_sequence=since_seq,
                    )
                    last_acl_check = time.monotonic()
                except RuleEngineError:
                    await websocket.close(code=4403, reason="Authorization revoked")
                    break
                merged_pres, pres_src = await manager.get_distributed_room_presence(str(room_id))
                payload = snap.model_dump(mode="json")
                payload["presence"] = merged_pres
                payload["presence_source"] = pres_src
                payload["viewer_identity"] = {
                    "user_id": current_user.user_id,
                    "member_role": member_role,
                    "franchise_code": resolved_franchise,
                }
                await websocket.send_json(
                    build_realtime_envelope(
                        room_id=room_id,
                        event_type="ROOM_SYNC",
                        origin_instance_id=manager.instance_id,
                        sequence_number=snap.latest_sequence,
                        is_ephemeral=True,
                        payload=payload,
                    )
                )
            elif msg_type == "place_bid":
                raw_lot_id = data.get("lot_id")
                raw_franchise = data.get("franchise_code")
                raw_amount = data.get("bid_amount_inr")
                raw_idem = data.get("idempotency_key")
                try:
                    target_lot_id = uuid.UUID(str(raw_lot_id))
                    req_franchise = str(raw_franchise or "").strip().upper()
                    req_amount = int(raw_amount)  # type: ignore[arg-type]
                    req_idem = str(raw_idem or "").strip()
                    if not req_franchise or not req_idem:
                        raise ValueError("franchise_code and idempotency_key are required.")
                    await asyncio.to_thread(
                        _ws_place_bid_sync,
                        websocket,
                        room_id=room_id,
                        user=current_user,
                        lot_id=target_lot_id,
                        franchise_code=req_franchise,
                        bid_amount_inr=req_amount,
                        idempotency_key=req_idem,
                    )
                    last_acl_check = time.monotonic()
                except (ValueError, RuleEngineError) as exc:
                    await websocket.send_json(
                        build_realtime_envelope(
                            room_id=room_id,
                            event_type="BID_REJECTED",
                            origin_instance_id=manager.instance_id,
                            sequence_number=None,
                            is_ephemeral=True,
                            payload={
                                "detail": str(exc),
                                "lot_id": str(raw_lot_id or ""),
                                "franchise_code": str(raw_franchise or ""),
                            },
                        )
                    )
    except WebSocketDisconnect:
        pass
    finally:
        await manager.unregister_connection(conn.connection_id)
