from app.core.clock import Clock
from app.core.config import Settings
from app.integrations.messaging.base import WhatsAppProvider
from app.integrations.messaging.providers import (
    DatabaseOnlyWhatsAppProvider,
    MockWhatsAppProvider,
)


def build_whatsapp_provider(
    settings: Settings, *, clock: Clock | None = None
) -> WhatsAppProvider:
    if settings.messaging_mode == "mock":
        return MockWhatsAppProvider(clock=clock)
    return DatabaseOnlyWhatsAppProvider()
