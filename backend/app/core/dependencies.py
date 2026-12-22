import base64
import hashlib
import os
import threading
import time
from dataclasses import dataclass
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken
from redis import Redis

from app.core.clock import Clock, SystemClock
from app.core.config import Settings, get_settings
from app.integrations.llm import LLMProvider, build_llm_provider
from app.integrations.messaging import WhatsAppProvider, build_whatsapp_provider
from app.integrations.tms import TMSAdapter, build_tms_adapter
from app.integrations.tms.rate_limiter import InMemoryRateLimiter, RateLimiter, RedisRateLimiter
from app.services.conversation_service import ConversationService
from app.services.outreach_service import OutreachDispatcherService
from app.services.tms_service import ReliableTMSService


class EvalKeyVault:
    """Ephemeral, memory-only encrypted store for eval `tms_api_key` across turns.

    Keys are never written to PostgreSQL or logs and expire automatically.
    """

    def __init__(self, secret: str, ttl_seconds: int = 3600) -> None:
        digest = hashlib.sha256(secret.encode("utf-8")).digest()
        self._fernet = Fernet(base64.urlsafe_b64encode(digest))
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[bytes, float]] = {}

    def put(self, conversation_id: str, api_key: str) -> None:
        token = self._fernet.encrypt(api_key.encode("utf-8"))
        with self._lock:
            self._entries[conversation_id] = (token, time.monotonic() + self._ttl)

    def get(self, conversation_id: str) -> str | None:
        with self._lock:
            entry = self._entries.get(conversation_id)
            if entry is None:
                return None
            token, expires_at = entry
            if time.monotonic() > expires_at:
                del self._entries[conversation_id]
                return None
            try:
                return self._fernet.decrypt(token).decode("utf-8")
            except InvalidToken:
                return None


@dataclass
class RuntimeContainer:
    settings: Settings
    clock: Clock
    tms_adapter: TMSAdapter
    rate_limiter: RateLimiter
    tms_service: ReliableTMSService
    llm_provider: LLMProvider
    messaging_provider: WhatsAppProvider
    conversation_service: ConversationService
    outreach_dispatcher: OutreachDispatcherService
    eval_key_vault: EvalKeyVault


def build_runtime_container(
    settings: Settings | None = None,
    clock: Clock | None = None,
    tms_adapter: TMSAdapter | None = None,
    messaging_provider: WhatsAppProvider | None = None,
) -> RuntimeContainer:
    cfg = settings or get_settings()
    active_clock = clock or SystemClock(cfg.default_timezone)
    adapter = tms_adapter or build_tms_adapter(cfg, clock=active_clock)
    use_in_memory_limiter = (
        cfg.app_env == "test"
        or not cfg.redis_url.strip()
        or (os.environ.get("VERCEL") == "1" and "localhost" in cfg.redis_url)
    )
    if use_in_memory_limiter:
        limiter: RateLimiter = InMemoryRateLimiter(max_requests=cfg.tms_rate_limit_per_min)
    else:
        redis_client = Redis.from_url(cfg.redis_url, socket_connect_timeout=1)
        limiter = RedisRateLimiter(
            redis_client=redis_client, max_requests=cfg.tms_rate_limit_per_min
        )

    tms_service = ReliableTMSService(
        adapter=adapter,
        rate_limiter=limiter,
        max_retries=cfg.tms_max_retries,
        base_backoff_seconds=cfg.tms_base_backoff_seconds,
        clock=active_clock,
    )
    llm = build_llm_provider(cfg)
    msg_provider = messaging_provider or build_whatsapp_provider(cfg, clock=active_clock)
    conv_service = ConversationService(
        tms_service=tms_service,
        llm_provider=llm,
        clock=active_clock,
        settings=cfg,
        messaging_provider=msg_provider,
    )
    outreach_dispatcher = OutreachDispatcherService(
        conversation_service=conv_service,
        messaging_provider=msg_provider,
        clock=active_clock,
        settings=cfg,
    )
    return RuntimeContainer(
        settings=cfg,
        clock=active_clock,
        tms_adapter=adapter,
        rate_limiter=limiter,
        tms_service=tms_service,
        llm_provider=llm,
        messaging_provider=msg_provider,
        conversation_service=conv_service,
        outreach_dispatcher=outreach_dispatcher,
        eval_key_vault=EvalKeyVault(secret=cfg.ops_auth_secret),
    )


@lru_cache
def get_runtime_container() -> RuntimeContainer:
    return build_runtime_container()
