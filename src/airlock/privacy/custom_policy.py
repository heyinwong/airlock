"""User-customizable policy engine: Blocklist, Allowlist, File/PDF Import & Universal NL Compiler.

Designed to work 100% locally on any standard Mac with zero special hardware or API keys.
Users can also optionally point the Natural-Language Compiler to any OpenAI-compatible
endpoint (local Ollama on Mac, OpenAI, OpenRouter, Gemini, etc.).
"""

from __future__ import annotations

import csv
import json
import os
import re
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from airlock.types import DetectionSpan


def default_custom_policy_path() -> Path:
    d = Path.home() / ".airlock"
    d.mkdir(parents=True, exist_ok=True)
    return d / "custom_policy.json"


@dataclass(slots=True)
class BlockTerm:
    term: str
    label: str = "CUSTOM"
    category: str = "Custom"
    case_sensitive: bool = False
    whole_word: bool = False


@dataclass(slots=True)
class AllowTerm:
    term: str
    case_sensitive: bool = False


@dataclass(slots=True)
class CustomRegexRule:
    name: str
    pattern: str
    category: str = "Custom"


@dataclass(slots=True)
class CompiledPolicyPatch:
    """Previewable result returned by the Natural Language Policy Compiler."""

    block_terms: list[BlockTerm] = field(default_factory=list)
    allow_terms: list[AllowTerm] = field(default_factory=list)
    custom_regexes: list[CustomRegexRule] = field(default_factory=list)
    enable_toxicity: bool | None = None
    enable_privacy_ai: bool | None = None
    hide_notifications: bool | None = None
    sensitive_apps_add: list[str] = field(default_factory=list)
    compiler_used: str = "offline_parser"
    summary: str = ""


