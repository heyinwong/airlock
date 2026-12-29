"""Optional local GLiNER2 NLP contextual detector (lazy-loaded via .[nlp] extra)."""

from __future__ import annotations

import contextlib
import io
import os
import threading
from typing import Any

DEFAULT_GLINER2_MODEL = "fastino/gliner2-base-v1"

SEMANTIC_LABELS: dict[str, dict[str, str]] = {
    "person name": {
        "category": "PII",
        "description": "Full names of people, employees, clients, students, or contacts.",
    },
    "email address": {
        "category": "PII",
        "description": "Email addresses or direct electronic contact identifiers.",
    },
    "phone number": {
        "category": "PII",
        "description": "Phone, mobile, emergency contact, or direct contact numbers.",
    },
    "home address": {
        "category": "Location",
        "description": "Residential, street, unit, suburb, city, postcode, or mailing addresses.",
    },
    "identity document": {
        "category": "Identity",
        "description": "Passport, driver licence, tax file number, Medicare, or government ID references.",
    },
    "student identifier": {
        "category": "Education",
        "description": "Student ID, student number, candidate number, or enrolment identifier.",
    },
    "student academic record": {
        "category": "Education",
        "description": "Grades, transcripts, exam marks, course results, or academic records.",
    },
    "bank account": {
        "category": "Financial",
        "description": "Bank account, BSB, routing number, salary account, or payment account details.",
    },
    "salary or payment amount": {
        "category": "Financial",
        "description": "Salary, payroll, invoice, payment, refund, budget, revenue, or monetary amount.",
    },
    "password or secret": {
        "category": "Security",
        "description": "Password, secret, API key, bearer token, access token, or credential.",
    },
    "numeric percentage or score": {
        "category": "Numeric",
        "description": "Percentages, scores, ratios, rates, or numeric performance indicators.",
    },
    "confidential business project": {
        "category": "Business",
        "description": "Confidential project, internal roadmap, strategy, board paper, or commercial forecast.",
    },
    "restricted document": {
        "category": "Custom",
        "description": "Restricted distribution, do not share, internal only, or private sensitivity marker.",
    },
}


class OptionalGLiNER2Detector:
    """Span-aware local GLiNER2 wrapper that degrades gracefully when .[nlp] is not installed."""

    def __init__(
        self,
        model_name: str = DEFAULT_GLINER2_MODEL,
        enabled: bool = False,
        quiet_load: bool = True,
    ) -> None:
        self.model_name = model_name
        self.enabled = enabled and os.getenv("AIRLOCK_DISABLE_GLINER", "0") != "1"
        self.quiet_load = quiet_load and os.getenv("AIRLOCK_VERBOSE_GLINER", "0") != "1"
        self.model: Any = None
        self.model_error: str | None = None
        self.loading: bool = False
        self._lock = threading.Lock()

    def preload_async(self) -> None:
        if not self.enabled or self.model is not None or self.model_error is not None or self.loading:
            return
        self.loading = True
        threading.Thread(target=self._ensure_model, daemon=True).start()

    def _ensure_model(self, block: bool = True) -> None:
        if not self.enabled or self.model is not None or self.model_error is not None:
            return
        if not self._lock.acquire(blocking=block):
            return
        try:
            if self.model is not None or self.model_error is not None:
                return
            try:
                if self.quiet_load:
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                        from gliner2 import GLiNER2

                        self.model = GLiNER2.from_pretrained(self.model_name)
                else:
                    from gliner2 import GLiNER2

                    self.model = GLiNER2.from_pretrained(self.model_name)
            except Exception as exc:
                self.model_error = str(exc)
            finally:
                self.loading = False
        finally:
            self._lock.release()

    def predict(
        self,
        texts: list[str],
        enabled_categories: dict[str, bool],
        threshold: float = 0.5,
        block_on_load: bool = False,
    ) -> list[list[dict[str, Any]]]:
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
            return [[] for _ in texts]

        self._ensure_model(block=block_on_load)
        if self.model is None:
            return [[] for _ in texts]

        entity_types = {label: SEMANTIC_LABELS[label]["description"] for label in label_map}
        try:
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
            return [[] for _ in texts]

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
