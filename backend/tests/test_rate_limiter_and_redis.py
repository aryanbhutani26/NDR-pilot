import pytest
from redis import Redis

from app.core.config import get_settings
from app.integrations.tms.rate_limiter import InMemoryRateLimiter, RedisRateLimiter
from app.integrations.tms.real_client import RealTMSClient


def test_in_memory_rate_limiter_enforces_window():
    now = [100.0]
    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    limiter = InMemoryRateLimiter(
        max_requests=3,
        window_seconds=60.0,
        time_fn=lambda: now[0],
        sleep_fn=fake_sleep,
    )
    for _ in range(3):
        assert limiter.acquire("raw-secret-key") == 0.0

    waited = limiter.acquire("raw-secret-key")
    assert waited >= 60.0
    assert len(sleeps) == 1


def test_redis_rate_limiter_hashes_key_and_budgets_requests():
    settings = get_settings()
    client = Redis.from_url(settings.redis_url)
    raw_key = "super-secret-tms-key-do-not-store"
    sleeps: list[float] = []
    try:
        # Clean any prior test keys
        for k in client.keys("tms_rl:*"):
            client.delete(k)

        limiter = RedisRateLimiter(
            redis_client=client,
            max_requests=2,
            window_seconds=5.0,
            sleep_fn=sleeps.append,
        )
        assert limiter.acquire(raw_key) == 0.0
        assert limiter.acquire(raw_key) == 0.0

        keys = [k.decode() for k in client.keys("tms_rl:*")]
        assert len(keys) == 1
        assert raw_key not in keys[0]
    finally:
        for k in client.keys("tms_rl:*"):
            client.delete(k)
        client.close()


def test_real_tms_client_requires_configured_base_url():
    real = RealTMSClient(base_url="")
    with pytest.raises(ValueError, match="TMS_BASE_URL"):
        real.list_ndr_events("any-key")
