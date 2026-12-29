"""Unit tests for Luhn, Australian ATO TFN Mod-11, Medicare Mod-10, and entropy validators."""

from airlock.privacy.validators import (
    is_likely_placeholder,
    is_plausible_secret_value,
    is_valid_au_medicare,
    is_valid_au_tfn,
    is_valid_credit_card,
    luhn_checksum_valid,
    mask_preview,
)


def _make_valid_tfn_9(first8: str) -> str:
    """Compute a mathematically valid 9-digit ATO TFN by solving the 9th digit for Mod-11 == 0."""
    weights = (1, 4, 3, 7, 5, 8, 6, 9, 10)
    partial = sum(int(d) * w for d, w in zip(first8, weights[:8]))
    # Need (partial + 10 * d9) % 11 == 0 => d9 == partial % 11 (since 10 == -1 mod 11)
    d9 = partial % 11
    assert 0 <= d9 <= 9
    return f"{first8}{d9}"


def _make_valid_medicare(first8: str, issue: str = "1", irn: str = "") -> str:
    weights = (1, 3, 7, 9, 1, 3, 7, 9)
    check = sum(int(d) * w for d, w in zip(first8, weights)) % 10
    return f"{first8}{check}{issue}{irn}"


def test_luhn_and_credit_cards():
    # Valid test cards (standard ISO test numbers)
    assert luhn_checksum_valid("4532 0151 1283 0366")
    assert is_valid_credit_card("4532 0151 1283 0366")  # Visa 16
    assert is_valid_credit_card("3782-822463-10005")    # Amex 15
    assert is_valid_credit_card("5555 5555 5555 4444")  # Mastercard 16

    # Invalid Luhn (flipped last digit)
    assert not is_valid_credit_card("4532 0151 1283 0367")
    # Invalid IIN prefix (starts with 9) even if Luhn passes
    assert not is_valid_credit_card("9999 9999 9999 9993")
    # Repeated digits rejected
    assert not is_valid_credit_card("4444 4444 4444 4444")


def test_au_tfn_mod11():
    valid_tfn = _make_valid_tfn_9("87654321")  # check digit solved for Mod-11
    assert is_valid_au_tfn(valid_tfn)
    assert is_valid_au_tfn(f"{valid_tfn[:3]} {valid_tfn[3:6]} {valid_tfn[6:]}")
    assert is_valid_au_tfn(f"{valid_tfn[:3]}-{valid_tfn[3:6]}-{valid_tfn[6:]}")

    # Flip last digit -> fails Mod-11
    bad_last = str((int(valid_tfn[-1]) + 1) % 10)
    assert not is_valid_au_tfn(valid_tfn[:-1] + bad_last)
    assert not is_valid_au_tfn("000000000")
    assert not is_valid_au_tfn("1234567")


def test_au_medicare_mod10():
    med10 = _make_valid_medicare("21234567", issue="1")
    med11 = _make_valid_medicare("34567891", issue="2", irn="1")
    assert is_valid_au_medicare(med10)
    assert is_valid_au_medicare(f"{med10[:4]} {med10[4:9]} {med10[9]}")
    assert is_valid_au_medicare(med11)

    # Wrong check digit
    bad_check = str((int(med10[8]) + 1) % 10)
    assert not is_valid_au_medicare(med10[:8] + bad_check + med10[9:])
    # Invalid leading digit (must be 2..6)
    assert not is_valid_au_medicare("1123456781")
    # Issue number 0 invalid
    assert not is_valid_au_medicare(med10[:9] + "0")


def test_placeholder_and_entropy_filters():
    assert is_likely_placeholder("YOUR_OPENAI_API_KEY")
    assert is_likely_placeholder("${DATABASE_PASSWORD}")
    assert is_likely_placeholder("xxxxxxxxxxxx")
    assert is_likely_placeholder("changeme")

    assert not is_plausible_secret_value("disabled")
    assert not is_plausible_secret_value("https://api.example.com/v1")
    assert not is_plausible_secret_value("/usr/local/bin/secret")
    assert is_plausible_secret_value("Tr0ub4dor&3!XyZ")
    assert is_plausible_secret_value("a9f8d7c6b5e4a3d291")


def test_mask_preview_never_exposes_full_secret():
    secret = "sk-proj-AbCdEf1234567890XyZ999"
    preview = mask_preview(secret)
    assert "••••" in preview
    assert secret not in preview
    assert len(preview) < len(secret)
