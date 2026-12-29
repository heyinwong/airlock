"""Deterministic cryptographic/checksum & entropy validators for P2 privacy rules."""

from __future__ import annotations

import math
import re
from collections import Counter

_DIGITS_ONLY_RE = re.compile(r"\D+")

# Common placeholder / non-secret tokens that appear in docs & .env.example files
_PLACEHOLDER_MARKERS = (
    "your_",
    "your-",
    "<your",
    "replace_me",
    "replace-me",
    "changeme",
    "change_me",
    "placeholder",
    "example",
    "sample",
    "dummy",
    "redacted",
    "masked",
    "insert_",
    "enter_",
    "todo",
    "none",
    "null",
    "false",
    "true",
    "disabled",
    "enabled",
    "default",
)

# Valid major payment network prefixes (IIN/BIN) paired with allowed lengths
_CARD_PREFIX_LENGTHS: tuple[tuple[re.Pattern[str], set[int]], ...] = (
    (re.compile(r"^4"), {13, 16, 19}),  # Visa
    (re.compile(r"^(?:5[1-5]|222[1-9]|22[3-9]\d|2[3-6]\d{2}|27[01]\d|2720)"), {16}),  # Mastercard
    (re.compile(r"^3[47]"), {15}),  # Amex
    (re.compile(r"^(?:6011|65|64[4-9])"), {16, 19}),  # Discover
    (re.compile(r"^3(?:0[0-5]|[68])"), {14}),  # Diners Club
    (re.compile(r"^35(?:2[89]|[3-8]\d)"), {16}),  # JCB
    (re.compile(r"^62"), {16, 17, 18, 19}),  # UnionPay
)

_ATO_TFN_9_WEIGHTS = (1, 4, 3, 7, 5, 8, 6, 9, 10)
_ATO_TFN_8_WEIGHTS = (10, 7, 8, 4, 6, 3, 5, 1)
_AU_MEDICARE_WEIGHTS = (1, 3, 7, 9, 1, 3, 7, 9)


def digits_only(raw: str) -> str:
    return _DIGITS_ONLY_RE.sub("", raw)


def luhn_checksum_valid(raw: str) -> bool:
    """Validate a numeric string against the ISO/IEC 7812 Luhn algorithm."""
    digits = digits_only(raw)
    if len(digits) < 12 or len(digits) > 19:
        return False
    if len(set(digits)) == 1:
        return False

    total = 0
    for idx, ch in enumerate(reversed(digits)):
        val = ord(ch) - 48
        if idx % 2 == 1:
            val *= 2
            if val > 9:
                val -= 9
        total += val
    return total % 10 == 0


def is_valid_credit_card(raw: str, require_iin_prefix: bool = True) -> bool:
    """Validate credit card candidate using Luhn checksum and optional IIN prefix/length check."""
    digits = digits_only(raw)
    if not luhn_checksum_valid(digits):
        return False
    if not require_iin_prefix:
        return 13 <= len(digits) <= 19
    for pattern, lengths in _CARD_PREFIX_LENGTHS:
        if len(digits) in lengths and pattern.match(digits):
            return True
    return False


def is_valid_au_tfn(raw: str) -> bool:
    """Validate an Australian Tax File Number using the official ATO Mod-11 weighted checksum."""
    digits = digits_only(raw)
    if len(digits) not in (8, 9):
        return False
    if len(set(digits)) == 1:
        return False

    weights = _ATO_TFN_9_WEIGHTS if len(digits) == 9 else _ATO_TFN_8_WEIGHTS
    total = sum((ord(ch) - 48) * w for ch, w in zip(digits, weights))
    return total % 11 == 0


def is_valid_au_medicare(raw: str) -> bool:
    """Validate an Australian Medicare card number (10 or 11 digits with IRN) via Mod-10 checksum.

    Structure:
    - Digit 1: 2..6
    - Digits 1..8 weighted by (1, 3, 7, 9, 1, 3, 7, 9) mod 10 == Digit 9 (check digit)
    - Digit 10: issue number (1..9)
    - Optional Digit 11: individual reference number (IRN, 1..9)
    """
    digits = digits_only(raw)
    if len(digits) not in (10, 11):
        return False
    if digits[0] not in "23456":
        return False
    if digits[9] == "0":
        return False
    if len(digits) == 11 and digits[10] == "0":
        return False

    weighted = sum((ord(digits[i]) - 48) * _AU_MEDICARE_WEIGHTS[i] for i in range(8))
    return (weighted % 10) == (ord(digits[8]) - 48)


def shannon_entropy(text: str) -> float:
    """Compute Shannon entropy in bits per character."""
    if not text:
        return 0.0
    counts = Counter(text)
    length = len(text)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def is_likely_placeholder(value: str) -> bool:
    """Return True if a candidate secret value looks like a docs placeholder or env interpolation."""
    cleaned = value.strip().strip("'\"`")
    if not cleaned:
        return True
    lower = cleaned.lower()
    if cleaned.startswith(("${", "$", "{{", "<")) and cleaned.endswith(("}", ">")):
        return True
    if cleaned.startswith("$") and re.fullmatch(r"\$[A-Z_][A-Z0-9_]*", cleaned):
        return True
    if len(set(lower)) <= 2 and len(lower) >= 4:  # e.g. xxxxxxxx, ******, 000000
        return True
    if any(marker in lower for marker in _PLACEHOLDER_MARKERS):
        return True
    return False


def is_plausible_secret_value(value: str, min_length: int = 8) -> bool:
    """Filter out low-signal config flags while retaining real passwords/tokens in .env lines."""
    cleaned = value.strip().strip("'\"`")
    if len(cleaned) < min_length or is_likely_placeholder(cleaned):
        return False
    if re.fullmatch(r"https?://[^:@\s]+", cleaned):  # plain URL with no embedded password
        return False
    if cleaned.startswith(("/", "./", "../")):  # file path
        return False

    classes = sum(
        [
            bool(re.search(r"[a-z]", cleaned)),
            bool(re.search(r"[A-Z]", cleaned)),
            bool(re.search(r"\d", cleaned)),
            bool(re.search(r"[^A-Za-z0-9]", cleaned)),
        ]
    )
    entropy = shannon_entropy(cleaned)
    return entropy >= 2.75 or (classes >= 2 and entropy >= 2.3)


def mask_preview(secret: str) -> str:
    """Create a safe non-reversible audit preview (never writes raw secrets to disk)."""
    s = secret.strip()
    if len(s) <= 6:
        return "••••••"
    if len(s) <= 12:
        return f"{s[:2]}••••{s[-2:]}"
    return f"{s[:4]}••••••{s[-4:]}"
