import asyncio
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
import time
from typing import Any
import uuid

from fastapi import WebSocket
import redis
import redis.asyncio as aioredis

from app.config import get_settings
from app.realtime.events import (
    build_realtime_envelope,
    event_channel_for_room,
    presence_channel_for_room,
)

logger = logging.getLogger(__name__)


def _presence_inst_key(room_id: str, instance_id: str) -> str:
    return f"auction:room:{room_id}:presence:inst:{instance_id}"


def _presence_index_key(room_id: str) -> str:
    return f"auction:room:{room_id}:presence:instances"


@dataclass
class RoomConnection:
    """Ephemeral active WebSocket client registration for a single backend instance."""

    connection_id: str
    websocket: WebSocket
    room_id: str
    user_id: str
    member_role: str
    franchise_code: str | None
    token_exp: float | None
    connected_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    msg_timestamps: deque[float] = field(default_factory=deque)
    buffering: bool = True
    buffer: deque[dict[str, Any]] = field(default_factory=deque)
    buffer_overflowed: bool = False
    last_sent_sequence: int = 0
    sent_event_ids: deque[str] = field(default_factory=lambda: deque(maxlen=1024))
    sent_event_set: set[str] = field(default_factory=set)

    def remember_sent(self, event_id: str) -> bool:
        if not event_id:
            return True
        if event_id in self.sent_event_set:
            return False
        if self.sent_event_ids.maxlen and len(self.sent_event_ids) == self.sent_event_ids.maxlen:
            oldest = self.sent_event_ids.popleft()
            self.sent_event_set.discard(oldest)
        self.sent_event_ids.append(event_id)
        self.sent_event_set.add(event_id)
        return True


