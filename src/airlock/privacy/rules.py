"""Modern 2026/2027 deterministic privacy & secret-leak detection rules."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from airlock.privacy.validators import (
    is_likely_placeholder,
    is_plausible_secret_value,
    is_valid_au_medicare,
    is_valid_au_tfn,
    is_valid_credit_card,
)

ValidatorFn = Callable[[str, re.Match[str], str, bool], bool]


@dataclass(frozen=True, slots=True)
class RuleSpec:
    """Declarative deterministic pattern rule with optional span group & checksum validator."""

    name: str
    category: str
    pattern: re.Pattern[str]
    confidence: float = 0.96
    secret_group: str | None = "secret"
    validator: ValidatorFn | None = None
    weak_context: bool = False


def _validate_credit_card(secret: str, match: re.Match[str], line_text: str, strict: bool) -> bool:
    if is_valid_credit_card(secret, require_iin_prefix=True):
        return True
    if not strict:
        lower = line_text.lower()
        if any(k in lower for k in ("card number", "credit card", "company card", "debit card", "visa", "mastercard")):
            return True
    return False


def _validate_tfn_labeled(secret: str, match: re.Match[str], line_text: str, strict: bool) -> bool:
    if is_valid_au_tfn(secret):
        return True
    return not strict


def _validate_tfn_standalone(secret: str, match: re.Match[str], line_text: str, strict: bool) -> bool:
    # Standalone 9-digit numbers require BOTH ATO Mod-11 checksum AND non-phone/date sanity
    if not is_valid_au_tfn(secret):
        return False
    lower = line_text.lower()
    if any(k in lower for k in ("tfn", "tax", "ato", "payroll", "super", "abn", "employee", "onboarding")):
        return True
    # Only fire unlabeled without context if formatted clearly as "NNN NNN NNN" or "NNN-NNN-NNN"
    return bool(re.fullmatch(r"\d{3}[ -]\d{3}[ -]\d{3}", secret.strip()))


def _validate_medicare_labeled(secret: str, match: re.Match[str], line_text: str, strict: bool) -> bool:
    if is_valid_au_medicare(secret):
        return True
    return not strict


def _validate_medicare_standalone(secret: str, match: re.Match[str], line_text: str, strict: bool) -> bool:
    return is_valid_au_medicare(secret)


def _validate_env_secret(secret: str, match: re.Match[str], line_text: str, strict: bool) -> bool:
    return is_plausible_secret_value(secret, min_length=8)


def _validate_labeled_credential(secret: str, match: re.Match[str], line_text: str, strict: bool) -> bool:
    return not is_likely_placeholder(secret)


def build_builtin_rules(enabled_categories: dict[str, bool]) -> list[RuleSpec]:
    """Compile active built-in deterministic rules for the enabled privacy categories."""
    rules: list[RuleSpec] = []

    def add(
        category: str,
        name: str,
        pattern: str,
        confidence: float = 0.96,
        flags: int = re.IGNORECASE,
        secret_group: str | None = "secret",
        validator: ValidatorFn | None = None,
        weak_context: bool = False,
    ) -> None:
        if not enabled_categories.get(category, False):
            return
        rules.append(
            RuleSpec(
                name=name,
                category=category,
                pattern=re.compile(pattern, flags),
                confidence=confidence,
                secret_group=secret_group,
                validator=validator,
                weak_context=weak_context,
            )
        )

    # =========================================================================
    # 1. SECURITY — 2026/2027 AI, Cloud, SaaS, JWT, PEM, DB URIs, .env secrets
    # =========================================================================
    add(
        "Security",
        "ANTHROPIC_KEY",
        r"\b(?P<secret>sk-ant-(?:api\d{2}|admin\d{2}|oat\d{2})-[A-Za-z0-9_-]{20,})\b",
        confidence=0.995,
        flags=0,
    )
    add(
        "Security",
        "OPENAI_KEY",
        r"\b(?P<secret>[sS]k[-–](?:[pP]roj|[sS]vcacct|[aA]dmin)[-–][A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9]{32,})\b",
        confidence=0.995,
        flags=0,
    )
    add(
        "Security",
        "GOOGLE_API_KEY",
        r"\b(?P<secret>AIza[0-9A-Za-z\-_]{35})\b",
        confidence=0.995,
        flags=0,
    )
    add(
        "Security",
        "AWS_ACCESS_KEY",
        r"\b(?P<secret>(?:AKIA|ASIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA)[0-9A-Z]{16})\b",
        confidence=0.99,
        flags=0,
    )
    add(
        "Security",
        "GITHUB_TOKEN",
        r"\b(?P<secret>(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{22,}))\b",
        confidence=0.995,
        flags=0,
    )
    add(
        "Security",
        "GITLAB_TOKEN",
        r"\b(?P<secret>glpat-[A-Za-z0-9\-_]{20,})\b",
        confidence=0.99,
        flags=0,
    )
    add(
        "Security",
        "STRIPE_KEY",
        r"\b(?P<secret>(?:sk|rk)_(?:live|test)_[0-9A-Za-z]{16,})\b",
        confidence=0.995,
        flags=0,
    )
    add(
        "Security",
        "SLACK_TOKEN",
        r"\b(?P<secret>xox[baprs]-[0-9A-Za-z-]{10,})\b",
        confidence=0.99,
        flags=0,
    )
    add(
        "Security",
        "AI_PROVIDER_KEY",
        r"\b(?P<secret>(?:hf_[A-Za-z0-9]{24,}|gsk_[A-Za-z0-9]{20,}|xai-[A-Za-z0-9]{20,}|sk-or-v1-[A-Za-z0-9]{20,}|pplx-[A-Za-z0-9]{20,}|vcp_[A-Za-z0-9]{20,}|sbp_[A-Za-z0-9]{20,}))\b",
        confidence=0.99,
        flags=0,
    )
    add(
        "Security",
        "TELEGRAM_TOKEN",
        r"\b(?P<secret>\d{8,10}:[A-Za-z0-9_-]{35})\b",
        confidence=0.985,
        flags=0,
    )
    add(
        "Security",
        "JWT_TOKEN",
        r"\b(?P<secret>eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})\b",
        confidence=0.99,
        flags=0,
    )
    add(
        "Security",
        "PEM_KEY",
        r"(?P<secret>-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----)",
        confidence=0.995,
        flags=0,
    )
    add(
        "Security",
        "DB_URI_PASS",
        r"\b(?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|rediss|amqps?|mssql)://[^:\s/]+:(?P<secret>[^\s/]+)@(?=[A-Za-z0-9.\[\]-]+(?::\d+)?(?:/|\?|\s|$))",
        confidence=0.99,
    )
    add(
        "Security",
        "BEARER_TOKEN",
        r"\bBearer\s+(?P<secret>[A-Za-z0-9._~+/=-]{16,})",
        confidence=0.985,
    )
    add(
        "Security",
        "ENV_SECRET",
        r"(?<![A-Za-z0-9_])(?:export\s+)?[A-Z][A-Z0-9_]{0,40}(?:API_?KEY|ACCESS_?KEY|SECRET_?KEY|SECRET|TOKEN|PASSWORD|PASSWD|PWD|PRIVATE_?KEY|CLIENT_?SECRET|AUTH_?KEY|SIGNING_?KEY|WEBHOOK_?URL|DATABASE_?URL|DSN)\s*=\s*['\"]?(?P<secret>[^\s'\"#]{8,})['\"]?",
        confidence=0.97,
        flags=0,
        validator=_validate_env_secret,
    )
    add(
        "Security",
        "CREDENTIAL",
        r"\b(?:password|passcode|api[_\s-]?key|bearer\s+token|access\s+token|secret|private\s+key|token)\s*[:=]\s*['\"]?(?P<secret>\S{6,})['\"]?",
        confidence=0.98,
        validator=_validate_labeled_credential,
    )

    # =========================================================================
    # 2. IDENTITY — Australian TFN (Mod-11), Medicare (Mod-10), Gov IDs
    # =========================================================================
    add(
        "Identity",
        "AU_TFN",
        r"\b(?:tax\s+file\s+number|tfn)\s*[:#-]?\s*(?P<secret>\d{3}[ -]?\d{3}[ -]?\d{2,3})\b",
        confidence=0.98,
        validator=_validate_tfn_labeled,
    )
    add(
        "Identity",
        "AU_TFN",
        r"(?<!\d)(?P<secret>\d{3}[ -]\d{3}[ -]\d{3})(?!\d)",
        confidence=0.93,
        validator=_validate_tfn_standalone,
    )
    add(
        "Identity",
        "AU_MEDICARE",
        r"\bmedicare(?:\s+(?:number|no\.?|card|id))?\s*[:#-]?\s*(?P<secret>[2-6]\d{3}[ -]?\d{5}[ -]?\d(?:[ -/]?\d)?)\b",
        confidence=0.98,
        validator=_validate_medicare_labeled,
    )
    add(
        "Identity",
        "AU_MEDICARE",
        r"(?<!\d)(?P<secret>[2-6]\d{3}[ -]\d{5}[ -]\d(?:[ -/]\d)?)(?!\d)",
        confidence=0.95,
        validator=_validate_medicare_standalone,
    )
    add(
        "Identity",
        "ID_DOC",
        r"\b(?:passport|driver(?:'s)?\s+licen[cs]e|licen[cs]e)\s*(?:number|no\.?|id)?\s*[:#-]\s*(?P<secret>(?=[A-Z0-9-]*\d)[A-Z0-9-]{5,14})\b",
        confidence=0.95,
    )
    add(
        "Identity",
        "ID_DOC",
        r"\b(?P<secret>(?:passport(?!\s*(?:number|no\.?|id)?\s*[:#-]\s*(?=[A-Z0-9-]*\d))|driver(?:'s)?\s+licen[cs]e(?!\s*(?:number|no\.?|id)?\s*[:#-]\s*(?=[A-Z0-9-]*\d))|visa\s+grant\s+notice))\b",
        confidence=0.90,
        weak_context=True,
    )

    # =========================================================================
    # 3. FINANCIAL — Luhn Credit Cards, AU BSB/Bank Accounts, Salary, Amounts
    # =========================================================================
    add(
        "Financial",
        "CREDIT_CARD",
        r"(?<!\d)(?P<secret>(?:\d{4}[ -]?){3}\d{1,4}|\d{4}[ -]?\d{6}[ -]?\d{5})(?!\d)",
        confidence=0.98,
        validator=_validate_credit_card,
    )
    add(
        "Financial",
        "AU_BSB",
        r"\bbsb\s*[:#-]?\s*(?P<secret>\d{3}[ -]?\d{3})\b",
        confidence=0.96,
    )
    add(
        "Financial",
        "BANK_ACCOUNT",
        r"\b(?:bank\s+account(?:\s+(?:number|no\.?|#))?|account\s+(?:number|no\.?)|iban)\s*[:#-]?\s*(?P<secret>(?=[A-Z0-9 -]*\d)[A-Z0-9][A-Z0-9 -]{5,23})\b",
        confidence=0.95,
    )
    add(
        "Financial",
        "SALARY",
        r"\b(?:salary|annual\s+salary|base\s+pay)\s*[:#-]?\s*(?P<secret>\$?\d[\d,]*(?:\.\d{2})?)\b",
        confidence=0.92,
    )
    add(
        "Financial",
        "AMOUNT",
        r"(?P<secret>\$\s*\d{1,3}(?:,\d{3})*(?:\.\d{2})?)\b",
        confidence=0.90,
    )
    add(
        "Financial",
        "TXN_REF",
        r"\b(?:transaction(?:\s+id)?|invoice(?:\s+id)?|payment\s+ref(?:erence)?)\s*[:#-]?\s*(?P<secret>[A-Z0-9-]{4,})\b",
        confidence=0.91,
    )

    # =========================================================================
    # 4. PII — Email, AU Phone (spaced/dashed/+61), Names, DOB
    # =========================================================================
    add(
        "PII",
        "EMAIL",
        r"\b(?P<secret>[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,10})\b",
        confidence=0.98,
    )
    add(
        "PII",
        "AU_PHONE",
        r"(?<!\d)(?P<secret>(?:\+61[\s-]?(?:\(0\)[\s-]?)?|0)(?:4\d{2}[\s-]?\d{3}[\s-]?\d{3}|[2378][\s-]?\d{4}[\s-]?\d{4}))(?!\d)",
        confidence=0.95,
    )
    add(
        "PII",
        "PERSON_NAME",
        r"\b(?:[Ff]ull\s+[Nn]ame|[Nn]ame|FULL\s+NAME|NAME)\s*[:#-]\s*(?P<secret>[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\b",
        confidence=0.90,
        flags=0,
    )
    add(
        "PII",
        "DOB",
        r"\b(?:dob|date\s+of\s+birth)\s*[:#-]?\s*(?P<secret>\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b",
        confidence=0.94,
    )

    # =========================================================================
    # 5. LOCATION / EDUCATION / NUMERIC
    # =========================================================================
    add(
        "Location",
        "ADDRESS",
        r"\b(?P<secret>\d{1,5}\s+[A-Za-z0-9.\- ]+\s(?:street|st|road|rd|avenue|ave|drive|dr|lane|ln|court|ct|parade|pde|terrace|tce))\b",
        confidence=0.90,
    )
    add(
        "Location",
        "POSTCODE",
        r"\bpostcode\s*[:#-]?\s*(?P<secret>\d{4})\b",
        confidence=0.92,
    )
    add(
        "Education",
        "STUDENT_ID",
        r"\b(?:student\s*(?:id|number)|uow\s*(?:id|number))(?:\s*[:#-]\s*|\s+is\s+|\s+)(?P<secret>\d{7,8})\b",
        confidence=0.97,
    )
    add(
        "Education",
        "EDU_RECORD",
        r"\b(?P<secret>(?:grade|grades|exam\s+content|exam\s+paper|transcript|course\s+result)[\w\s:#-]*)",
        confidence=0.83,
        weak_context=True,
    )
    add(
        "Numeric",
        "PERCENT",
        r"\b(?P<secret>\d+(?:\.\d+)?\s*%)",
        confidence=0.88,
    )
    add(
        "Numeric",
        "RATIO",
        r"\b(?P<secret>\d+(?:\.\d+)?\s*[:/]\s*\d+(?:\.\d+)?)\b",
        confidence=0.84,
    )

    return rules


def load_custom_rules(path: str | Path | None) -> list[RuleSpec]:
    """Load user-defined custom regex rules from a JSON file."""
    if path is None:
        return []
    p = Path(path)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []

    rules: list[RuleSpec] = []
    for item in data.get("custom_patterns", []):
        regex = item.get("regex")
        if not regex:
            continue
        try:
            compiled = re.compile(regex, re.IGNORECASE)
        except re.error:
            continue
        secret_group = "secret" if "secret" in compiled.groupindex else None
        rules.append(
            RuleSpec(
                name=str(item.get("rule_name", "CUSTOM")),
                category=str(item.get("category", "Custom")),
                pattern=compiled,
                confidence=float(item.get("confidence", 0.96)),
                secret_group=secret_group,
            )
        )
    return rules
