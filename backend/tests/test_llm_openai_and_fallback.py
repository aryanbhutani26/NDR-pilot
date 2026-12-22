import json

import httpx
import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.integrations.llm import (
    CircuitBreaker,
    CircuitState,
    ExtractedTurn,
    FallbackChainLLMProvider,
    GeminiLLMProvider,
    LLMProvider,
    LLMUsage,
    MockLLMProvider,
    OpenAILLMProvider,
    ReplyGenerationRequest,
    build_llm_provider,
)
from app.integrations.tms import MockFaultConfig, MockTMSClient
from app.integrations.tms.rate_limiter import InMemoryRateLimiter
from app.models import Conversation
from app.models.enums import ConversationState
from app.services.brand_config import BrandConfigService
from app.services.conversation_service import ConversationService
from app.services.tms_service import ReliableTMSService


def test_openai_provider_extract_reply_retry_and_secret_redaction():
    attempts = {"n": 0}
    sleeps: list[float] = []
    captured_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        captured_headers.append(dict(request.headers))
        body = json.loads(request.content.decode())
        if attempts["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        if "response_format" in body:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "language": "hinglish",
                                        "intent": "reattempt",
                                        "day_offset": 1,
                                        "requested_date": "",
                                        "slot": "morning",
                                        "line1": None,
                                        "landmark": "",
                                        "pincode": "null",
                                        "reason_summary": "tomorrow morning",
                                    }
                                )
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 55, "completion_tokens": 22},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "Kal subah delivery schedule kar dein?"}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 12},
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = OpenAILLMProvider(
        api_key="sk-test-openai-secret-999999",
        model="gpt-4o-mini",
        client=client,
        sleep_fn=sleeps.append,
    )
    extracted = provider.extract_turn(
        "Kal subah bhej do bhai", "CUSTOMER_NOT_REACHABLE", "CONTACTED", "hinglish"
    )
    assert attempts["n"] == 2
    assert sleeps == [1.0]
    assert extracted.language == "hinglish"
    assert extracted.intent == "reattempt"
    assert extracted.day_offset == 1
    assert extracted.slot == "morning"
    assert extracted.requested_date is None
    assert extracted.pincode is None
    assert extracted.usage == LLMUsage(input_tokens=55, output_tokens=22)

    reply, in_tok, out_tok = provider.generate_reply(
        ReplyGenerationRequest(
            language="hinglish",
            brand="boAt",
            reason_code="CUSTOMER_NOT_REACHABLE",
            cod_amount=499,
            workflow_instruction="Ask confirmation",
        )
    )
    assert "Kal subah" in reply
    assert (in_tok, out_tok) == (30, 12)
    assert captured_headers[0]["authorization"] == "Bearer sk-test-openai-secret-999999"

    # Error sanitization must never leak the OpenAI key
    def fail_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="Invalid key sk-test-openai-secret-999999")

    bad_provider = OpenAILLMProvider(
        api_key="sk-test-openai-secret-999999",
        client=httpx.Client(transport=httpx.MockTransport(fail_handler)),
        sleep_fn=lambda _: None,
    )
    with pytest.raises(RuntimeError) as exc_info:
        bad_provider.extract_turn("hi", "CUSTOMER_NOT_REACHABLE", "CONTACTED")
    assert "sk-test-openai-secret-999999" not in str(exc_info.value)


def test_circuit_breaker_open_half_open_and_recovery_lifecycle():
    now = [100.0]
    cb = CircuitBreaker(
        "gemini",
        failure_threshold=2,
        recovery_timeout_seconds=30.0,
        monotonic_fn=lambda: now[0],
    )
    assert cb.state() == CircuitState.CLOSED
    assert cb.allow_request() is True

    cb.record_failure("503 unavailable")
    assert cb.state() == CircuitState.CLOSED
    cb.record_failure("503 unavailable")
    assert cb.state() == CircuitState.OPEN
    assert cb.allow_request() is False

    # Cooldown elapses -> HALF_OPEN allows 1 probe
    now[0] += 30.0
    assert cb.state() == CircuitState.HALF_OPEN
    assert cb.allow_request() is True
    assert cb.allow_request() is False  # concurrent probe blocked until first finishes

    # Probe fails -> re-OPENs
    cb.record_failure("still failing")
    assert cb.state() == CircuitState.OPEN
    assert cb.allow_request() is False

    # Second cooldown -> probe succeeds -> CLOSED
    now[0] += 30.0
    assert cb.allow_request() is True
    cb.record_success()
    assert cb.state() == CircuitState.CLOSED
    assert cb.allow_request() is True


class _CountingFailingProvider(LLMProvider):
    def __init__(self, name: str, *, fail: bool = True) -> None:
        self.provider_name = name
        self.fail = fail
        self.calls = 0

    def extract_turn(
        self,
        sanitized_message: str,
        reason_code: str,
        current_state: str,
        preferred_language: str | None = None,
    ) -> ExtractedTurn:
        self.calls += 1
        if self.fail:
            raise RuntimeError(f"{self.provider_name} outage")
        return ExtractedTurn(
            language="en",
            intent="reattempt",
            day_offset=1,
            slot="morning",
            usage=LLMUsage(input_tokens=15, output_tokens=10),
        )

    def generate_reply(self, request: ReplyGenerationRequest) -> tuple[str, int, int]:
        self.calls += 1
        if self.fail:
            raise RuntimeError(f"{self.provider_name} outage")
        return f"Reply from {self.provider_name}", 12, 8