class RealtimeRoomManager:
    """Manages race-free buffered WebSockets, distributed Redis presence, and Pub/Sub delivery."""

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        redis_pubsub_enabled: bool = True,
        max_connections_per_room: int = 100,
        max_connections_per_user: int = 5,
        rate_limit_messages: int = 30,
        rate_limit_window_seconds: int = 10,
        handshake_buffer_max: int = 512,
        presence_ttl_seconds: int = 30,
        presence_heartbeat_seconds: float = 10.0,
        redis_socket_timeout_seconds: float = 2.0,
        redis_socket_connect_timeout_seconds: float = 1.5,
        instance_id: str | None = None,
    ) -> None:
        self.instance_id = instance_id or uuid.uuid4().hex[:12]
        self.redis_url = redis_url
        self.redis_pubsub_enabled = bool(redis_pubsub_enabled and redis_url)
        self.max_connections_per_room = max(1, int(max_connections_per_room))
        self.max_connections_per_user = max(1, int(max_connections_per_user))
        self.rate_limit_messages = max(1, int(rate_limit_messages))
        self.rate_limit_window_seconds = max(1, int(rate_limit_window_seconds))
        self.handshake_buffer_max = max(16, int(handshake_buffer_max))
        self.presence_ttl_seconds = max(1, int(presence_ttl_seconds))
        self.presence_heartbeat_seconds = max(0.25, float(presence_heartbeat_seconds))
        self.redis_socket_timeout_seconds = max(0.2, float(redis_socket_timeout_seconds))
        self.redis_socket_connect_timeout_seconds = max(0.2, float(redis_socket_connect_timeout_seconds))

        self._rooms: dict[str, dict[str, RoomConnection]] = {}
        self._connections: dict[str, RoomConnection] = {}
        self._seen_event_ids: deque[str] = deque(maxlen=4096)
        self._seen_event_set: set[str] = set()

        self._loop: asyncio.AbstractEventLoop | None = None
        self._redis_async: aioredis.Redis | None = None
        self._redis_sync: redis.Redis | None = None
        self._subscriber_task: asyncio.Task[None] | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._redis_connected = False
        self._had_redis_connection = False
        self._ever_missed_redis = False
        self._outbox_wakeup_callback: Any | None = None

    @property
    def redis_connected(self) -> bool:
        return self._redis_connected

    def set_outbox_wakeup_callback(self, callback: Any | None) -> None:
        self._outbox_wakeup_callback = callback

    async def start(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        """Bind event loop and start Redis Pub/Sub subscriber and presence heartbeat tasks."""
        self._loop = loop or asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        if not self.redis_pubsub_enabled or not self.redis_url:
            return
        if self._redis_async is None:
            self._redis_async = aioredis.from_url(
                self.redis_url,
                decode_responses=True,
                socket_timeout=self.redis_socket_timeout_seconds,
                socket_connect_timeout=self.redis_socket_connect_timeout_seconds,
            )
        if self._subscriber_task is None or self._subscriber_task.done():
            self._subscriber_task = asyncio.create_task(
                self._pubsub_loop(),
                name=f"realtime-pubsub-{self.instance_id}",
            )
        if self._heartbeat_task is None or self._heartbeat_task.done():
            self._heartbeat_task = asyncio.create_task(
                self._presence_heartbeat_loop(),
                name=f"presence-heartbeat-{self.instance_id}",
            )

    async def stop(self, *, remove_presence: bool = True) -> None:
        """Stop background tasks and close Redis connections."""
        if self._stop_event is not None:
            self._stop_event.set()
        current_loop = asyncio.get_running_loop()
        for task_attr in ("_subscriber_task", "_heartbeat_task"):
            task = getattr(self, task_attr)
            if task is not None:
                if task.get_loop() is current_loop:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
                setattr(self, task_attr, None)

        if remove_presence and self._redis_async is not None and self.redis_pubsub_enabled:
            for rid in list(self._rooms.keys()):
                with suppress(Exception):
                    await self._redis_async.delete(_presence_inst_key(rid, self.instance_id))
                    await self._redis_async.srem(_presence_index_key(rid), self.instance_id)

        if self._redis_async is not None:
            with suppress(Exception):
                await self._redis_async.aclose()
            self._redis_async = None
        if self._redis_sync is not None:
            with suppress(Exception):
                self._redis_sync.close()
            self._redis_sync = None
        self._redis_connected = False
        self._loop = None

    def _mark_seen(self, event_id: str) -> bool:
        """Return True if event_id was newly recorded at manager level; False if duplicate."""
        if event_id in self._seen_event_set:
            return False
        if self._seen_event_ids.maxlen and len(self._seen_event_ids) == self._seen_event_ids.maxlen:
            oldest = self._seen_event_ids.popleft()
            self._seen_event_set.discard(oldest)
        self._seen_event_ids.append(event_id)
        self._seen_event_set.add(event_id)
        return True

    def can_accept_connection(self, room_id: str, user_id: str) -> tuple[bool, str | None]:
        room_conns = self._rooms.get(room_id, {})
        if len(room_conns) >= self.max_connections_per_room:
            return False, "Room WebSocket connection capacity reached."
        user_count = sum(1 for c in room_conns.values() if c.user_id == user_id)
        if user_count >= self.max_connections_per_user:
            return False, "Maximum concurrent connections reached for this user."
        return True, None

    async def register_connection(
        self,
        *,
        websocket: WebSocket,
        room_id: str,
        user_id: str,
        member_role: str,
        franchise_code: str | None,
        token_exp: float | None,
        buffering: bool = True,
        broadcast_join: bool = True,
    ) -> RoomConnection:
        conn = RoomConnection(
            connection_id=uuid.uuid4().hex,
            websocket=websocket,
            room_id=room_id,
            user_id=user_id,
            member_role=member_role,
            franchise_code=franchise_code,
            token_exp=token_exp,
            buffering=buffering,
        )
        self._rooms.setdefault(room_id, {})[conn.connection_id] = conn
        self._connections[conn.connection_id] = conn
        await self._sync_local_presence_to_redis(room_id)
        if broadcast_join:
            await self.publish_presence(
                room_id=room_id,
                event_type="PARTICIPANT_JOINED",
                user_id=user_id,
                member_role=member_role,
                franchise_code=franchise_code,
            )
        return conn

    async def flush_connection_buffer(self, connection_id: str, snapshot_seq: int) -> None:
        """Flush buffered events newer than snapshot_seq and transition socket to live delivery."""
        conn = self._connections.get(connection_id)
        if conn is None:
            return
        conn.last_sent_sequence = max(conn.last_sent_sequence, int(snapshot_seq))

        if conn.buffer_overflowed:
            conn.buffer.clear()
            conn.buffering = False
            notice = build_realtime_envelope(
                room_id=conn.room_id,
                event_type="ROOM_SNAPSHOT_REQUIRED",
                origin_instance_id=self.instance_id,
                sequence_number=None,
                is_ephemeral=True,
                payload={"reason": "handshake_buffer_overflow", "snapshot_seq": snapshot_seq},
            )
            with suppress(Exception):
                await conn.websocket.send_json(notice)
            return

        while conn.buffer:
            env = conn.buffer.popleft()
            await self._send_to_connection(conn, env)
        conn.buffering = False

    async def _send_to_connection(self, conn: RoomConnection, envelope: dict[str, Any]) -> bool:
        event_id = str(envelope.get("event_id") or "")
        is_ephemeral = bool(envelope.get("is_ephemeral"))
        seq = envelope.get("sequence_number")

        if not is_ephemeral and isinstance(seq, int):
            if seq <= conn.last_sent_sequence:
                return True
        if event_id and not conn.remember_sent(event_id):
            return True

        try:
            await conn.websocket.send_json(envelope)
            if not is_ephemeral and isinstance(seq, int) and seq > conn.last_sent_sequence:
                conn.last_sent_sequence = seq
            return True
        except Exception:
            return False

    async def unregister_connection(self, connection_id: str) -> None:
        conn = self._connections.pop(connection_id, None)
        if conn is None:
            return
        room_conns = self._rooms.get(conn.room_id)
        if room_conns is not None:
            room_conns.pop(connection_id, None)
            if not room_conns:
                self._rooms.pop(conn.room_id, None)
        await self._sync_local_presence_to_redis(conn.room_id)
        await self.publish_presence(
            room_id=conn.room_id,
            event_type="PARTICIPANT_LEFT",
            user_id=conn.user_id,
            member_role=conn.member_role,
            franchise_code=conn.franchise_code,
        )

    def get_room_presence(self, room_id: str) -> list[dict[str, Any]]:
        """Compute local instance deduplicated participant presence for room_id."""
        room_conns = self._rooms.get(room_id, {})
        return self._aggregate_presence_records(
            [
                {
                    "user_id": c.user_id,
                    "member_role": c.member_role,
                    "franchise_code": c.franchise_code,
                    "connected_at": c.connected_at.isoformat(),
                }
                for c in room_conns.values()
            ]
        )

    @staticmethod
    def _aggregate_presence_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        for rec in records:
            uid = str(rec["user_id"])
            entry = grouped.get(uid)
            if entry is None:
                grouped[uid] = {
                    "user_id": uid,
                    "member_role": rec["member_role"],
                    "franchise_code": rec.get("franchise_code"),
                    "connection_count": 1,
                    "connected_at": rec["connected_at"],
                }
            else:
                entry["connection_count"] += 1
                if not entry.get("franchise_code") and rec.get("franchise_code"):
                    entry["franchise_code"] = rec.get("franchise_code")
                if rec.get("member_role") == "controller":
                    entry["member_role"] = "controller"
        return list(grouped.values())

    def _get_or_create_sync_redis(self) -> redis.Redis | None:
        if not self.redis_pubsub_enabled or not self.redis_url:
            return None
        if self._redis_sync is None:
            self._redis_sync = redis.Redis.from_url(
                self.redis_url,
                decode_responses=True,
                socket_timeout=self.redis_socket_timeout_seconds,
                socket_connect_timeout=self.redis_socket_connect_timeout_seconds,
            )
        return self._redis_sync

    def _reset_sync_redis(self) -> None:
        if self._redis_sync is not None:
            with suppress(Exception):
                self._redis_sync.close()
            self._redis_sync = None

    async def _get_or_create_async_redis(self) -> aioredis.Redis | None:
        if not self.redis_pubsub_enabled or not self.redis_url:
            return None
        if self._redis_async is None:
            self._redis_async = aioredis.from_url(
                self.redis_url,
                decode_responses=True,
                socket_timeout=self.redis_socket_timeout_seconds,
                socket_connect_timeout=self.redis_socket_connect_timeout_seconds,
            )
        return self._redis_async

    async def _reset_async_redis(self) -> None:
        if self._redis_async is not None:
            with suppress(Exception):
                await self._redis_async.aclose()
            self._redis_async = None

    async def _sync_local_presence_to_redis(self, room_id: str) -> bool:
        client = await self._get_or_create_async_redis()
        if client is None:
            return False
        inst_key = _presence_inst_key(room_id, self.instance_id)
        idx_key = _presence_index_key(room_id)
        room_conns = list(self._rooms.get(room_id, {}).values())
        try:
            if room_conns:
                records = [
                    {
                        "connection_id": c.connection_id,
                        "user_id": c.user_id,
                        "member_role": c.member_role,
                        "franchise_code": c.franchise_code,
                        "connected_at": c.connected_at.isoformat(),
                    }
                    for c in room_conns
                ]
                await client.set(inst_key, json.dumps(records), ex=self.presence_ttl_seconds)
                await client.sadd(idx_key, self.instance_id)
                await client.expire(idx_key, max(self.presence_ttl_seconds * 4, 120))
            else:
                await client.delete(inst_key)
                await client.srem(idx_key, self.instance_id)
            return True
        except Exception as exc:
            logger.debug("Presence sync to Redis failed for room %s (%s)", room_id, exc)
            return False

    async def get_distributed_room_presence(self, room_id: str) -> tuple[list[dict[str, Any]], str]:
        """Merge connection presence across all live instances in Redis, cleaning expired nodes."""
        local_records = [
            {
                "connection_id": c.connection_id,
                "user_id": c.user_id,
                "member_role": c.member_role,
                "franchise_code": c.franchise_code,
                "connected_at": c.connected_at.isoformat(),
            }
            for c in self._rooms.get(room_id, {}).values()
        ]
        client = await self._get_or_create_async_redis()
        if client is None:
            return self._aggregate_presence_records(local_records), "local_only"

        idx_key = _presence_index_key(room_id)
        try:
            inst_ids = sorted(await client.smembers(idx_key))
            merged: list[dict[str, Any]] = list(local_records)
            stale_iids: list[str] = []
            for iid in inst_ids:
                if iid == self.instance_id:
                    continue
                raw = await client.get(_presence_inst_key(room_id, iid))
                if raw is None:
                    stale_iids.append(iid)
                    continue
                try:
                    recs = json.loads(raw)
                    if isinstance(recs, list):
                        merged.extend(recs)
                except json.JSONDecodeError:
                    stale_iids.append(iid)
            if stale_iids:
                await client.srem(idx_key, *stale_iids)
            return self._aggregate_presence_records(merged), "distributed_redis"
        except Exception as exc:
            logger.debug("Distributed presence fetch failed (%s); falling back local", exc)
            return self._aggregate_presence_records(local_records), "local_only"

    def get_distributed_room_presence_sync(self, room_id: str) -> list[dict[str, Any]]:
        """Sync helper used by HTTP snapshot endpoint to return cross-instance presence."""
        local_records = [
            {
                "user_id": c.user_id,
                "member_role": c.member_role,
                "franchise_code": c.franchise_code,
                "connected_at": c.connected_at.isoformat(),
            }
            for c in self._rooms.get(room_id, {}).values()
        ]
        if not self.redis_pubsub_enabled or not self.redis_url:
            return self._aggregate_presence_records(local_records)
        try:
            sync_client = self._get_or_create_sync_redis()
            if sync_client is None:
                return self._aggregate_presence_records(local_records)
            idx_key = _presence_index_key(room_id)
            inst_ids = sorted(sync_client.smembers(idx_key))  # type: ignore[arg-type]
            merged: list[dict[str, Any]] = list(local_records)
            stale_iids: list[str] = []
            for iid in inst_ids:
                if iid == self.instance_id:
                    continue
                raw = sync_client.get(_presence_inst_key(room_id, iid))
                if raw is None:
                    stale_iids.append(iid)
                    continue
                try:
                    recs = json.loads(raw)  # type: ignore[arg-type]
                    if isinstance(recs, list):
                        merged.extend(recs)
                except json.JSONDecodeError:
                    stale_iids.append(iid)
            if stale_iids:
                sync_client.srem(idx_key, *stale_iids)
            return self._aggregate_presence_records(merged)
        except Exception:
            self._reset_sync_redis()
            return self._aggregate_presence_records(local_records)

    async def _presence_heartbeat_loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                for rid in list(self._rooms.keys()):
                    await self._sync_local_presence_to_redis(rid)
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.presence_heartbeat_seconds,
                )
            except TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("Presence heartbeat error: %s", exc)
                await asyncio.sleep(1.0)

    def check_rate_limit(self, connection_id: str) -> bool:
        conn = self._connections.get(connection_id)
        if conn is None:
            return False
        now = time.monotonic()
        cutoff = now - self.rate_limit_window_seconds
        while conn.msg_timestamps and conn.msg_timestamps[0] < cutoff:
            conn.msg_timestamps.popleft()
        if len(conn.msg_timestamps) >= self.rate_limit_messages:
            return False
        conn.msg_timestamps.append(now)
        return True

    async def check_distributed_rate_limit(self, connection_id: str) -> bool:
        """Fast local rate check plus optional Redis distributed cap; fails open to local on Redis error."""
        if not self.check_rate_limit(connection_id):
            return False
        conn = self._connections.get(connection_id)
        if conn is None:
            return False
        client = await self._get_or_create_async_redis()
        if client is None:
            return True
        key = f"auction:ratelimit:ws:{conn.room_id}:{conn.user_id}"
        try:
            count = await client.incr(key)
            if count == 1:
                await client.expire(key, self.rate_limit_window_seconds)
            return int(count) <= self.rate_limit_messages
        except Exception:
            return True

    def is_connection_token_expired(self, connection_id: str) -> bool:
        conn = self._connections.get(connection_id)
        if conn is None:
            return True
        if conn.token_exp is None:
            return False
        return time.time() >= conn.token_exp

    async def deliver_local(self, room_id: str, envelope: dict[str, Any]) -> None:
        event_id = str(envelope.get("event_id") or "")
        if event_id and not self._mark_seen(event_id):
            return
        room_conns = list(self._rooms.get(room_id, {}).values())
        if not room_conns:
            return
        dead_ids: list[str] = []
        for conn in room_conns:
            if conn.buffering:
                if len(conn.buffer) >= self.handshake_buffer_max:
                    conn.buffer_overflowed = True
                else:
                    conn.buffer.append(envelope)
                continue
            ok = await self._send_to_connection(conn, envelope)
            if not ok:
                dead_ids.append(conn.connection_id)
        for cid in dead_ids:
            await self.unregister_connection(cid)

    async def publish_presence(
        self,
        *,
        room_id: str,
        event_type: str,
        user_id: str,
        member_role: str,
        franchise_code: str | None,
    ) -> None:
        merged_presence, presence_source = await self.get_distributed_room_presence(room_id)
        action = "joined" if event_type == "PARTICIPANT_JOINED" else "left"
        envelope = build_realtime_envelope(
            room_id=room_id,
            event_type=event_type,
            origin_instance_id=self.instance_id,
            sequence_number=None,
            is_ephemeral=True,
            payload={
                "action": action,
                "user_id": user_id,
                "member_role": member_role,
                "franchise_code": franchise_code,
                "delta_user": {
                    "user_id": user_id,
                    "member_role": member_role,
                    "franchise_code": franchise_code,
                    "connected_at": datetime.now(timezone.utc).isoformat(),
                },
                "presence_source": presence_source,
                "presence": merged_presence,
            },
        )
        await self.publish_envelope(room_id, envelope, channel_kind="presence")

    async def publish_envelope(
        self,
        room_id: str,
        envelope: dict[str, Any],
        *,
        channel_kind: str = "events",
    ) -> bool:
        """Deliver locally and publish to Redis Pub/Sub. Returns True if remote Pub/Sub succeeded (or disabled)."""
        await self.deliver_local(room_id, envelope)
        if not self.redis_pubsub_enabled or not self.redis_url:
            return True
        channel = (
            presence_channel_for_room(room_id)
            if channel_kind == "presence"
            else event_channel_for_room(room_id)
        )
        try:
            client = await self._get_or_create_async_redis()
            if client is None:
                return True
            await client.publish(channel, json.dumps(envelope))
            return True
        except Exception as exc:
            await self._reset_async_redis()
            logger.warning("Redis publish failed on channel %s (%s); outbox retry scheduled", channel, exc)
            self._ever_missed_redis = True
            return False

    def publish_to_redis_sync(
        self,
        room_id: str | uuid.UUID,
        envelope: dict[str, Any],
        *,
        channel_kind: str = "events",
    ) -> bool:
        """Synchronous deliver_local trigger + Redis PUBLISH returning delivery success boolean."""
        rid = str(room_id)
        # Deliver to local sockets immediately via running ASGI loop if available
        if self._loop is not None and self._loop.is_running():
            try:
                running_loop = asyncio.get_running_loop()
            except RuntimeError:
                running_loop = None
            if running_loop is self._loop:
                self._loop.create_task(self.deliver_local(rid, envelope))
            else:
                self._loop.call_soon_threadsafe(
                    lambda r=rid, e=envelope: asyncio.create_task(self.deliver_local(r, e))
                )

        if not self.redis_pubsub_enabled or not self.redis_url:
            return True

        channel = (
            presence_channel_for_room(rid)
            if channel_kind == "presence"
            else event_channel_for_room(rid)
        )
        try:
            sync_client = self._get_or_create_sync_redis()
            if sync_client is None:
                return True
            sync_client.publish(channel, json.dumps(envelope))
            return True
        except Exception as exc:
            self._reset_sync_redis()
            logger.warning("Sync Redis publish failed on %s (%s); outbox remains PENDING", channel, exc)
            self._ever_missed_redis = True
            return False

    def publish_event_sync(
        self,
        room_id: str | uuid.UUID,
        envelope: dict[str, Any],
        *,
        channel_kind: str = "events",
    ) -> bool:
        return self.publish_to_redis_sync(room_id, envelope, channel_kind=channel_kind)

    async def _pubsub_loop(self) -> None:
        assert self._redis_async is not None
        assert self._stop_event is not None
        backoff = 0.25
        poll_timeout = min(0.5, max(0.1, self.redis_socket_timeout_seconds * 0.4))
        while not self._stop_event.is_set():
            pubsub = None
            try:
                client = await self._get_or_create_async_redis()
                if client is None:
                    break
                pubsub = client.pubsub(ignore_subscribe_messages=True)
                await pubsub.psubscribe("auction:room:*:events", "auction:room:*:presence")
                was_reconnecting = self._had_redis_connection or self._ever_missed_redis
                self._redis_connected = True
                self._had_redis_connection = True
                self._ever_missed_redis = False
                backoff = 0.25

                if self._outbox_wakeup_callback is not None:
                    with suppress(Exception):
                        self._outbox_wakeup_callback()

                if was_reconnecting:
                    for rid in list(self._rooms.keys()):
                        snap_notice = build_realtime_envelope(
                            room_id=rid,
                            event_type="ROOM_SNAPSHOT_REQUIRED",
                            origin_instance_id=self.instance_id,
                            sequence_number=None,
                            is_ephemeral=True,
                            payload={"reason": "redis_pubsub_reconnected"},
                        )
                        await self.deliver_local(rid, snap_notice)

                last_ping_at = time.monotonic()
                while not self._stop_event.is_set():
                    message = await pubsub.get_message(timeout=poll_timeout)
                    if message is None:
                        if (time.monotonic() - last_ping_at) >= 15.0:
                            await client.ping()
                            last_ping_at = time.monotonic()
                        await asyncio.sleep(0.02)
                        continue
                    last_ping_at = time.monotonic()
                    raw_data = message.get("data")
                    if not isinstance(raw_data, str):
                        continue
                    try:
                        envelope = json.loads(raw_data)
                    except json.JSONDecodeError:
                        continue
                    if envelope.get("origin_instance_id") == self.instance_id:
                        continue
                    rid = str(envelope.get("room_id") or "")
                    if rid:
                        await self.deliver_local(rid, envelope)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._redis_connected = False
                self._ever_missed_redis = True
                await self._reset_async_redis()
                logger.warning("Redis Pub/Sub listener error (%s); retrying in %.2fs", exc, backoff)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except TimeoutError:
                    pass
                backoff = min(5.0, backoff * 2)
            finally:
                self._redis_connected = False
                if pubsub is not None:
                    with suppress(Exception):
                        await pubsub.aclose()


_realtime_manager: RealtimeRoomManager | None = None


def get_realtime_manager() -> RealtimeRoomManager:
    global _realtime_manager
    if _realtime_manager is None:
        settings = get_settings()
        _realtime_manager = RealtimeRoomManager(
            redis_url=settings.redis_url,
            redis_pubsub_enabled=settings.redis_pubsub_enabled,
            max_connections_per_room=settings.ws_max_connections_per_room,
            max_connections_per_user=settings.ws_max_connections_per_user,
            rate_limit_messages=settings.ws_rate_limit_messages,
            rate_limit_window_seconds=settings.ws_rate_limit_window_seconds,
            handshake_buffer_max=settings.ws_handshake_buffer_max,
            presence_ttl_seconds=settings.presence_ttl_seconds,
            presence_heartbeat_seconds=settings.presence_heartbeat_seconds,
            redis_socket_timeout_seconds=settings.redis_socket_timeout_seconds,
            redis_socket_connect_timeout_seconds=settings.redis_socket_connect_timeout_seconds,
        )
    return _realtime_manager


def set_realtime_manager(manager: RealtimeRoomManager | None) -> None:
    """Test hook for swapping or resetting the active realtime manager cleanly."""
    global _realtime_manager
    _realtime_manager = manager
