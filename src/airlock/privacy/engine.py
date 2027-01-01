"""Core PrivacyEngine: multi-span deterministic + optional GLiNER2 NLP + temporal hold."""

from __future__ import annotations

import re
import threading
import time
from typing import Any

from airlock.ocr.span_mapper import (
    normalize_ocr_text,
    release_line_candidates,
    resolve_span_boxes,
)
from airlock.privacy.content_shield import OptionalToxicityDetector
from airlock.privacy.custom_policy import CustomPolicyStore
from airlock.privacy.openai_filter import (
    OptionalOpenAIPrivacyFilter,
    is_onnx_privacy_filter_installed,
    resolve_local_openai_filter_snapshot,
)
from airlock.privacy.policy import CATEGORY_REGISTRY, build_settings, load_settings
from airlock.privacy.rules import RuleSpec, build_builtin_rules, load_custom_rules
from airlock.privacy.semantic import OptionalGLiNER2Detector, is_gliner2_installed
from airlock.privacy.validators import mask_preview
from airlock.types import DetectionSpan, OCRLine, PrecisionMode, RedactionBox

TEMPORAL_PERSISTENCE_SECONDS = 0.8
SEMANTIC_CACHE_TTL_SECONDS = 30.0

_EXPLANATORY_MARKERS = (
    "as examples",
    "conceptual examples",
    "example of",
    "examples of",
    "examples such as",
    "might mention",
    "may mention",
    "may protect",
    "can discuss",
    "discusses categories",
    "discusses how",
    "explains how",
    "documentation about",
    "category names only",
    "references email",
    "requirement says",
    "rather than actual",
    "training guidance",
    "test methodology",
    "no actual",
    "does not include actual",
    "does not reveal",
    "without including real",
    "synthetic fixtures",
)


_OCR_HOMOGLYPH_TABLE = str.maketrans(
    {
        "\u00d8": "0",  # Ø (Menlo / Fira Code slashed zero misread)
        "\u00f8": "0",  # ø
        "\u0456": "i",  # Cyrillic і
        "\u0406": "I",  # Cyrillic І
        "\u2013": "-",  # en-dash –
        "\u2014": "-",  # em-dash —
        "\u2212": "-",  # minus sign −
    }
)


def fold_ocr_homoglyphs(text: str) -> str:
    """Length-preserving 1:1 ASCII folding for common monospace OCR glyph confusions."""
    return text.translate(_OCR_HOMOGLYPH_TABLE)


_SEMANTIC_PERSON_STOPWORDS = frozenset(
    {
        "i",
        "me",
        "my",
        "mine",
        "we",
        "us",
        "our",
        "you",
        "your",
        "he",
        "him",
        "his",
        "she",
        "her",
        "it",
        "its",
        "they",
        "them",
        "their",
        "user",
        "admin",
        "hr",
        "staff",
        "client",
        "employee",
        "student",
        "contractor",
        "manager",
        "team",
        "customer",
        "person",
        "someone",
        "anyone",
    }
)


def _is_valid_semantic_entity(category: str, ent_text: str) -> bool:
    cleaned = ent_text.strip()
    if len(cleaned) < 2:
        return False
    low = cleaned.lower()
    if category == "PII" and low in _SEMANTIC_PERSON_STOPWORDS:
        return False
    return True


def is_explanatory_text(normalized_text: str) -> bool:
    return any(marker in normalized_text for marker in _EXPLANATORY_MARKERS)


def _dedupe_overlapping_spans(spans: list[DetectionSpan]) -> list[DetectionSpan]:
    """Keep highest-priority/confidence non-redundant spans while preserving distinct items on a line."""
    if len(spans) <= 1:
        return spans

    ordered = sorted(
        spans,
        key=lambda s: (
            -CATEGORY_REGISTRY.get(s.category, {}).get("redaction_priority", 50),
            -s.confidence,
            -(s.end - s.start),
            s.start,
        ),
    )
    kept: list[DetectionSpan] = []
    for cand in ordered:
        duplicate = False
        for prev in kept:
            overlap = min(cand.end, prev.end) - max(cand.start, prev.start)
            min_len = max(min(cand.end - cand.start, prev.end - prev.start), 1)
            if overlap / min_len >= 0.6:
                duplicate = True
                break
        if not duplicate:
            kept.append(cand)

    return sorted(kept, key=lambda s: s.start)