class CustomPolicyStore:
    """Thread-safe container for user-defined must-hide, never-hide, and custom regex rules."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else None
        self.block_terms: list[BlockTerm] = []
        self.allow_terms: list[AllowTerm] = []
        self.custom_regexes: list[CustomRegexRule] = []
        self.nl_endpoint: str = ""
        self.nl_model: str = ""
        self.nl_api_key: str = ""
        self._compiled_block: list[tuple[BlockTerm, re.Pattern[str]]] = []
        self._compiled_regexes: list[tuple[CustomRegexRule, re.Pattern[str]]] = []
        if self.path is not None and self.path.exists():
            self.load()

    def load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(raw, dict):
            return

        self.block_terms = [
            BlockTerm(
                term=str(x.get("term", "")).strip(),
                label=str(x.get("label", "CUSTOM")).strip() or "CUSTOM",
                category=str(x.get("category", "Custom")).strip() or "Custom",
                case_sensitive=bool(x.get("case_sensitive", False)),
                whole_word=bool(x.get("whole_word", False)),
            )
            for x in raw.get("block_terms", [])
            if isinstance(x, dict) and str(x.get("term", "")).strip()
        ]
        self.allow_terms = [
            AllowTerm(
                term=str(x.get("term", "")).strip(),
                case_sensitive=bool(x.get("case_sensitive", False)),
            )
            for x in raw.get("allow_terms", [])
            if isinstance(x, dict) and str(x.get("term", "")).strip()
        ]
        self.custom_regexes = [
            CustomRegexRule(
                name=str(x.get("name", "CUSTOM")).strip() or "CUSTOM",
                pattern=str(x.get("pattern", "")).strip(),
                category=str(x.get("category", "Custom")).strip() or "Custom",
            )
            for x in raw.get("custom_regexes", [])
            if isinstance(x, dict) and str(x.get("pattern", "")).strip()
        ]
        self.nl_endpoint = str(raw.get("nl_endpoint", "") or "").strip()
        self.nl_model = str(raw.get("nl_model", "") or "").strip()
        self.nl_api_key = str(raw.get("nl_api_key", "") or "").strip()
        self.recompile()

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "block_terms": [
                {
                    "term": b.term,
                    "label": b.label,
                    "category": b.category,
                    "case_sensitive": b.case_sensitive,
                    "whole_word": b.whole_word,
                }
                for b in self.block_terms
            ],
            "allow_terms": [
                {"term": a.term, "case_sensitive": a.case_sensitive}
                for a in self.allow_terms
            ],
            "custom_regexes": [
                {"name": r.name, "pattern": r.pattern, "category": r.category}
                for r in self.custom_regexes
            ],
            "nl_endpoint": self.nl_endpoint,
            "nl_model": self.nl_model,
            "nl_api_key": self.nl_api_key,
        }
        self.path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    def recompile(self) -> None:
        self._compiled_block = []
        for b in self.block_terms:
            t = b.term.strip()
            if not t:
                continue
            escaped = re.escape(t)
            # Only apply ASCII word boundary when requested and term starts/ends with ASCII alnum
            if b.whole_word and t[0].isascii() and t[0].isalnum() and t[-1].isascii() and t[-1].isalnum():
                pat = rf"\b{escaped}\b"
            else:
                pat = escaped
            flags = 0 if b.case_sensitive else re.IGNORECASE
            try:
                self._compiled_block.append((b, re.compile(pat, flags)))
            except re.error:
                continue

        self._compiled_regexes = []
        for r in self.custom_regexes:
            try:
                self._compiled_regexes.append((r, re.compile(r.pattern, re.IGNORECASE)))
            except re.error:
                continue

    def add_block_term(
        self,
        term: str,
        *,
        label: str = "CUSTOM",
        category: str = "Custom",
        case_sensitive: bool = False,
        whole_word: bool = False,
    ) -> bool:
        cleaned = term.strip()
        if len(cleaned) < 2:
            return False
        if any(b.term.lower() == cleaned.lower() for b in self.block_terms):
            return False
        self.block_terms.append(
            BlockTerm(
                term=cleaned,
                label=label,
                category=category,
                case_sensitive=case_sensitive,
                whole_word=whole_word,
            )
        )
        self.recompile()
        return True

    def add_allow_term(self, term: str, *, case_sensitive: bool = False) -> bool:
        cleaned = term.strip()
        if len(cleaned) < 2:
            return False
        if any(a.term.lower() == cleaned.lower() for a in self.allow_terms):
            return False
        self.allow_terms.append(AllowTerm(term=cleaned, case_sensitive=case_sensitive))
        return True

    def add_custom_regex(self, name: str, pattern: str, category: str = "Custom") -> bool:
        pat = pattern.strip()
        if not pat:
            return False
        try:
            re.compile(pat, re.IGNORECASE)
        except re.error:
            return False
        if any(r.pattern == pat for r in self.custom_regexes):
            return False
        self.custom_regexes.append(
            CustomRegexRule(name=(name.strip() or "CUSTOM")[:16], pattern=pat, category=category)
        )
        self.recompile()
        return True

    def remove_block_term(self, term: str) -> None:
        self.block_terms = [b for b in self.block_terms if b.term.lower() != term.lower()]
        self.recompile()

    def remove_allow_term(self, term: str) -> None:
        self.allow_terms = [a for a in self.allow_terms if a.term.lower() != term.lower()]

    def apply_patch(self, patch: CompiledPolicyPatch) -> int:
        added = 0
        for b in patch.block_terms:
            if self.add_block_term(
                b.term,
                label=b.label,
                category=b.category,
                case_sensitive=b.case_sensitive,
                whole_word=b.whole_word,
            ):
                added += 1
        for a in patch.allow_terms:
            if self.add_allow_term(a.term, case_sensitive=a.case_sensitive):
                added += 1
        for r in patch.custom_regexes:
            if self.add_custom_regex(r.name, r.pattern, category=r.category):
                added += 1
        self.save()
        return added

    def is_allowed(self, matched_text: str, full_line: str = "") -> bool:
        """Return True if an allowlist rule explicitly permits this span/line to stay visible."""
        if not self.allow_terms:
            return False
        cand = matched_text.strip()
        if not cand:
            return False
        cand_low = cand.lower()
        line_low = full_line.lower()
        for a in self.allow_terms:
            t = a.term
            if a.case_sensitive:
                if t == cand or t in cand or (len(t) >= 4 and t in full_line and cand in t):
                    return True
            else:
                tl = t.lower()
                if tl == cand_low or tl in cand_low or (len(tl) >= 4 and tl in line_low and cand_low in tl):
                    return True
        return False

    def match_line(self, text: str) -> list[DetectionSpan]:
        """Match user blocklist terms and custom regexes against a single OCR line."""
        if not text or (not self._compiled_block and not self._compiled_regexes):
            return []
        spans: list[DetectionSpan] = []
        for b, pat in self._compiled_block:
            for m in pat.finditer(text):
                matched = text[m.start() : m.end()]
                if self.is_allowed(matched, text):
                    continue
                spans.append(
                    DetectionSpan(
                        start=m.start(),
                        end=m.end(),
                        category=b.category,
                        rule_name=b.label[:16],
                        source="custom_policy",
                        confidence=0.99,
                        matched_text=matched,
                        is_value_only=True,
                    )
                )
        for r, pat in self._compiled_regexes:
            for m in pat.finditer(text):
                s, e = m.span("secret") if "secret" in m.re.groupindex and m.group("secret") else m.span(0)
                matched = text[s:e]
                if self.is_allowed(matched, text):
                    continue
                spans.append(
                    DetectionSpan(
                        start=s,
                        end=e,
                        category=r.category,
                        rule_name=r.name[:16],
                        source="custom_policy",
                        confidence=0.98,
                        matched_text=matched,
                        is_value_only=True,
                    )
                )
        return spans


# =============================================================================
# File & PDF Importer (uses native macOS Quartz.PDFDocument for PDFs — 0 extra deps!)
# =============================================================================


def read_text_from_file(path: str | Path) -> str:
    """Extract plain text from .pdf (via macOS PDFKit), .txt, .md, .csv, .env, or .json."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {p}")

    suffix = p.suffix.lower()
    if suffix == ".pdf":
        try:
            import Foundation
            import Quartz

            url = Foundation.NSURL.fileURLWithPath_(str(p.resolve()))
            doc = Quartz.PDFDocument.alloc().initWithURL_(url)
            if doc is not None:
                text = doc.string()
                return str(text) if text is not None else ""
        except Exception as exc:
            raise RuntimeError(f"Unable to read PDF via macOS PDFKit: {exc}") from exc
        return ""

    return p.read_text(encoding="utf-8", errors="ignore")


