from collections import deque
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import logging
import re
from threading import Lock
import time

import redis

from app.config import Settings

logger = logging.getLogger(__name__)

_ATOMIC_INCR_EXPIRE_LUA = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
  redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1]))
end
return current
"""

_BID_PATH_RE = re.compile(r"^/api/v1/simulation-rooms/[^/]+/lots/[^/]+/bids/?$")
_HEAVY_WRITE_RE = re.compile(
    r"^/api/v1/(?:simulation-rooms(?:/[^/]+/(?:generate-lots|analysis/retry|reports/.*|franchises/[^/]+/reports/.*))?|rules)/?$"
)


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    bucket: str
    limit: int
    remaining: int
    retry_after_seconds: int


def classify_http_rate_bucket(method: str, path: str, settings: Settings) -> tuple[str, int, int] | None:
    """Return (bucket, max_requests, window_seconds) or None when route should not be throttled."""
    norm_method = method.upper()
    norm_path = path.rstrip("/") or "/"
    if norm_method in ("OPTIONS", "HEAD") or norm_path in ("/", "/health", "/api/v1/health/db"):
        return None
    window = max(1, int(settings.http_rate_limit_window_seconds))
    if norm_method == "POST" and _BID_PATH_RE.match(norm_path):
        return ("bid", max(1, int(settings.http_rate_limit_bid_max)), window)
    if norm_method in ("POST", "DELETE") or (
        norm_method == "GET" and "/reports/" in norm_path and (norm_path.endswith(".pdf") or norm_path.endswith(".csv"))
    ):
        if _HEAVY_WRITE_RE.match(norm_path) or "/reports/" in norm_path:
            return ("heavy", max(1, int(settings.http_rate_limit_write_max)), window)
    return ("read", max(1, int(settings.http_rate_limit_read_max)), window)


class HttpRateLimiter:
    """Distributed Redis HTTP rate limiter with bounded socket timeouts and safe local fallback."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._local_windows: dict[str, deque[float]] = {}
        self._redis_clients: dict[str, redis.Redis] = {}

    def reset_local(self) -> None:
        with self._lock:
            self._local_windows.clear()

    def _get_redis(self, redis_url: str, timeout_s: float, connect_timeout_s: float) -> redis.Redis:
        key = f"{redis_url}|{timeout_s}|{connect_timeout_s}"
        client = self._redis_clients.get(key)
        if client is None:
            client = redis.Redis.from_url(
                redis_url,
                decode_responses=True,
                socket_timeout=max(0.2, min(1.5, timeout_s)),
                socket_connect_timeout=max(0.2, min(1.0, connect_timeout_s)),
            )
            self._redis_clients[key] = client
        return client

    def _reset_redis(self, redis_url: str) -> None:
        for k in [key for key in self._redis_clients if key.startswith(f"{redis_url}|")]:
            client = self._redis_clients.pop(k, None)
            if client is not None:
                with suppress(Exception):
                    client.close()

    def check(
        self,
        *,
        bucket: str,
        actor_key: str,
        limit: int,
        window_seconds: int,
        settings: Settings,
    ) -> RateLimitDecision:
        if not settings.http_rate_limit_enabled:
            return RateLimitDecision(True, bucket, limit, limit, 0)

        key_digest = hashlib.sha256(actor_key.encode("utf-8")).hexdigest()[:24]
        if settings.redis_pubsub_enabled and settings.redis_url:
            slot = int(time.time() // window_seconds)
            redis_key = f"auction:ratelimit:http:{bucket}:{key_digest}:{slot}"
            try:
                client = self._get_redis(
                    settings.redis_url,
                    settings.redis_socket_timeout_seconds,
                    settings.redis_socket_connect_timeout_seconds,
                )
                count = int(client.eval(_ATOMIC_INCR_EXPIRE_LUA, 1, redis_key, window_seconds))
                remaining = max(0, limit - count)
                if count > limit:
                    retry_after = max(1, window_seconds - int(time.time() % window_seconds))
                    return RateLimitDecision(False, bucket, limit, 0, retry_after)
                return RateLimitDecision(True, bucket, limit, remaining, 0)
            except Exception as exc:
                self._reset_redis(settings.redis_url)
                logger.warning("HTTP rate limiter falling back to local memory (%s)", exc)

        now = time.monotonic()
        cutoff = now - window_seconds
        local_key = f"{bucket}:{key_digest}"
        with self._lock:
            dq = self._local_windows.setdefault(local_key, deque())
            while dq and dq[0] < cutoff:
                dq.popleft()
            if len(dq) >= limit:
                retry_after = max(1, int(window_seconds - (now - dq[0])) + 1)
                return RateLimitDecision(False, bucket, limit, 0, retry_after)
            dq.append(now)
            return RateLimitDecision(True, bucket, limit, max(0, limit - len(dq)), 0)


_http_rate_limiter = HttpRateLimiter()


def get_http_rate_limiter() -> HttpRateLimiter:
    return _http_rate_limiter