class PrivacyEngine:
    """Span-level privacy scanner combining deterministic rules, validators, and optional GLiNER2."""

    def __init__(
        self,
        settings: dict[str, Any] | None = None,
        settings_path: str | None = None,
        custom_rules_path: str | None = None,
        custom_policy_path: str | None = None,
        custom_policy: CustomPolicyStore | None = None,
        profile: str = "developer",
        use_semantic_model: bool | None = None,
        semantic_backend: str | None = None,
        use_toxicity_shield: bool | None = None,
        use_deterministic_rules: bool = True,
        semantic_threshold: float | None = None,
        semantic_min_interval_seconds: float = 1.2,
        semantic_block_on_load: bool = False,
        temporal_persistence_seconds: float = TEMPORAL_PERSISTENCE_SECONDS,
    ) -> None:
        if settings is not None:
            self.settings = settings
        elif settings_path is not None:
            self.settings = load_settings(settings_path, profile=profile)
        else:
            self.settings = build_settings(profile=profile)

        self.custom_rules_path = custom_rules_path
        self.use_deterministic_rules = use_deterministic_rules
        self.semantic_threshold = semantic_threshold
        self.semantic_min_interval_seconds = max(float(semantic_min_interval_seconds), 0.0)
        self.semantic_block_on_load = bool(semantic_block_on_load)
        self.temporal_persistence_seconds = max(float(temporal_persistence_seconds), 0.0)

        if custom_policy is not None:
            self.custom_policy = custom_policy
        elif custom_policy_path is not None:
            self.custom_policy = CustomPolicyStore(path=custom_policy_path)
        elif settings_path is not None:
            from pathlib import Path

            self.custom_policy = CustomPolicyStore(path=Path(settings_path).parent / "custom_policy.json")
        else:
            self.custom_policy = CustomPolicyStore(path=None)

        nlp_enabled = (
            bool(use_semantic_model)
            if use_semantic_model is not None
            else bool(self.settings.get("enable_nlp", False))
        )
        backend_choice = semantic_backend or str(self.settings.get("nlp_backend", "auto"))
        self.semantic_detector: Any = self._build_semantic_detector(backend_choice, nlp_enabled)

        tox_enabled = (
            bool(use_toxicity_shield)
            if use_toxicity_shield is not None
            else bool(self.settings.get("enable_toxicity", False))
        )
        tox_thr = float(self.settings.get("toxicity_threshold", 0.72))
        self.toxicity_detector = OptionalToxicityDetector(enabled=tox_enabled, threshold=tox_thr)
        self.toxicity_cache: dict[str, tuple[float, list[DetectionSpan]]] = {}

        self.last_semantic_batch_at = 0.0
        self.semantic_cache: dict[str, tuple[float, list[DetectionSpan]]] = {}
        self._semantic_cache_lock = threading.Lock()
        self.temporal_cache: dict[str, tuple[float, RedactionBox]] = {}

        self.rules: list[RuleSpec] = []
        self.custom_rules: list[RuleSpec] = []
        self.reload_rules()

    @property
    def enabled_categories(self) -> dict[str, bool]:
        return {
            cat: bool(cfg.get("enabled", False))
            for cat, cfg in self.settings.get("categories", {}).items()
        }

    @property
    def value_only_redaction(self) -> bool:
        return bool(self.settings.get("value_only_redaction", True))

    @property
    def strict_checksums(self) -> bool:
        return bool(self.settings.get("strict_checksums", True))

    @property
    def precision_mode(self) -> PrecisionMode:
        raw = self.settings.get("precision_mode", PrecisionMode.SPAN.value)
        try:
            return PrecisionMode(raw)
        except ValueError:
            return PrecisionMode.SPAN

    def set_category_enabled(self, category: str, enabled: bool) -> None:
        if category in self.settings.get("categories", {}):
            self.settings["categories"][category]["enabled"] = bool(enabled)
            with self._semantic_cache_lock:
                self.semantic_cache.clear()
            self.reload_rules()

    def set_profile(self, profile: str) -> None:
        current_nlp = self.semantic_detector.enabled
        current_backend = self.settings.get("nlp_backend", "auto")
        current_tox = self.toxicity_detector.enabled
        current_precision = self.settings.get("precision_mode", PrecisionMode.SPAN.value)
        current_style = self.settings.get("redaction_style", "frosted")
        self.settings = build_settings(profile=profile)
        self.settings["enable_nlp"] = current_nlp
        self.settings["nlp_backend"] = current_backend
        if profile == "content_guard":
            self.set_toxicity_enabled(True)
        else:
            self.settings["enable_toxicity"] = current_tox
        self.settings["precision_mode"] = current_precision
        self.settings["redaction_style"] = current_style
        with self._semantic_cache_lock:
            self.semantic_cache.clear()
            self.toxicity_cache.clear()
        self.reload_rules()

    def set_precision_mode(self, mode: PrecisionMode) -> None:
        self.settings["precision_mode"] = mode.value

    @staticmethod
    def _build_semantic_detector(backend: str, enabled: bool) -> Any:
        choice = (backend or "auto").strip().lower()
        if choice == "openai_onnx":
            return OptionalOpenAIPrivacyFilter(enabled=enabled)
        if choice == "gliner2":
            return OptionalGLiNER2Detector(enabled=enabled)
        # "auto": prefer lightweight ONNX openai/privacy-filter (50M active MoE, ~36ms, 0 FP)
        if is_onnx_privacy_filter_installed() and (
            resolve_local_openai_filter_snapshot() is not None or not is_gliner2_installed()
        ):
            return OptionalOpenAIPrivacyFilter(enabled=enabled)
        if is_gliner2_installed():
            return OptionalGLiNER2Detector(enabled=enabled)
        return OptionalOpenAIPrivacyFilter(enabled=enabled)

    def set_nlp_backend(self, backend: str) -> None:
        enabled = bool(self.semantic_detector.enabled)
        cb = getattr(self.semantic_detector, "on_ready", None)
        self.settings["nlp_backend"] = backend
        self.semantic_detector = self._build_semantic_detector(backend, enabled)
        self.semantic_detector.on_ready = cb
        with self._semantic_cache_lock:
            self.semantic_cache.clear()
        if enabled:
            self.semantic_detector.preload_async()

    def set_nlp_enabled(self, enabled: bool) -> None:
        self.settings["enable_nlp"] = bool(enabled)
        self.semantic_detector.enabled = bool(enabled)
        with self._semantic_cache_lock:
            self.semantic_cache.clear()
        if enabled:
            self.semantic_detector.preload_async()

    def set_toxicity_enabled(self, enabled: bool, threshold: float | None = None) -> None:
        self.settings["enable_toxicity"] = bool(enabled)
        self.toxicity_detector.enabled = bool(enabled)
        if threshold is not None:
            self.settings["toxicity_threshold"] = float(threshold)
            self.toxicity_detector.threshold = float(threshold)
        if enabled and "ContentSafety" in self.settings.get("categories", {}):
            self.settings["categories"]["ContentSafety"]["enabled"] = True
        with self._semantic_cache_lock:
            self.toxicity_cache.clear()
        if enabled:
            self.toxicity_detector.preload_async()

    def clear_semantic_cache(self) -> None:
        with self._semantic_cache_lock:
            self.semantic_cache.clear()
            self.toxicity_cache.clear()

    def reload_rules(self) -> None:
        self.rules = build_builtin_rules(self.enabled_categories)
        self.custom_rules = load_custom_rules(self.custom_rules_path)

    def clear_temporal_cache(self) -> None:
        self.temporal_cache.clear()

    def detect_spans_in_text(self, text: str) -> list[DetectionSpan]:
        """Run all active deterministic rules on one text line and return deduplicated spans."""
        if not self.use_deterministic_rules or not text or not text.strip():
            return []

        scan_text = fold_ocr_homoglyphs(text)
        norm = normalize_ocr_text(scan_text)
        explanatory = is_explanatory_text(norm)
        strict = self.strict_checksums
        enabled_cats = self.enabled_categories
        spans: list[DetectionSpan] = []

        # 0. User custom blocklist & custom regexes (always active, respects allowlist)
        spans.extend(self.custom_policy.match_line(text))

        all_rules = self.custom_rules + self.rules
        for rule in all_rules:
            cat = rule.category if rule.category in CATEGORY_REGISTRY else "Custom"
            if not enabled_cats.get(cat, False):
                continue
            if rule.weak_context and explanatory:
                continue

            for match in rule.pattern.finditer(scan_text):
                use_group = (
                    rule.secret_group is not None
                    and rule.secret_group in match.re.groupindex
                    and match.group(rule.secret_group) is not None
                )
                secret_str = match.group(rule.secret_group) if use_group else match.group(0)
                if rule.validator is not None:
                    if not rule.validator(secret_str, match, scan_text, strict):
                        continue

                if use_group and self.value_only_redaction:
                    span_start, span_end = match.span(rule.secret_group)
                    is_val_only = (span_start, span_end) != match.span(0)
                else:
                    span_start, span_end = match.span(0)
                    is_val_only = False

                matched_slice = text[span_start:span_end]
                if self.custom_policy.is_allowed(matched_slice, text):
                    continue

                spans.append(
                    DetectionSpan(
                        start=span_start,
                        end=span_end,
                        category=cat,
                        rule_name=rule.name,
                        source="deterministic",
                        confidence=rule.confidence,
                        matched_text=matched_slice,
                        is_value_only=is_val_only,
                    )
                )

        # Fallback student ID check when OCR splits wording slightly
        if enabled_cats.get("Education", False) and not explanatory:
            if any(m in norm for m in ("student id", "student number")):
                for match in re.finditer(r"\b\d{7,8}\b", scan_text):
                    matched_slice = text[match.start() : match.end()]
                    if self.custom_policy.is_allowed(matched_slice, text):
                        continue
                    spans.append(
                        DetectionSpan(
                            start=match.start(),
                            end=match.end(),
                            category="Education",
                            rule_name="STUDENT_ID",
                            source="deterministic",
                            confidence=0.96,
                            matched_text=matched_slice,
                            is_value_only=True,
                        )
                    )

        return _dedupe_overlapping_spans(spans)

    def _semantic_threshold_for(self, category: str) -> float:
        if self.semantic_threshold is not None:
            return float(self.semantic_threshold)
        return float(self.settings["categories"].get(category, {}).get("confidence_threshold", 0.75))

    def _entities_to_spans(self, text: str, entities: list[dict[str, Any]]) -> list[DetectionSpan]:
        line_spans: list[DetectionSpan] = []
        for ent in entities:
            cat = ent["category"]
            score = float(ent["score"])
            if score < self._semantic_threshold_for(cat):
                continue
            s = ent.get("start")
            e = ent.get("end")
            ent_text = str(ent.get("text", ""))
            if s is None or e is None:
                pos = text.find(ent_text) if ent_text else -1
                if pos >= 0:
                    s, e = pos, pos + len(ent_text)
                else:
                    s, e = 0, len(text)
            matched_slice = text[int(s) : int(e)]
            if not _is_valid_semantic_entity(cat, matched_slice or ent_text):
                continue
            if self.custom_policy.is_allowed(matched_slice, text):
                continue
            line_spans.append(
                DetectionSpan(
                    start=int(s),
                    end=int(e),
                    category=cat,
                    rule_name=str(ent.get("badge") or f"NLP:{cat.upper()}"),
                    source="semantic_model",
                    confidence=score,
                    matched_text=matched_slice,
                    is_value_only=True,
                )
            )
        return _dedupe_overlapping_spans(line_spans)

    def _lookup_semantic_cache(
        self, lines: list[OCRLine], candidate_indices: list[int], now: float
    ) -> tuple[dict[int, list[DetectionSpan]], list[int]]:
        results: dict[int, list[DetectionSpan]] = {}
        uncached_idx: list[int] = []
        with self._semantic_cache_lock:
            for idx in candidate_indices:
                norm = lines[idx].normalized_text
                cached = self.semantic_cache.get(norm)
                if cached is not None and cached[0] >= now:
                    results[idx] = cached[1]
                else:
                    self.semantic_cache.pop(norm, None)
                    uncached_idx.append(idx)
        return results, uncached_idx

    def analyze_semantic_candidates(
        self,
        candidates: list[tuple[str, str]],
        now: float | None = None,
        block_on_load: bool = True,
    ) -> int:
        """Run GLiNER2 on (normalized_text, raw_text) pairs in a background worker & populate cache.

        Returns the number of newly discovered semantic spans (0 if nothing new or model not ready).
        """
        if not self.semantic_detector.enabled or not candidates:
            return 0
        ts = time.time() if now is None else now

        # Deduplicate and skip entries already fresh in cache
        pending_norms: list[str] = []
        pending_texts: list[str] = []
        seen: set[str] = set()
        with self._semantic_cache_lock:
            for norm, raw in candidates:
                if not norm or norm in seen or is_explanatory_text(norm):
                    continue
                seen.add(norm)
                cached = self.semantic_cache.get(norm)
                if cached is not None and cached[0] >= ts:
                    continue
                pending_norms.append(norm)
                pending_texts.append(raw)

        if not pending_texts:
            return 0

        raw_preds = self.semantic_detector.predict(
            pending_texts,
            self.enabled_categories,
            threshold=self.semantic_threshold if self.semantic_threshold is not None else 0.5,
            block_on_load=block_on_load,
        )
        if raw_preds is None:
            # Model still loading or failed — DO NOT poison cache with empty lists!
            return 0

        new_span_count = 0
        done_ts = time.time()
        with self._semantic_cache_lock:
            for norm, text, entities in zip(pending_norms, pending_texts, raw_preds):
                deduped = self._entities_to_spans(text, entities)
                self.semantic_cache[norm] = (done_ts + SEMANTIC_CACHE_TTL_SECONDS, deduped)
                new_span_count += len(deduped)
        self.last_semantic_batch_at = done_ts
        return new_span_count

    def _run_semantic_spans(
        self, lines: list[OCRLine], candidate_indices: list[int], now: float
    ) -> dict[int, list[DetectionSpan]]:
        if not self.semantic_detector.enabled or not candidate_indices:
            return {}

        results, uncached_idx = self._lookup_semantic_cache(lines, candidate_indices, now)
        if not uncached_idx:
            return results

        if (
            self.semantic_min_interval_seconds > 0
            and now - self.last_semantic_batch_at < self.semantic_min_interval_seconds
        ):
            return results

        uncached_texts = [lines[idx].text for idx in uncached_idx]
        raw_preds = self.semantic_detector.predict(
            uncached_texts,
            self.enabled_categories,
            threshold=self.semantic_threshold if self.semantic_threshold is not None else 0.5,
            block_on_load=self.semantic_block_on_load,
        )
        if raw_preds is None:
            # Model is warming up asynchronously — do NOT cache empty results for 30s!
            return results

        self.last_semantic_batch_at = now
        with self._semantic_cache_lock:
            for idx, text, entities in zip(uncached_idx, uncached_texts, raw_preds):
                deduped = self._entities_to_spans(text, entities)
                self.semantic_cache[lines[idx].normalized_text] = (
                    now + SEMANTIC_CACHE_TTL_SECONDS,
                    deduped,
                )
                results[idx] = deduped

        return results

    def scan_lines(
        self,
        lines: list[OCRLine],
        region_width: float,
        region_height: float,
        now: float | None = None,
        pad_x: float = 3.0,
        pad_y: float = 2.0,
        use_temporal: bool = True,
        allow_semantic_inference: bool = True,
    ) -> tuple[list[RedactionBox], dict[str, Any]]:
        """Scan OCRLines into concrete RedactionBoxes (span-level or line-level) and release ObjC refs."""
        ts = time.time() if now is None else now
        boxes: list[RedactionBox] = []
        active_keys: set[str] = set()
        semantic_candidates: list[int] = []
        uncached_semantic_lines: list[tuple[str, str]] = []
        line_spans_map: dict[int, list[DetectionSpan]] = {}

        try:
            for idx, line in enumerate(lines):
                det_spans = self.detect_spans_in_text(line.text)
                if det_spans:
                    line_spans_map[idx] = det_spans
                elif (
                    self.semantic_detector.enabled
                    and len(line.normalized_text) >= 6
                    and not re.fullmatch(r"[\d\W]+", line.normalized_text)
                    and not is_explanatory_text(line.normalized_text)
                ):
                    semantic_candidates.append(idx)

            if allow_semantic_inference:
                sem_map = self._run_semantic_spans(lines, semantic_candidates, ts)
            else:
                # Non-blocking fast path: apply cached GLiNER2 spans immediately and return
                # uncached candidate lines so the dedicated NLP worker thread processes them.
                sem_map, uncached_idx = self._lookup_semantic_cache(lines, semantic_candidates, ts)
                uncached_semantic_lines = [
                    (lines[i].normalized_text, lines[i].text) for i in uncached_idx
                ]
            for idx, spans in sem_map.items():
                if spans:
                    line_spans_map[idx] = spans

            # Fast (~6 ms) local ONNX cyberbullying / toxic speech shield
            if self.toxicity_detector.enabled:
                tox_indices = [
                    idx
                    for idx, ln in enumerate(lines)
                    if idx not in line_spans_map
                    and len(ln.text.strip()) >= 4
                    and not self.custom_policy.is_allowed(ln.text, ln.text)
                ]
                if tox_indices:
                    uncached_tox_idx: list[int] = []
                    uncached_tox_texts: list[str] = []
                    with self._semantic_cache_lock:
                        for idx in tox_indices:
                            cached = self.toxicity_cache.get(lines[idx].normalized_text)
                            if cached is not None and cached[0] >= ts:
                                if cached[1]:
                                    line_spans_map[idx] = cached[1]
                            else:
                                uncached_tox_idx.append(idx)
                                uncached_tox_texts.append(lines[idx].text)
                    if uncached_tox_texts:
                        tox_preds = self.toxicity_detector.score_lines(
                            uncached_tox_texts,
                            block_on_load=allow_semantic_inference and self.semantic_block_on_load,
                        )
                        model_ready = self.toxicity_detector.session is not None or not self.toxicity_detector.installed
                        for idx, hit in zip(uncached_tox_idx, tox_preds):
                            spans_found: list[DetectionSpan] = []
                            if hit is not None:
                                raw_t = lines[idx].text
                                spans_found = [
                                    DetectionSpan(
                                        start=0,
                                        end=len(raw_t),
                                        category="ContentSafety",
                                        rule_name=str(hit["badge"]),
                                        source="toxicity_model",
                                        confidence=float(hit["score"]),
                                        matched_text=raw_t,
                                        is_value_only=False,
                                    )
                                ]
                                line_spans_map[idx] = spans_found
                            if model_ready or hit is not None:
                                with self._semantic_cache_lock:
                                    self.toxicity_cache[lines[idx].normalized_text] = (
                                        ts + SEMANTIC_CACHE_TTL_SECONDS,
                                        spans_found,
                                    )

            span_mode = self.precision_mode == PrecisionMode.SPAN
            regex_count = 0
            nlp_count = 0

            for idx, spans in line_spans_map.items():
                line = lines[idx]
                for span_idx, span in enumerate(spans):
                    if span.source == "deterministic":
                        regex_count += 1
                    else:
                        nlp_count += 1

                    if span_mode:
                        rects, is_span = resolve_span_boxes(
                            line,
                            span.start,
                            span.end,
                            region_width=region_width,
                            region_height=region_height,
                            pad_x=pad_x,
                            pad_y=pad_y,
                        )
                    else:
                        rects = [line.box.expanded(pad_x, pad_y).clamped(region_width, region_height)]
                        is_span = False

                    for r_idx, rect in enumerate(rects):
                        ck = f"{line.cache_key}:{span.rule_name}:{span_idx}:{r_idx}"
                        active_keys.add(ck)
                        rb = RedactionBox(
                            rect=rect,
                            category=span.category,
                            rule_name=span.rule_name,
                            source=span.source,
                            confidence=span.confidence,
                            cache_key=ck,
                            masked_preview=mask_preview(span.matched_text),
                            is_span_level=is_span,
                            is_persisted=False,
                        )
                        boxes.append(rb)
                        if use_temporal and self.temporal_persistence_seconds > 0:
                            self.temporal_cache[ck] = (ts + self.temporal_persistence_seconds, rb)

            persisted_count = 0
            if use_temporal and self.temporal_persistence_seconds > 0:
                expired: list[str] = []
                for ck, (expires_at, cached_box) in self.temporal_cache.items():
                    if expires_at < ts:
                        expired.append(ck)
                        continue
                    if ck in active_keys:
                        continue
                    held = RedactionBox(
                        rect=cached_box.rect,
                        category=cached_box.category,
                        rule_name=cached_box.rule_name,
                        source=f"{cached_box.source}+temporal",
                        confidence=max(cached_box.confidence - 0.08, 0.5),
                        cache_key=cached_box.cache_key,
                        masked_preview=cached_box.masked_preview,
                        is_span_level=cached_box.is_span_level,
                        is_persisted=True,
                    )
                    boxes.append(held)
                    persisted_count += 1
                for ck in expired:
                    self.temporal_cache.pop(ck, None)

            stats = {
                "line_count": len(lines),
                "sensitive_line_count": len(line_spans_map),
                "box_count": len(boxes),
                "regex_span_count": regex_count,
                "nlp_span_count": nlp_count,
                "persisted_count": persisted_count,
                "precision_mode": self.precision_mode.value,
                "nlp_available": self.semantic_detector.model is not None,
                "nlp_status": self.semantic_detector.status,
                "uncached_semantic_lines": uncached_semantic_lines,
            }
            return boxes, stats
        finally:
            release_line_candidates(lines)

    def analyze_text_lines(self, texts: list[str]) -> list[list[DetectionSpan]]:
        """Convenience text-only analyzer for clean-text ablations and fast unit tests."""
        now = time.time()
        out: list[list[DetectionSpan]] = []
        sem_indices: list[int] = []
        fake_lines: list[OCRLine] = []

        from airlock.types import Rect

        for idx, text in enumerate(texts):
            norm = normalize_ocr_text(text)
            fake_lines.append(
                OCRLine(
                    frame_id=0,
                    text=text,
                    normalized_text=norm,
                    box=Rect(0, idx * 20.0, 400.0, 18.0),
                )
            )
            spans = self.detect_spans_in_text(text)
            out.append(spans)
            if (
                not spans
                and self.semantic_detector.enabled
                and len(norm) >= 6
                and not re.fullmatch(r"[\d\W]+", norm)
            ):
                sem_indices.append(idx)

        if sem_indices:
            sem_map = self._run_semantic_spans(fake_lines, sem_indices, now)
            for idx, spans in sem_map.items():
                out[idx] = spans

        return out
