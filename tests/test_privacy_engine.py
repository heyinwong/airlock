"""Comprehensive P2 tests for modern 2026/2027 secret rules, AU PII, multi-span, and FP guards."""

from airlock.privacy.engine import PrivacyEngine
from airlock.types import OCRLine, OCRSegment, PrecisionMode, Rect


def _valid_tfn() -> str:
    weights = (1, 4, 3, 7, 5, 8, 6, 9, 10)
    first8 = "87654321"
    d9 = sum(int(d) * w for d, w in zip(first8, weights[:8])) % 11
    return f"{first8[:3]} {first8[3:6]} {first8[6:8]}{d9}"


def _valid_medicare() -> str:
    weights = (1, 3, 7, 9, 1, 3, 7, 9)
    first8 = "24567891"
    check = sum(int(d) * w for d, w in zip(first8, weights)) % 10
    return f"{first8[:4]} {first8[4:8]}{check} 1"


def test_modern_ai_cloud_and_jwt_secrets_detected_surgically():
    engine = PrivacyEngine(profile="developer", use_semantic_model=False)
    # Build synthetic test tokens dynamically so static secret scanners do not false-positive
    openai_tok = "sk-" + "proj-AbCdEf1234567890XyZ987654"
    anth_tok = "sk-" + "ant-api03-XyZ1234567890abcdefGHIJKL"
    gcp_tok = "AIza" + "SyDaGmWKa4JsXZ-HjGw7ISLn_3namBGqeQe"
    aws_tok = "AKIA" + "IOSFODNN7EXAMPLE"
    gh_tok = "ghp_" + "1234567890abcdefghijklmnopqrstuvwxyz"
    stripe_tok = "sk_" + "live_51N9xAbCdEfGhIjKlMnOpQrSt"
    slack_tok = "xoxb-" + "1234567890-abcdef123456"
    jwt_tok = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
        "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    )
    samples = [
        (f"OPENAI_API_KEY={openai_tok}", "OPENAI_KEY", openai_tok),
        (f"ANTHROPIC_API_KEY={anth_tok}", "ANTHROPIC_KEY", anth_tok),
        (f"GCP_KEY={gcp_tok}", "GOOGLE_API_KEY", gcp_tok),
        (f"AWS_ACCESS_KEY_ID={aws_tok}", "AWS_ACCESS_KEY", aws_tok),
        (f"GH_TOKEN={gh_tok}", "GITHUB_TOKEN", gh_tok),
        (f"STRIPE_SECRET={stripe_tok}", "STRIPE_KEY", stripe_tok),
        (f"SLACK_BOT={slack_tok}", "SLACK_TOKEN", slack_tok),
        (f"Authorization: Bearer {jwt_tok}", "JWT_TOKEN", jwt_tok),
        (
            "DATABASE_URL=postgresql://admin:Sup3rS3cretP@ss!@db.internal:5432/prod",
            "DB_URI_PASS",
            "Sup3rS3cretP@ss!",
        ),
        ("-----BEGIN OPENSSH PRIVATE KEY-----", "PEM_KEY", "-----BEGIN OPENSSH PRIVATE KEY-----"),
    ]
    for line, expected_rule, expected_secret in samples:
        spans = engine.detect_spans_in_text(line)
        assert spans, f"Failed to detect secret in: {line}"
        rules = {s.rule_name for s in spans}
        assert expected_rule in rules, f"Expected {expected_rule} in {rules} for {line}"
        matched = next(s for s in spans if s.rule_name == expected_rule)
        # Value-only precision: secret value is isolated without swallowing key prefix!
        assert matched.matched_text == expected_secret


