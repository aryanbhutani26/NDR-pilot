from app.core.clock import Clock
from app.core.config import Settings
from app.integrations.tms.base import TMSAdapter
from app.integrations.tms.mock_client import MockFaultConfig, MockTMSClient
from app.integrations.tms.real_client import RealTMSClient


def build_tms_adapter(
    settings: Settings,
    fault_config: MockFaultConfig | None = None,
    clock: Clock | None = None,
) -> TMSAdapter:
    """Instantiate the configured TMS adapter without coupling business logic to mock internals."""
    if settings.tms_mode == "mock":
        cfg = fault_config or MockFaultConfig(rate_limit_per_min=settings.tms_rate_limit_per_min)
        return MockTMSClient(
            dataset_path=settings.ndr_dataset_path,
            fault_config=cfg,
            clock=clock,
        )
    return RealTMSClient(base_url=settings.tms_base_url)
