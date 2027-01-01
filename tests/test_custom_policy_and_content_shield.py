"""Tests for CustomPolicyStore (block/allow, file/PDF import, NL compiler) & ONNX Toxicity Shield."""

from __future__ import annotations

from airlock.privacy.content_shield import (
    OptionalToxicityDetector,
    is_toxicity_onnx_installed,
    resolve_local_toxicity_snapshot,
)
from airlock.privacy.custom_policy import (
    CustomPolicyStore,
    compile_natural_language_offline,
    extract_personal_terms_from_document,
    extract_terms_from_wordlist_file,
)
from airlock.privacy.engine import PrivacyEngine
from airlock.types import OCRLine, Rect


def test_blocklist_and_allowlist_override_all_detectors(tmp_path):
    store = CustomPolicyStore(path=tmp_path / "custom_policy.json")
    store.add_block_term("Project Phoenix", label="SECRET_PROJ")
    store.add_allow_term("demo@example.com")
    store.save()

    # Reload from disk to verify persistence
    reloaded = CustomPolicyStore(path=tmp_path / "custom_policy.json")
    engine = PrivacyEngine(profile="developer", custom_policy=reloaded, use_semantic_model=False)

    # Custom blocklist masks "Project Phoenix" cleanly
    s1 = engine.detect_spans_in_text("Roadmap for Project Phoenix launches next week")
    assert any(s.rule_name == "SECRET_PROJ" and s.matched_text == "Project Phoenix" for s in s1)

    # Allowlist strictly overrides built-in EMAIL rule on demo@example.com, while still masking other emails
    assert not engine.detect_spans_in_text("Contact demo@example.com for public docs")
    s2 = engine.detect_spans_in_text("Contact private@corp.au for billing")
    assert any(s.rule_name == "EMAIL" and s.matched_text == "private@corp.au" for s in s2)


def test_wordlist_and_personal_document_import(tmp_path):
    csv_file = tmp_path / "spoilers.csv"
    csv_file.write_text("term,notes\nDune Messiah,book\nSandworm Ending,plot\n", encoding="utf-8")
    terms = extract_terms_from_wordlist_file(csv_file)
    assert terms == ["Dune Messiah", "Sandworm Ending"]

    resume = tmp_path / "resume.md"
    resume.write_text(
        "Full Name: Jordan Taylor\n"
        "Contact Email: jordan.taylor@example.com.au\n"
        "Mobile: 0412 345 678\n"
        "Bank account number: 1029384756\n",
        encoding="utf-8",
    )
    engine = PrivacyEngine(profile="developer", use_semantic_model=False)
    extracted = extract_personal_terms_from_document(resume, engine)
    extracted_terms = {t for t, _ in extracted}
    assert "Jordan Taylor" in extracted_terms
    assert "jordan.taylor@example.com.au" in extracted_terms
    assert "0412 345 678" in extracted_terms
    assert "1029384756" in extracted_terms


def test_natural_language_offline_compiler_bilingual():
    import re

    p_en = compile_natural_language_offline(
        'Hide "Dune 3", PROJ- prefixed IDs, and cyberbullying; never hide test@example.com'
    )
    assert any(b.term == "Dune 3" for b in p_en.block_terms)
    assert any(a.term == "test@example.com" for a in p_en.allow_terms)
    assert any(re.search(r.pattern, "PROJ-4821") for r in p_en.custom_regexes)
    assert p_en.enable_toxicity is True

    p_zh = compile_natural_language_offline(
        "帮我遮住 沙丘3、ORD- 开头 的编号和网暴评论，但是不要遮 example.com"
    )
    assert any("沙丘3" in b.term for b in p_zh.block_terms)
    assert any("example.com" in a.term for a in p_zh.allow_terms)
    assert any(re.search(r.pattern, "ORD-9910") for r in p_zh.custom_regexes)
    assert p_zh.enable_toxicity is True


def test_cyberbullying_and_content_shield_end_to_end():
    tox = OptionalToxicityDetector(enabled=True, threshold=0.72)
    lines = [
        "You are a pathetic loser, nobody likes you and you should quit.",
        "你这个废物东西赶紧滚出去",
        "Let's kill the zombie worker process and restart nginx.",
        "Please review the pull request before Friday.",
    ]
    block = is_toxicity_onnx_installed() and resolve_local_toxicity_snapshot() is not None
    scores = tox.score_lines(lines, block_on_load=block)
    # CJK harassment always caught deterministically; English ONNX caught when model is cached locally
    assert scores[1] is not None
    assert scores[2] is None  # Benign dev phrase must NOT false-positive!
    assert scores[3] is None
    if block:
        assert scores[0] is not None
        assert scores[0]["score"] >= 0.72

        # Verify PrivacyEngine integrates Toxicity Shield and respects Allowlist
        store = CustomPolicyStore(path=None)
        store.add_allow_term("pathetic loser")
        eng = PrivacyEngine(
            profile="content_guard",
            custom_policy=store,
            use_semantic_model=False,
            use_toxicity_shield=True,
            semantic_block_on_load=True,
        )
        ocr_lines = [
            OCRLine(1, lines[0], lines[0].lower(), Rect(10, 10, 500, 24), cache_key="l0"),
            OCRLine(1, "Shut up you idiot, nobody wants you here.", "shut up you idiot, nobody wants you here.", Rect(10, 40, 500, 24), cache_key="l1"),
        ]
        boxes, _ = eng.scan_lines(ocr_lines, 800, 400, use_temporal=False, allow_semantic_inference=True)
        # l0 was explicitly allow-listed, l1 MUST be hidden as ContentSafety
        assert len(boxes) == 1
        assert boxes[0].category == "ContentSafety"
