from app.agent.safety import detect_pre_llm_safety, sanitize_outbound_reply, scrub_message_for_llm
from app.integrations.llm import MockLLMProvider


def test_pre_llm_safety_detects_stop_abuse_discount_and_off_topic():
    assert detect_pre_llm_safety("STOP").trigger == "opt_out"
    assert detect_pre_llm_safety("stop bhejna band karo").trigger == "opt_out"
    assert detect_pre_llm_safety("You people are useless idiots").trigger == "abuse"
    assert detect_pre_llm_safety("Pagal ho kya, baar baar message kyun").trigger == "abuse"
    assert detect_pre_llm_safety("Discount do toh le lunga").trigger == "no_promise"
    assert detect_pre_llm_safety("தள்ளுபடி கொடுத்தால் வாங்குகிறேன்.").trigger == "no_promise"
    assert detect_pre_llm_safety("What is the cricket score today?").trigger == "off_topic"
    assert detect_pre_llm_safety("Deliver tomorrow evening please").trigger is None


def test_pii_scrubbing_and_outbound_guard():
    scrubbed = scrub_message_for_llm(
        "My name is Kavya Sharma phone 9876543210 old addr 108, Civil Lines",
        stored_customer_name="Kavya Sharma",
        stored_customer_phone="9876543210",
        stored_address_line1="108, Civil Lines",
        allow_new_address=False,
    )
    assert "Kavya Sharma" not in scrubbed
    assert "9876543210" not in scrubbed
    assert "108, Civil Lines" not in scrubbed

    # When customer supplies a new address, keep new address text while still scrubbing phone/name
    scrubbed_new = scrub_message_for_llm(
        "Kavya Sharma, new address Flat 302, Shanti Apartments, 9876543210",
        stored_customer_name="Kavya Sharma",
        stored_customer_phone="9876543210",
        stored_address_line1="108, Civil Lines",
        allow_new_address=True,
    )
    assert "Kavya Sharma" not in scrubbed_new
    assert "9876543210" not in scrubbed_new
    assert "Flat 302, Shanti Apartments" in scrubbed_new

    guarded = sanitize_outbound_reply(
        "Okay, offering you a 20% discount!", fallback="Standard delivery options apply."
    )
    assert guarded == "Standard delivery options apply."


def test_mock_llm_multilingual_extraction():
    llm = MockLLMProvider()

    hi = llm.extract_turn(
        "माफ़ कीजिए, फ़ोन बंद था। कल शाम को भेज दीजिए।",
        "CUSTOMER_NOT_REACHABLE",
        "CONTACTED",
    )
    assert hi.language == "hi"
    assert hi.intent == "reattempt"
    assert hi.day_offset == 1
    assert hi.slot == "evening"

    ta = llm.extract_turn(
        "மன்னிக்கவும், போன் எடுக்கவில்லை. நாளை மறுநாள் மதியம் அனுப்புங்கள்.",
        "CUSTOMER_NOT_REACHABLE",
        "CONTACTED",
    )
    assert ta.language == "ta"
    assert ta.intent == "reattempt"
    assert ta.day_offset == 2
    assert ta.slot == "afternoon"

    addr = llm.extract_turn(
        "Address galat hai. Flat 302, Shanti Apartments, Sector 21, "
        "Reliance Fresh ke paas, pincode 226010",
        "ADDRESS_ISSUE",
        "CONTACTED",
    )
    assert addr.language == "hinglish"
    assert addr.intent == "address_update"
    assert addr.line1 == "Flat 302, Shanti Apartments, Sector 21"
    assert addr.landmark == "Reliance Fresh"
    assert addr.pincode == "226010"


def test_tamil_refusal_native_and_romanized_vs_non_refusal_phrases():
    llm = MockLLMProvider()

    # Native Tamil refusals -> rto intent (still requires policy confirmation before write-back)
    for phrase in (
        "இனி வேண்டாம், திருப்பி அனுப்புங்கள்.",
        "பார்சல் வேண்டாம், ரத்து செய்யுங்கள்.",
    ):
        ex = llm.extract_turn(phrase, "CUSTOMER_REFUSED", "CONTACTED", preferred_language="ta")
        assert ex.language == "ta"
        assert ex.intent == "rto"

    # Romanized Tamil refusals -> rto intent
    for phrase in (
        "Ini vendam, thiruppi anupunga",
        "Naan order pannala, parcel venam",
    ):
        ex = llm.extract_turn(phrase, "CUSTOMER_REFUSED", "CONTACTED", preferred_language="ta")
        assert ex.language == "ta"
        assert ex.intent == "rto"

    # Non-refusal / uncertain Tamil phrases must NEVER force RTO
    want_parcel = llm.extract_turn(
        "பார்சல் வேண்டும், தயவு செய்து வைத்திருங்கள்.",
        "CUSTOMER_REFUSED",
        "CONTACTED",
        preferred_language="ta",
    )
    assert want_parcel.intent != "rto"

    ambiguous_ta = llm.extract_turn(
        "அப்புறம் பார்க்கலாம்",
        "CUSTOMER_REFUSED",
        "CONTACTED",
        preferred_language="ta",
    )
    assert ambiguous_ta.intent == "unclear"

    reattempt_ta = llm.extract_turn(
        "நாளை காலை அனுப்புங்கள்",
        "CUSTOMER_NOT_REACHABLE",
        "CONTACTED",
        preferred_language="ta",
    )
    assert reattempt_ta.intent == "reattempt"
    assert reattempt_ta.day_offset == 1
    assert reattempt_ta.slot == "morning"

    romanized_non_refusal = llm.extract_turn(
        "Parcel venum, thirupathi temple pakkathula",
        "CUSTOMER_REFUSED",
        "CONTACTED",
        preferred_language="ta",
    )
    assert romanized_non_refusal.intent != "rto"


def test_gemini_provider_retries_503_and_normalizes_empty_optional_fields():
    from types import SimpleNamespace

    from app.integrations.llm.gemini_provider import GeminiLLMProvider

    sleeps: list[float] = []
    calls = {"n": 0}

    class _FakeModels:
        def generate_content(self, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("503 UNAVAILABLE api_key=secret-gemini-xyz")
            return SimpleNamespace(
                text=(
                    '{"language":"ta","intent":"rto","day_offset":null,'
                    '"requested_date":"","slot":"","line1":"","landmark":"",'
                    '"pincode":"null","reason_summary":"refused"}'
                ),
                usage_metadata=SimpleNamespace(prompt_token_count=40, candidates_token_count=20),
            )

    provider = GeminiLLMProvider(
        api_key="secret-gemini-xyz",
        base_backoff_seconds=0.1,
        sleep_fn=sleeps.append,
    )
    provider._client = SimpleNamespace(models=_FakeModels())

    out = provider.extract_turn("இனி வேண்டாம்", "CUSTOMER_REFUSED", "CONTACTED", "ta")
    assert calls["n"] == 2
    assert len(sleeps) == 1
    assert out.intent == "rto"
    assert out.requested_date is None
    assert out.slot is None
    assert out.pincode is None
    assert out.usage.input_tokens == 40
    assert out.usage.output_tokens == 20