def test_env_placeholders_do_not_false_positive():
    engine = PrivacyEngine(profile="developer", use_semantic_model=False)
    safe_lines = [
        "OPENAI_API_KEY=YOUR_API_KEY_HERE",
        "DB_PASSWORD=${POSTGRES_PASSWORD}",
        "AUTH_TOKEN=disabled",
        "API_KEY=xxxxxxxxxxxx",
        "WEBHOOK_URL=https://hooks.example.com/status",
    ]
    for line in safe_lines:
        spans = engine.detect_spans_in_text(line)
        assert not spans, f"Unexpected false positive on safe placeholder line: {line} -> {spans}"


def test_au_pii_tfn_medicare_bsb_phone_and_luhn_card():
    engine = PrivacyEngine(profile="au_personal", use_semantic_model=False)
    tfn = _valid_tfn()
    med = _valid_medicare()

    # Valid AU entities
    s_tfn = engine.detect_spans_in_text(f"Employee TFN: {tfn}")
    assert any(s.rule_name == "AU_TFN" and s.matched_text == tfn for s in s_tfn)

    # Standalone formatted valid TFN without keyword
    s_tfn_bare = engine.detect_spans_in_text(f"Ref {tfn} confirmed")
    assert any(s.rule_name == "AU_TFN" for s in s_tfn_bare)

    # Invalid TFN rejected under strict_checksums=True
    assert not engine.detect_spans_in_text("Employee TFN: 123 456 780")

    # Valid Medicare (labeled and standalone)
    s_med = engine.detect_spans_in_text(f"Medicare card: {med}")
    assert any(s.rule_name == "AU_MEDICARE" and s.matched_text == med for s in s_med)
    assert any(s.rule_name == "AU_MEDICARE" for s in engine.detect_spans_in_text(f"Card {med} on file"))

    # Spaced AU mobile & landline
    assert any(s.rule_name == "AU_PHONE" for s in engine.detect_spans_in_text("Mobile: 0412 345 678"))
    assert any(s.rule_name == "AU_PHONE" for s in engine.detect_spans_in_text("Office: +61 2 9876 5432"))

    # BSB + Account
    s_bsb = engine.detect_spans_in_text("BSB: 062-000 Account Number: 10293847")
    assert any(s.rule_name == "AU_BSB" and s.matched_text == "062-000" for s in s_bsb)
    assert any(s.rule_name == "BANK_ACCOUNT" for s in s_bsb)

    # Luhn valid vs invalid credit card
    assert any(s.rule_name == "CREDIT_CARD" for s in engine.detect_spans_in_text("Visa 4532 0151 1283 0366"))
    assert not engine.detect_spans_in_text("Order ID 4532 0151 1283 0367")  # Fails Luhn!


def test_multi_span_line_produces_separate_narrow_redaction_boxes():
    engine = PrivacyEngine(profile="au_personal", use_semantic_model=False)
    tfn = _valid_tfn()
    text = f"Contact alice@example.com or TFN: {tfn} today"
    line = OCRLine(
        frame_id=1,
        text=text,
        normalized_text=text.lower(),
        box=Rect(20, 40, 600, 24),
        segments=[OCRSegment(text=text, char_start=0, char_end=len(text), box=Rect(20, 40, 600, 24))],
        cache_key="line1",
    )
    boxes, stats = engine.scan_lines([line], region_width=800, region_height=400, use_temporal=False)
    assert len(boxes) == 2
    assert {b.rule_name for b in boxes} == {"EMAIL", "AU_TFN"}
    # Total span area must be strictly smaller than full line area
    total_span_area = sum(b.rect.area for b in boxes)
    assert total_span_area < line.box.area * 0.75

    # Compare with LINE mode
    engine.set_precision_mode(PrecisionMode.LINE)
    line_boxes, _ = engine.scan_lines([line], region_width=800, region_height=400, use_temporal=False)
    assert all(not b.is_span_level for b in line_boxes)


def test_explanatory_text_false_positive_guard():
    engine = PrivacyEngine(profile="general", use_semantic_model=False)
    safe = "Documentation about policy examples such as passport or transcript categories only."
    assert not engine.detect_spans_in_text(safe)