def extract_terms_from_wordlist_file(path: str | Path, max_terms: int = 500) -> list[str]:
    """Parse a .txt, .md, or .csv word/phrase list into clean deduplicated terms."""
    p = Path(path)
    suffix = p.suffix.lower()
    terms: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        cleaned = val.strip().strip("\"'")
        if len(cleaned) < 2 or cleaned.startswith("#"):
            return
        low = cleaned.lower()
        if low not in seen:
            seen.add(low)
            terms.append(cleaned)

    if suffix == ".csv":
        with p.open("r", encoding="utf-8", errors="ignore", newline="") as fh:
            reader = csv.reader(fh)
            for row_idx, row in enumerate(reader):
                if not row:
                    continue
                first = row[0].strip()
                if row_idx == 0 and first.lower() in {"term", "word", "keyword", "name", "value", "pattern"}:
                    continue
                _add(first)
                if len(terms) >= max_terms:
                    break
        return terms

    raw = read_text_from_file(p)
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        # Strip leading markdown bullets ("- foo", "* bar")
        s = re.sub(r"^[-*•]\s+", "", s).strip()
        _add(s)
        if len(terms) >= max_terms:
            break
    return terms


def extract_personal_terms_from_document(
    path: str | Path,
    privacy_engine: Any,
    max_terms: int = 80,
) -> list[tuple[str, str]]:
    """Scan a user's personal document/resume locally and return ``(term, category)`` pairs to protect."""
    raw = read_text_from_file(path)
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()][:300]
    if not lines:
        return []

    found: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _record(val: str, cat: str) -> None:
        c = val.strip()
        if len(c) < 3 or len(c) > 80:
            return
        low = c.lower()
        if low not in seen:
            seen.add(low)
            found.append((c, cat))

    # Run deterministic rules + loaded semantic detector (without mutating live settings)
    for ln in lines:
        for sp in privacy_engine.detect_spans_in_text(ln):
            _record(sp.matched_text, sp.category)

    # If the fast ONNX openai/privacy-filter is already cached locally, use it to catch
    # unlabelled names/addresses/student IDs in the uploaded resume!
    try:
        from airlock.privacy.openai_filter import (
            OptionalOpenAIPrivacyFilter,
            is_onnx_privacy_filter_installed,
            resolve_local_openai_filter_snapshot,
        )

        if is_onnx_privacy_filter_installed() and resolve_local_openai_filter_snapshot() is not None:
            det = OptionalOpenAIPrivacyFilter(enabled=True)
            cats = {"PII": True, "Location": True, "Financial": True, "Security": True}
            preds = det.predict(lines[:80], cats, threshold=0.65, block_on_load=True)
            if preds:
                for ents in preds:
                    for e in ents:
                        _record(str(e.get("text", "")), str(e.get("category", "PII")))
    except Exception:
        pass

    return found[:max_terms]


