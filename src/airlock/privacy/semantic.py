"""Optional local GLiNER2 NLP contextual detector (lazy-loaded, offline-cache first)."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import threading
from pathlib import Path
from typing import Any, Callable

DEFAULT_GLINER2_MODEL = "fastino/gliner2-base-v1"

# Focused semantic labels covering natural-language entities that deterministic regex
# cannot reliably catch (cutting DeBERTa prompt length by ~2x while reducing FPs).
SEMANTIC_LABELS: dict[str, dict[str, str]] = {
    "person name": {
        "category": "PII",
        "description": "Names of people, employees, clients, or students.",
    },
    "home address": {
        "category": "Location",
        "description": "Residential address, suburb, city, or postcode.",
    },
    "identity document": {
        "category": "Identity",
        "description": "Passport, driver licence, tax file number, or Medicare ID.",
    },
    "student identifier": {
        "category": "Education",
        "description": "Student ID, student number, or academic record.",
    },
    "salary or payment amount": {
        "category": "Financial",
        "description": "Salary, bank account, invoice, budget, or payment.",
    },
    "password or secret": {
        "category": "Security",
        "description": "Password, API key, access token, or secret.",
    },
    "confidential business project": {
        "category": "Business",
        "description": "Confidential business project, roadmap, or revenue forecast.",
    },
}


def is_gliner2_installed() -> bool:
    """Return True when both gliner2 and torch are importable in the active runtime."""
    try:
        return (
            importlib.util.find_spec("gliner2") is not None
            and importlib.util.find_spec("torch") is not None
        )
    except Exception:
        return False


def resolve_local_hf_snapshot(model_name: str = DEFAULT_GLINER2_MODEL) -> str | None:
    """Locate an already-cached local HuggingFace snapshot so Airlock stays 100% offline."""
    override = os.getenv("AIRLOCK_GLINER_MODEL_PATH")
    if override and Path(override).is_dir():
        return override

    hub_dir = Path(
        os.getenv("HF_HUB_CACHE")
        or os.getenv("HUGGINGFACE_HUB_CACHE")
        or (Path.home() / ".cache" / "huggingface" / "hub")
    )
    repo_dir = hub_dir / f"models--{model_name.replace('/', '--')}"
    snapshots_dir = repo_dir / "snapshots"
    if not snapshots_dir.is_dir():
        return None

    ref_main = repo_dir / "refs" / "main"
    if ref_main.is_file():
        rev = ref_main.read_text(encoding="utf-8").strip()
        candidate = snapshots_dir / rev
        if candidate.is_dir():
            return str(candidate)

    for child in sorted(snapshots_dir.iterdir(), reverse=True):
        if child.is_dir():
            return str(child)
    return None


class OptionalGLiNER2Detector:
    """Span-aware local GLiNER2 wrapper that loads offline-first and degrades gracefully."""

    backend_name = "GLiNER2"

    def __init__(
        self,
        model_name: str = DEFAULT_GLINER2_MODEL,
        enabled: bool = False,
        quiet_load: bool = True,
        on_ready: Callable[[], None] | None = None,
    ) -> None:
        self.model_name = model_name
        self.enabled = enabled and os.getenv("AIRLOCK_DISABLE_GLINER", "0") != "1"
        self.quiet_load = quiet_load and os.getenv("AIRLOCK_VERBOSE_GLINER", "0") != "1"
        self.on_ready = on_ready
        self.model: Any = None
        self.model_error: str | None = None
        self.loading: bool = False
        self.installed: bool = is_gliner2_installed()
        self.using_local_cache: bool = resolve_local_hf_snapshot(model_name) is not None
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()

    @property
    def status(self) -> str:
        """Compact UI/telemetry status: off | unavailable | loading | ready | error."""
        if not self.installed:
            return "unavailable"
        if not self.enabled:
            return "off"
        if self.model is not None:
            return "ready"
        if self.loading:
            return "loading"
        if self.model_error is not None:
            return "error"
        return "loading"

    def preload_async(self) -> None:
        if (
            not self.enabled
            or not self.installed
            or self.model is not None
            or self.model_error is not None
            or self.loading
        ):
            return
        self.loading = True
        threading.Thread(
            target=self._ensure_model,
            kwargs={"block": True},
            name="airlock-gliner-loader",
            daemon=True,
        ).start()

    def _ensure_model(self, block: bool = True) -> None:
        if not self.enabled or self.model is not None or self.model_error is not None:
            return
        if not self.installed:
            self.model_error = "gliner2/torch not installed"
            self.loading = False
            return
        if not self._lock.acquire(blocking=block):
            return
        loaded_now = False
        try:
            if self.model is not None or self.model_error is not None:
                return
            self.loading = True
            local_snapshot = resolve_local_hf_snapshot(self.model_name)
            load_target = local_snapshot or self.model_name
            self.using_local_cache = local_snapshot is not None
            prev_offline = os.environ.get("HF_HUB_OFFLINE")
            if local_snapshot is not None:
                os.environ["HF_HUB_OFFLINE"] = "1"
            try:
                if self.quiet_load:
                    with (
                        contextlib.redirect_stdout(io.StringIO()),
                        contextlib.redirect_stderr(io.StringIO()),
                    ):
                        try:
                            from transformers.utils import logging as hf_logging

                            hf_logging.set_verbosity_error()
                        except Exception:
                            pass
                        from gliner2 import GLiNER2

                        self.model = GLiNER2.from_pretrained(load_target)
                else:
                    from gliner2 import GLiNER2

                    self.model = GLiNER2.from_pretrained(load_target)

                # Optional MPS override (CPU default avoids GPU/WindowServer contention & 5s Metal JIT)
                device = os.getenv("AIRLOCK_NLP_DEVICE", "cpu").strip().lower()
                if device == "mps":
                    import torch

                    if torch.backends.mps.is_available():
                        self.model = self.model.to("mps")
                loaded_now = True
            except Exception as exc:
                self.model_error = str(exc)
                try:
                    log_dir = Path.home() / ".airlock" / "logs"
                    log_dir.mkdir(parents=True, exist_ok=True)
                    (log_dir / "nlp_error.log").write_text(f"{exc!r}\n", encoding="utf-8")
                except Exception:
                    pass
            finally:
                if local_snapshot is not None:
                    if prev_offline is None:
                        os.environ.pop("HF_HUB_OFFLINE", None)
                    else:
                        os.environ["HF_HUB_OFFLINE"] = prev_offline
                self.loading = False
        finally:
            self._lock.release()

        if loaded_now and self.on_ready is not None:
            try:
                self.on_ready()
            except Exception:
                pass

    def predict(
        self,
        texts: list[str],
        enabled_categories: dict[str, bool],
        threshold: float = 0.5,
        block_on_load: bool = False,
    ) -> list[list[dict[str, Any]]] | None:
        """Predict semantic spans. Returns None if model is unavailable or still loading."""
        if not self.enabled or not texts:
            return [[] for _ in texts]

        label_map = {
            label: meta["category"]
            for label, meta in SEMANTIC_LABELS.items()
            if enabled_categories.get(meta["category"], False)
        }
        if not label_map:
            return [[] for _ in texts]

        if not block_on_load and self.model is None:
            self.preload_async()
            return None

        self._ensure_model(block=block_on_load)
        if self.model is None:
            return None

        entity_types = {label: SEMANTIC_LABELS[label]["description"] for label in label_map}
        try:
            with self._infer_lock:
                raw_results = self.model.batch_extract_entities(
                    texts,
                    entity_types,
                    batch_size=8,
                    threshold=threshold,
                    include_confidence=True,
                    include_spans=True,
                )
        except Exception as exc:
            self.model_error = str(exc)
            return None

        out: list[list[dict[str, Any]]] = []
        for item in raw_results:
            entities: list[dict[str, Any]] = []
            for label, values in item.get("entities", {}).items():
                category = label_map.get(label)
                if not category:
                    continue
                for val in values:
                    if isinstance(val, dict):
                        entities.append(
                            {
                                "label": label,
                                "category": category,
                                "text": str(val.get("text", "")),
                                "score": float(val.get("confidence", threshold)),
                                "start": val.get("start"),
                                "end": val.get("end"),
                            }
                        )
                    elif val:
                        entities.append(
                            {
                                "label": label,
                                "category": category,
                                "text": str(val),
                                "score": threshold,
                                "start": None,
                                "end": None,
                            }
                        )
            out.append(entities)
        return out