def test_fallback_chain_trips_circuit_and_never_fails_with_mock_terminal():
    now = [0.0]
    p_gemini = _CountingFailingProvider("gemini", fail=True)
    p_openai = _CountingFailingProvider("openai", fail=False)
    p_mock = MockLLMProvider()

    chain = FallbackChainLLMProvider(
        [("gemini", p_gemini), ("openai", p_openai), ("mock", p_mock)],
        failure_threshold=2,
        recovery_timeout_seconds=60.0,
        monotonic_fn=lambda: now[0],
    )

    # First 2 calls fail on gemini -> trip breaker -> succeed on openai
    ex1 = chain.extract_turn("Deliver tomorrow morning", "CUSTOMER_NOT_REACHABLE", "CONTACTED")
    assert ex1.intent == "reattempt"
    assert chain.active_provider_name == "openai"

    ex2 = chain.extract_turn("Deliver tomorrow morning", "CUSTOMER_NOT_REACHABLE", "CONTACTED")
    assert ex2.intent == "reattempt"
    assert chain.active_provider_name == "openai"
    assert p_gemini.calls == 2

    # 3rd call: gemini breaker is OPEN, so p_gemini is skipped cleanly (calls stays 2)!
    # Also simulate openai failing now -> falls all the way to mock so nothing crashes!
    p_openai.fail = True
    ex3 = chain.extract_turn("Deliver tomorrow morning", "CUSTOMER_NOT_REACHABLE", "CONTACTED")
    assert p_gemini.calls == 2
    assert chain.active_provider_name == "mock"
    assert ex3.intent == "reattempt"
    assert ex3.day_offset == 1
    assert ex3.slot == "morning"

    snap = {item["provider"]: item for item in chain.status_snapshot()}
    assert snap["gemini"]["state"] == "open"
    assert snap["mock"]["state"] == "closed"


def test_build_llm_provider_fallback_factory_configurations():
    both = Settings(
        llm_mode="gemini",
        gemini_api_key="g-test",
        openai_api_key="sk-test-key",
        llm_fallback_enabled=True,
    )
    chain = build_llm_provider(both)
    assert isinstance(chain, FallbackChainLLMProvider)
    assert [s["provider"] for s in chain.status_snapshot()] == ["gemini", "openai", "mock"]

    openai_primary = Settings(
        llm_mode="openai",
        openai_api_key="sk-test-key",
        gemini_api_key="g-test",
        llm_fallback_enabled=True,
    )
    chain2 = build_llm_provider(openai_primary)
    assert isinstance(chain2, FallbackChainLLMProvider)
    assert [s["provider"] for s in chain2.status_snapshot()] == ["openai", "gemini", "mock"]

    explicit_missing_openai = Settings(
        llm_mode="gemini",
        gemini_api_key="g-test",
        openai_api_key="",
        llm_fallback_enabled=True,
        llm_fallback_chain="gemini,openai,mock",
    )
    chain3 = build_llm_provider(explicit_missing_openai)
    assert isinstance(chain3, FallbackChainLLMProvider)
    assert [s["provider"] for s in chain3.status_snapshot()] == ["gemini", "mock"]

    strict_single = Settings(
        llm_mode="openai",
        openai_api_key="sk-test-key",
        llm_fallback_enabled=False,
    )
    assert isinstance(build_llm_provider(strict_single), OpenAILLMProvider)

    eval_strict = build_llm_provider(both, allow_fallback=False)
    assert isinstance(eval_strict, GeminiLLMProvider)


def test_conversation_service_completes_verified_tms_write_through_llm_fallback(
    db_session, sample_ndr_events, frozen_monday_clock
):
    BrandConfigService().seed_pilot_brands(db_session)
    mock_tms = MockTMSClient(
        events=sample_ndr_events,
        fault_config=MockFaultConfig(rate_limit_per_min=500),
        clock=frozen_monday_clock,
    )
    tms_svc = ReliableTMSService(
        adapter=mock_tms,
        rate_limiter=InMemoryRateLimiter(max_requests=500, sleep_fn=lambda _: None),
        clock=frozen_monday_clock,
        sleep_fn=lambda _: None,
    )
    tms_svc.ingest_all_ndr_events(db_session, "k")

    failing_gemini = _CountingFailingProvider("gemini", fail=True)
    chain = FallbackChainLLMProvider(
        [("gemini", failing_gemini), ("mock", MockLLMProvider())],
        failure_threshold=1,
    )
    conv_svc = ConversationService(tms_svc, chain, clock=frozen_monday_clock)

    c = conv_svc.start_conversation(db_session, "DLVTEST1001", "k")
    t1 = conv_svc.handle_customer_message(
        db_session, c.conversation_id, "Deliver tomorrow morning please", "k"
    )
    assert t1.state == ConversationState.AWAITING_CONFIRMATION
    t2 = conv_svc.handle_customer_message(db_session, c.conversation_id, "Yes, correct", "k")
    assert t2.state == ConversationState.RESOLVED
    assert t2.action_executed == "reattempt"
    assert t2.tms_verified is True

    conv = db_session.scalar(select(Conversation).where(Conversation.id == c.conversation_id))
    assert conv is not None and conv.cost_source == "mock"
    # Gemini breaker opened on first failure, so subsequent calls short-circuited cleanly
    assert failing_gemini.calls == 1