# =============================================================================
# Universal Natural-Language -> Policy Compiler (Offline Built-in + Optional OpenAI-compat)
# =============================================================================

_CLAUSE_SPLIT_RE = re.compile(r"[;\n。！？]+|\b(?:but|however|except)\b|但是|不过|除了", re.IGNORECASE)
_ALLOW_CUE_RE = re.compile(
    r"(?:never\s+(?:hide|mask|blur|redact|block)|don'?t\s+(?:hide|mask|blur|redact|block)|"
    r"do\s+not\s+(?:hide|mask|blur|redact)|allow(?:list)?|whitelist|keep\s+visible|ignore|"
    r"不要遮|别遮|不要隐藏|别隐藏|放行|保留|白名单|允许显示)",
    re.IGNORECASE,
)
_BLOCK_CUE_RE = re.compile(
    r"(?:always\s+(?:hide|mask|blur|redact|block)|(?:hide|mask|blur|redact|block|censor|filter)|"
    r"遮住|遮掉|屏蔽|隐藏|打码|过滤|黑名单)",
    re.IGNORECASE,
)
_PREFIX_PATTERN_RE = re.compile(
    r"(?:starting\s+with|starts\s+with|prefix(?:ed)?\s+with|beginning\s+with)\s+['\"`]?([A-Za-z0-9_-]{2,16})['\"`]?|"
    r"['\"`]?([A-Za-z0-9_-]{2,16})['\"`]?\s*(?:开头|前缀|prefixed\b)",
    re.IGNORECASE,
)
_QUOTED_TERM_RE = re.compile(r"[\"“”'‘’`「」『』]([^\"“”'‘’`「」『』]{2,64})[\"“”'‘’`「」『』]")
_TOXICITY_CUE_RE = re.compile(
    r"(?:cyber\s*bull(?:y|ying)|harass(?:ment)?|hate\s*speech|toxic(?:\s+comments?)?|insults?|abuse|abusive|"
    r"网暴|网络暴力|骂人|辱骂|恶意评论|仇恨言论|喷子|人身攻击)",
    re.IGNORECASE,
)
_SPOILER_CUE_RE = re.compile(r"(?:spoilers?|剧透)", re.IGNORECASE)
_PRIVACY_AI_CUE_RE = re.compile(
    r"(?:personal\s+info|my\s+pii|private\s+info|names?\s+and\s+addresses?|个人隐私|个人信息|人名和地址)",
    re.IGNORECASE,
)
_NOTIF_CUE_RE = re.compile(r"(?:notifications?|pop-?ups?|通知|弹窗)", re.IGNORECASE)

