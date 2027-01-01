"""Privacy policy profiles, category registry, and settings persistence."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from airlock.capture.window_tracker import DEFAULT_AUTOTRIGGER_BUNDLES, DEFAULT_SENSITIVE_APPS
from airlock.types import PrecisionMode, RedactionStyle

CATEGORY_REGISTRY: dict[str, dict[str, Any]] = {
    "Security": {
        "label_name": "Security",
        "detection_mode": "deterministic",
        "confidence_threshold": 0.90,
        "redaction_priority": 100,
    },
    "Financial": {
        "label_name": "Financial",
        "detection_mode": "hybrid",
        "confidence_threshold": 0.84,
        "redaction_priority": 95,
    },
    "Identity": {
        "label_name": "Identity",
        "detection_mode": "hybrid",
        "confidence_threshold": 0.78,
        "redaction_priority": 94,
    },
    "PII": {
        "label_name": "PII",
        "detection_mode": "hybrid",
        "confidence_threshold": 0.84,
        "redaction_priority": 92,
    },
    "Education": {
        "label_name": "Education",
        "detection_mode": "hybrid",
        "confidence_threshold": 0.76,
        "redaction_priority": 88,
    },
    "Business": {
        "label_name": "Business",
        "detection_mode": "hybrid",
        "confidence_threshold": 0.76,
        "redaction_priority": 86,
    },
    "Custom": {
        "label_name": "Custom",
        "detection_mode": "deterministic",
        "confidence_threshold": 0.72,
        "redaction_priority": 85,
    },
    "Location": {
        "label_name": "Location",
        "detection_mode": "hybrid",
        "confidence_threshold": 0.74,
        "redaction_priority": 80,
    },
    "Numeric": {
        "label_name": "Numeric",
        "detection_mode": "hybrid",
        "confidence_threshold": 0.70,
        "redaction_priority": 65,
    },
    "ContentSafety": {
        "label_name": "ContentSafety",
        "detection_mode": "hybrid",
        "confidence_threshold": 0.72,
        "redaction_priority": 90,
    },
}

PROFILES: dict[str, dict[str, Any]] = {
    "developer": {
        "display_name": "Developer & AI Agent Shield",
        "categories": {
            "Security": True,
            "Financial": True,
            "Identity": True,
            "PII": True,
            "Location": True,
            "Business": True,
            "Education": False,
            "Numeric": False,
            "Custom": True,
        },
        "value_only_redaction": True,
        "strict_checksums": True,
    },
    "au_personal": {
        "display_name": "Australian Personal & Finance",
        "categories": {
            "Security": True,
            "Financial": True,
            "Identity": True,
            "PII": True,
            "Location": True,
            "Business": False,
            "Education": True,
            "Numeric": False,
            "Custom": True,
        },
        "value_only_redaction": True,
        "strict_checksums": True,
    },
    "general": {
        "display_name": "General Benchmark (v1 Compatible)",
        "categories": {
            "Security": True,
            "Financial": True,
            "Identity": True,
            "PII": True,
            "Location": True,
            "Business": True,
            "Education": True,
            "Numeric": True,
            "Custom": True,
        },
        "value_only_redaction": True,
        "strict_checksums": False,
    },
    "content_guard": {
        "display_name": "Cyberbullying & Content Shield",
        "categories": {
            "Security": False,
            "Financial": False,
            "Identity": False,
            "PII": False,
            "Location": False,
            "Business": False,
            "Education": False,
            "Numeric": False,
            "Custom": True,
            "ContentSafety": True,
        },
        "value_only_redaction": True,
        "strict_checksums": True,
        "enable_toxicity": True,
    },
}


def build_settings(profile: str = "developer") -> dict[str, Any]:
    prof = PROFILES.get(profile, PROFILES["developer"])
    categories = {}
    for cat, meta in CATEGORY_REGISTRY.items():
        cfg = deepcopy(meta)
        cfg["enabled"] = bool(prof["categories"].get(cat, False))
        categories[cat] = cfg

    return {
        "profile": profile if profile in PROFILES else "developer",
        "redaction_style": RedactionStyle.FROSTED.value,
        "precision_mode": PrecisionMode.SPAN.value,
        "value_only_redaction": bool(prof["value_only_redaction"]),
        "strict_checksums": bool(prof["strict_checksums"]),
        "enable_nlp": False,
        "nlp_backend": "auto",  # "auto" (prefers openai/privacy-filter ONNX, falls back to gliner2) | "openai_onnx" | "gliner2"
        "enable_toxicity": bool(prof.get("enable_toxicity", False)),
        "toxicity_threshold": 0.72,
        "motion_shield_enabled": True,
        "hide_notifications": True,
        "sensitive_app_shield_enabled": True,
        "sensitive_app_names": list(DEFAULT_SENSITIVE_APPS),
        "auto_trigger_enabled": True,
        "auto_trigger_bundle_ids": list(DEFAULT_AUTOTRIGGER_BUNDLES),
        "show_badges": True,
        "show_hud": True,
        "ignored_bundle_ids": [],
        "categories": categories,
    }


def load_settings(path: str | Path | None = None, profile: str = "developer") -> dict[str, Any]:
    base = build_settings(profile)
    if path is None:
        return base
    p = Path(path)
    if not p.exists():
        return base
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return base
    if not isinstance(raw, dict):
        return base

    merged = build_settings(raw.get("profile", profile))
    for key in (
        "redaction_style",
        "precision_mode",
        "value_only_redaction",
        "strict_checksums",
        "enable_nlp",
        "nlp_backend",
        "enable_toxicity",
        "toxicity_threshold",
        "motion_shield_enabled",
        "hide_notifications",
        "sensitive_app_shield_enabled",
        "sensitive_app_names",
        "auto_trigger_enabled",
        "auto_trigger_bundle_ids",
        "show_badges",
        "show_hud",
        "ignored_bundle_ids",
    ):
        if key in raw:
            merged[key] = raw[key]

    raw_cats = raw.get("categories", {})
    if isinstance(raw_cats, dict):
        for cat in CATEGORY_REGISTRY:
            val = raw_cats.get(cat)
            if isinstance(val, bool):
                merged["categories"][cat]["enabled"] = val
            elif isinstance(val, dict):
                merged["categories"][cat]["enabled"] = bool(
                    val.get("enabled", merged["categories"][cat]["enabled"])
                )
                if "confidence_threshold" in val:
                    merged["categories"][cat]["confidence_threshold"] = float(
                        val["confidence_threshold"]
                    )
    return merged


def save_settings(settings: dict[str, Any], path: str | Path) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(settings, indent=2, ensure_ascii=False), encoding="utf-8")