def test_person_name_case_insensitive_label_capitalized_value():
    engine = PrivacyEngine(profile="general", use_semantic_model=False)
    spans = engine.detect_spans_in_text("Full Name: Alex Mercer")
    assert any(s.rule_name == "PERSON_NAME" and s.matched_text == "Alex Mercer" for s in spans)


def test_ocr_homoglyph_folding_preserves_exact_span_offsets():
    engine = PrivacyEngine(profile="developer", use_semantic_model=False)
    # Menlo slashed-zero Ø and Cyrillic і (U+0456) misreads from Apple Vision
    text = "ANTHROPIC_API_KEY=sk-ant-ap\u0456\u00d83-XyZ1234567890abcdefGHIJKL"
    spans = engine.detect_spans_in_text(text)
    assert any(s.rule_name == "ANTHROPIC_KEY" for s in spans)
    s = next(x for x in spans if x.rule_name == "ANTHROPIC_KEY")
    assert s.start == text.index("sk-ant-")
    assert s.end == len(text)


def test_bank_account_number_does_not_swallow_label_word():
    engine = PrivacyEngine(profile="developer", use_semantic_model=False)
    spans = engine.detect_spans_in_text("Bank account number: 1029384756")
    assert len(spans) == 1
    assert spans[0].rule_name == "BANK_ACCOUNT"
    assert spans[0].matched_text == "1029384756"
    # Safe prose with no digits must not trigger
    assert not engine.detect_spans_in_text("Bank account details are stored safely.")


def test_passport_number_masks_value_only():
    engine = PrivacyEngine(profile="developer", use_semantic_model=False)
    spans = engine.detect_spans_in_text("Passport number: E12345678")
    assert len(spans) == 1
    assert spans[0].rule_name == "ID_DOC"
    assert spans[0].matched_text == "E12345678"


def test_student_number_natural_phrasing():
    engine = PrivacyEngine(profile="au_personal", use_semantic_model=False)
    spans = engine.detect_spans_in_text("my student number is 8891060")
    assert len(spans) == 1
    assert spans[0].rule_name == "STUDENT_ID"
    assert spans[0].matched_text == "8891060"


def test_semantic_loading_does_not_poison_cache_and_filters_pronouns():
    class _FakeSemantic:
        enabled = True
        installed = True
        status = "loading"
        model = None
        ready = False

        def predict(self, texts, enabled_categories, threshold=0.5, block_on_load=False):
            if not self.ready:
                return None  # Still loading asynchronously
            out = []
            for t in texts:
                ents = []
                if "north sydney" in t:
                    ents.append(
                        {
                            "label": "person name",
                            "category": "PII",
                            "text": "I",
                            "score": 0.94,
                            "start": 0,
                            "end": 1,
                        }
                    )
                    pos = t.index("north sydney")
                    ents.append(
                        {
                            "label": "home address",
                            "category": "Location",
                            "text": "north sydney",
                            "score": 0.99,
                            "start": pos,
                            "end": pos + len("north sydney"),
                        }
                    )
                out.append(ents)
            return out

    engine = PrivacyEngine(profile="developer", use_semantic_model=False, semantic_min_interval_seconds=0.0)
    fake = _FakeSemantic()
    engine.semantic_detector = fake

    # 1. While model is loading (predict returns None), cache MUST remain empty
    first = engine.analyze_text_lines(["I live in north sydney"])
    assert first == [[]]
    assert engine.semantic_cache == {}

    # 2. Once model finishes loading, pronoun "I" is filtered and "north sydney" is masked
    fake.ready = True
    fake.status = "ready"
    fake.model = object()
    second = engine.analyze_text_lines(["I live in north sydney"])
    assert len(second[0]) == 1
    assert second[0][0].rule_name == "NLP:LOCATION"
    assert second[0][0].matched_text == "north sydney"