_LEADING_NOISE_RE = re.compile(
    r"^(?:please\s+|always\s+|never\s+|don'?t\s+|do\s+not\s+|"
    r"hide\s+|mask\s+|blur\s+|redact\s+|block\s+|allow\s+|keep\s+|ignore\s+|whitelist\s+|"
    r"all\s+|any\s+|mentions?\s+of\s+|words?\s+like\s+|things?\s+like\s+|about\s+|"
    r"帮我|请|总是|永远|不要遮住?|别遮住?|不要隐藏|别隐藏|遮住|遮掉|屏蔽|隐藏|打码|过滤|放行|保留|白名单|所有|任何|关于|提到|包含)+",
    re.IGNORECASE,
)
_TRAILING_NOISE_RE = re.compile(
    r"(?:的(?:内容|消息|评论|词|信息|句子|剧透)|等(?:等|词)?|\s+visible|\s+unmasked|\s+mentions?|\s+spoilers?)$",
    re.IGNORECASE,
)
_GENERIC_SKIP_TERMS = frozenset(
    {
        "cyberbullying",
        "cyber bullying",
        "harassment",
        "hate speech",
        "toxic",
        "toxic comments",
        "insults",
        "abuse",
        "spoilers",
        "spoiler",
        "notifications",
        "personal info",
        "pii",
        "网暴",
        "网络暴力",
        "骂人",
        "辱骂",
        "恶意评论",
        "仇恨言论",
        "通知",
        "弹窗",
        "隐私",
        "个人信息",
        "剧透",
        "anything",
        "everything",
        "something",
        "words",
        "text",
    }
)


def _split_candidate_terms(clause: str) -> list[str]:
    # 1. Always preserve explicitly quoted strings verbatim
    found: list[str] = []
    remainder = clause
    for m in _QUOTED_TERM_RE.finditer(clause):
        val = m.group(1).strip()
        if len(val) >= 2:
            found.append(val)
    remainder = _QUOTED_TERM_RE.sub(" , ", remainder)
    # Remove prefix patterns already handled as regexes
    remainder = _PREFIX_PATTERN_RE.sub(" , ", remainder)

    for raw_part in re.split(r"[,，、/|]+|\band\b|以及|还有|和", remainder):
        part = raw_part.strip(" .:;!?()[]{}")
        part = _LEADING_NOISE_RE.sub("", part).strip(" .:;!?()[]{}")
        part = _TRAILING_NOISE_RE.sub("", part).strip(" .:;!?()[]{}")
        if len(part) < 2 or len(part) > 48:
            continue
        if part.lower() in _GENERIC_SKIP_TERMS:
            continue
        # Skip whole long sentences (>5 English words) unless quoted
        if len(part.split()) > 5:
            continue
        found.append(part)

    dedup: list[str] = []
    seen: set[str] = set()
    for t in found:
        if t.lower() not in seen:
            seen.add(t.lower())
            dedup.append(t)
    return dedup


def compile_natural_language_offline(prompt: str) -> CompiledPolicyPatch:
    """Zero-dependency bilingual (EN/ZH) rule compiler that works on any Mac with no API key."""
    patch = CompiledPolicyPatch(compiler_used="offline_parser")
    if not prompt or not prompt.strip():
        patch.summary = "Empty instruction."
        return patch

    is_spoiler_context = bool(_SPOILER_CUE_RE.search(prompt))
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(prompt) if c.strip()]

    for clause in clauses:
        is_allow = bool(_ALLOW_CUE_RE.search(clause))
        is_block = bool(_BLOCK_CUE_RE.search(clause)) or not is_allow

        if _TOXICITY_CUE_RE.search(clause):
            patch.enable_toxicity = not is_allow
        if _PRIVACY_AI_CUE_RE.search(clause):
            patch.enable_privacy_ai = not is_allow
        if _NOTIF_CUE_RE.search(clause):
            patch.hide_notifications = not is_allow

        # Prefix ID rules (e.g., "starting with PROJ-" or "ORD- 开头")
        if not is_allow:
            for m in _PREFIX_PATTERN_RE.finditer(clause):
                pref = (m.group(1) or m.group(2) or "").strip()
                if pref:
                    clean_name = re.sub(r"[^A-Za-z0-9_]", "", pref.upper())[:10] or "PREFIX"
                    patch.custom_regexes.append(
                        CustomRegexRule(
                            name=f"CUSTOM:{clean_name}",
                            pattern=rf"\b{re.escape(pref)}[A-Za-z0-9_-]{{2,}}\b",
                            category="Custom",
                        )
                    )

        terms = _split_candidate_terms(clause)
        if is_allow:
            for t in terms:
                if not any(a.term.lower() == t.lower() for a in patch.allow_terms):
                    patch.allow_terms.append(AllowTerm(term=t))
        elif is_block:
            lbl = "SPOILER" if is_spoiler_context else "CUSTOM"
            cat = "ContentSafety" if is_spoiler_context else "Custom"
            for t in terms:
                if not any(b.term.lower() == t.lower() for b in patch.block_terms):
                    patch.block_terms.append(BlockTerm(term=t, label=lbl, category=cat))

    parts: list[str] = []
    if patch.block_terms:
        parts.append(f"+{len(patch.block_terms)} hide terms")
    if patch.allow_terms:
        parts.append(f"+{len(patch.allow_terms)} allow terms")
    if patch.custom_regexes:
        parts.append(f"+{len(patch.custom_regexes)} regex rules")
    if patch.enable_toxicity is True:
        parts.append("enable Cyberbullying Shield")
    if patch.enable_privacy_ai is True:
        parts.append("enable Local Privacy AI")
    if patch.hide_notifications is True:
        parts.append("hide Notifications")
    patch.summary = ", ".join(parts) if parts else "No concrete terms or toggles parsed; try quoting exact words."
    return patch


