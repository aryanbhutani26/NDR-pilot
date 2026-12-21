from collections import deque
from collections.abc import Callable
import threading
import time
from typing import Protocol

from redis import Redis
from redis.exceptions import RedisError

from app.core.logging import get_logger
from app.core.pii import hash_secret

logger = get_logger(__name__)


class RateLimiter(Protocol):
    """Rate limiter interface for client-side TMS request budgeting."""

    def acquire(self, api_key: str) -> float:
        """Consume one request slot, sleeping if required. Returns seconds waited."""


class InMemoryRateLimiter:
    """Thread-safe sliding-window rate limiter (default 30 requests / 60s per key)."""

    def __init__(
        self,
        max_requests: int = 30,
        window_seconds: float = 60.0,
        time_fn: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._time_fn = time_fn
        self._sleep_fn = sleep_fn
        self._lock = threading.Lock()
        self._windows: dict[str, deque[float]] = {}

    def acquire(self, api_key: str) -> float:
        key_hash = hash_secret(api_key)
        waited = 0.0
        while True:
            with self._lock:
                now = self._time_fn()
                window = self._windows.setdefault(key_hash, deque())
                while window and now - window[0] >= self.window_seconds:
                    window.popleft()
                if len(window) < self.max_requests:
                    window.append(now)
                    return waited
                delay = max(0.01, self.window_seconds - (now - window[0]))
            self._sleep_fn(delay)
            waited += delay


class RedisRateLimiter:
    """Redis sliding-window rate limiter with safe in-memory fallback if Redis is unavailable."""

    def __init__(
        self,
        redis_client: Redis,
        max_requests: int = 30,
        window_seconds: float = 60.0,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._redis = redis_client
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._sleep_fn = sleep_fn
        self._fallback = InMemoryRateLimiter(
            max_requests=max_requests,
            window_seconds=window_seconds,
            sleep_fn=sleep_fn,
        )

    def acquire(self, api_key: str) -> float:
        redis_key = f"tms_rl:{hash_secret(api_key)}"
        waited = 0.0
        while True:
            try:
                now = time.time()
                cutoff = now - self.window_seconds
                pipe = self._redis.pipeline()
                pipe.zremrangebyscore(redis_key, 0, cutoff)
                pipe.zcard(redis_key)
                _, count = pipe.execute()
                if count < self.max_requests:
                    member = f"{now:.6f}:{time.monotonic_ns()}"
                    pipe = self._redis.pipeline()
                    pipe.zadd(redis_key, {member: now})
                    pipe.expire(redis_key, int(self.window_seconds) + 5)
                    pipe.execute()
                    return waited

                oldest = self._redis.zrange(redis_key, 0, 0, withscores=True)
                delay = 0.5
                if oldest:
                    delay = max(0.05, self.window_seconds - (now - float(oldest[0][1])))
                self._sleep_fn(delay)
                waited += delay
            except RedisError as exc:
                logger.warning(
                    "Redis unavailable (%s); falling back to local rate limiter",
                    type(exc).__name__,
                )
                return waited + self._fallback.acquire(api_key)
