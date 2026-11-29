from datetime import datetime, timezone
from typing import Any
import uuid

SENSITIVE_KEYS = frozenset(
    {
        "token",
        "access_token",
        "refresh_token",
        "jwt",
        "authorization",
        "password",
        "secret",
        "controller_id",
        "authorized_actor_id",
        "actor_id",
        "member_user_id",
        "membership_id",
        "private_notes",
    }
)


def redact_sensitive_payload(value: Any) -> Any:
    """Recursively strip authentication tokens and sensitive actor identifiers from realtime payloads."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            key_lower = str(k).lower()
            if key_lower in SENSITIVE_KEYS or "token" in key_lower or "secret" in key_lower:
                continue
            cleaned[k] = redact_sensitive_payload(v)
        return cleaned
    if isinstance(value, list):
        return [redact_sensitive_payload(item) for item in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    return value


def event_channel_for_room(room_id: str | uuid.UUID) -> str:
    return f"auction:room:{room_id}:events"


def presence_channel_for_room(room_id: str | uuid.UUID) -> str:
    return f"auction:room:{room_id}:presence"


def build_realtime_envelope(
    *,
    room_id: str | uuid.UUID,
    event_type: str,
    payload: dict[str, Any],
    origin_instance_id: str,
    event_id: str | uuid.UUID | None = None,
    sequence_number: int | None = None,
    is_ephemeral: bool = False,
    server_timestamp: datetime | None = None,
) -> dict[str, Any]:
    """Build a structured, redacted realtime event envelope for WebSocket & Redis Pub/Sub."""
    ts = server_timestamp or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return {
        "room_id": str(room_id),
        "event_id": str(event_id or uuid.uuid4()),
        "event_type": event_type,
        "sequence_number": sequence_number,
        "is_ephemeral": is_ephemeral,
        "server_timestamp": ts.astimezone(timezone.utc).isoformat(),
        "origin_instance_id": origin_instance_id,
        "payload": redact_sensitive_payload(payload),
    }