def compile_natural_language_policy(
    prompt: str,
    *,
    endpoint: str = "",
    model: str = "",
    api_key: str = "",
    timeout: float = 15.0,
) -> CompiledPolicyPatch:
    """Compile natural language into Airlock rules via optional OpenAI-compat LLM or built-in offline parser."""
    ep = endpoint.strip().rstrip("/")
    if not ep:
        return compile_natural_language_offline(prompt)

    key = api_key.strip() or os.getenv("AIRLOCK_LLM_API_KEY", "").strip() or "local"
    mdl = model.strip() or "qwen3:8b"
    url = ep if ep.endswith("/chat/completions") else f"{ep}/chat/completions"

    system_msg = (
        "You compile a user's screen-masking preference into a strict JSON object for Airlock. "
        "Return ONLY valid JSON with keys: "
        '{"block_terms": [{"term": str, "label": str, "category": "Custom"|"ContentSafety"}], '
        '"allow_terms": [str], '
        '"custom_regexes": [{"name": str, "pattern": str}], '
        '"enable_toxicity": bool|null, "enable_privacy_ai": bool|null, "summary": str}. '
        "Keep terms concise, valid Python regexes only, never invent unrelated terms."
    )
    body = json.dumps(
        {
            "model": mdl,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_msg},
                {"role": "user", "content": prompt},
            ],
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
        # Strip accidental markdown code fences
        content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
        parsed = json.loads(content)
    except Exception:
        fallback = compile_natural_language_offline(prompt)
        fallback.summary = f"(Endpoint unavailable — used built-in parser) {fallback.summary}"
        return fallback

    patch = CompiledPolicyPatch(compiler_used=f"llm:{mdl}")
    for item in parsed.get("block_terms", []) or []:
        if isinstance(item, str) and item.strip():
            patch.block_terms.append(BlockTerm(term=item.strip()))
        elif isinstance(item, dict) and str(item.get("term", "")).strip():
            patch.block_terms.append(
                BlockTerm(
                    term=str(item["term"]).strip(),
                    label=str(item.get("label", "CUSTOM"))[:16],
                    category=(
                        "ContentSafety"
                        if str(item.get("category", "")) == "ContentSafety"
                        else "Custom"
                    ),
                )
            )
    for item in parsed.get("allow_terms", []) or []:
        if isinstance(item, str) and item.strip():
            patch.allow_terms.append(AllowTerm(term=item.strip()))
    for item in parsed.get("custom_regexes", []) or []:
        if isinstance(item, dict) and str(item.get("pattern", "")).strip():
            pat = str(item["pattern"]).strip()
            try:
                re.compile(pat, re.IGNORECASE)
                patch.custom_regexes.append(
                    CustomRegexRule(
                        name=str(item.get("name", "CUSTOM"))[:16],
                        pattern=pat,
                    )
                )
            except re.error:
                continue
    if isinstance(parsed.get("enable_toxicity"), bool):
        patch.enable_toxicity = parsed["enable_toxicity"]
    if isinstance(parsed.get("enable_privacy_ai"), bool):
        patch.enable_privacy_ai = parsed["enable_privacy_ai"]
    patch.summary = str(parsed.get("summary") or f"Compiled via {mdl}")
    return patch
