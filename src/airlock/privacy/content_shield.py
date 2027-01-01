"""Local 22 MB ONNX cyberbullying, harassment, and hate-speech shield (zero PyTorch).

Uses ``minuva/MiniLMv2-toxic-jigsaw-onnx`` (Apache 2.0, 21.8 MB quantized ONNX) running via
``onnxruntime`` + ``tokenizers`` at ~6 ms per 11-line batch on any Apple Silicon MacBook.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Callable

import numpy as np

DEFAULT_TOXICITY_MODEL = "minuva/MiniLMv2-toxic-jigsaw-onnx"
DEFAULT_TOXICITY_ONNX = "model_optimized_quantized.onnx"

# Prevent developer terminal/code phrases ("kill the process", "abort signal") from false-flagging
_BENIGN_TECH_RE = re.compile(
    r"\b(?:kill(?:ed|ing)?|abort(?:ed)?|terminate|crash(?:ed)?)\b.{0,28}\b"
    r"(?:process|pid|port|server|worker|thread|job|pod|container|daemon|session|task|nginx|python|node|docker|app)\b",
    re.IGNORECASE,
)

# High-precision local multilingual insult/harassment fallback phrases (covers CJK cyberbullying
# alongside English ONNX model without needing a huge multilingual transformer)
_CJK_HARASSMENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:去死吧?|滚出去|废物东西|脑残|傻逼|智障|丑八怪|没人喜欢你|你怎么不去死|烂人|人渣)"),
)

_LABEL_BADGE: dict[str, str] = {
    "threat": "HIDDEN:THREAT",
    "identity_hate": "HIDDEN:HATE",
    "severe_toxic": "HIDDEN:ABUSE",
    "insult": "HIDDEN:INSULT",
    "obscene": "HIDDEN:ABUSE",
    "toxic": "HIDDEN:TOXIC",
}


def is_toxicity_onnx_installed() -> bool:
    try:
        return (
            importlib.util.find_spec("onnxruntime") is not None
            and importlib.util.find_spec("tokenizers") is not None
        )
    except Exception:
        return False


def resolve_local_toxicity_snapshot(
    model_name: str = DEFAULT_TOXICITY_MODEL,
    onnx_file: str = DEFAULT_TOXICITY_ONNX,
) -> Path | None:
    override = os.getenv("AIRLOCK_TOXICITY_MODEL_PATH")
    if override:
        p = Path(override)
        if (p / onnx_file).is_file() and (p / "tokenizer.json").is_file():
            return p

    hub_dir = Path(
        os.getenv("HF_HUB_CACHE")
        or os.getenv("HUGGINGFACE_HUB_CACHE")
        or (Path.home() / ".cache" / "huggingface" / "hub")
    )
    repo_dir = hub_dir / f"models--{model_name.replace('/', '--')}"
    snapshots_dir = repo_dir / "snapshots"
    if not snapshots_dir.is_dir():
        return None

    candidates: list[Path] = []
    ref_main = repo_dir / "refs" / "main"
    if ref_main.is_file():
        rev = ref_main.read_text(encoding="utf-8").strip()
        if rev:
            candidates.append(snapshots_dir / rev)
    candidates.extend(sorted(snapshots_dir.iterdir(), reverse=True))

    for cand in candidates:
        if (
            cand.is_dir()
            and (cand / "config.json").is_file()
            and (cand / "tokenizer.json").is_file()
            and (cand / onnx_file).is_file()
        ):
            return cand
    return None


class OptionalToxicityDetector:
    """Fast (~6 ms) on-device ONNX detector for cyberbullying, threats, insults, and hate speech."""

    backend_name = "MiniLMv2-toxic (ONNX)"

    def __init__(
        self,
        model_name: str = DEFAULT_TOXICITY_MODEL,
        onnx_file: str = DEFAULT_TOXICITY_ONNX,
        enabled: bool = False,
        threshold: float = 0.72,
        on_ready: Callable[[], None] | None = None,
    ) -> None:
        self.model_name = model_name
        self.onnx_file = onnx_file
        self.enabled = bool(enabled)
        self.threshold = float(threshold)
        self.on_ready = on_ready

        self.session: Any = None
        self.tokenizer: Any = None
        self.id2label: dict[int, str] = {}
        self._input_names: set[str] = set()

        self.installed: bool = is_toxicity_onnx_installed()
        self.loading: bool = False
        self.model_error: str | None = None
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()

    @property
    def status(self) -> str:
        if not self.enabled:
            return "off"
        if not self.installed:
            return "rules_only"
        if self.session is not None:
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
            or self.session is not None
            or self.model_error is not None
            or self.loading
        ):
            return
        self.loading = True
        threading.Thread(
            target=self._ensure_model,
            kwargs={"block": True},
            name="airlock-toxicity-loader",
            daemon=True,
        ).start()

    def _ensure_model(self, block: bool = True) -> None:
        if not self.enabled or self.session is not None or self.model_error is not None:
            return
        if not self.installed:
            self.loading = False
            return
        if not self._lock.acquire(blocking=block):
            return
        loaded_now = False
        try:
            if self.session is not None or self.model_error is not None:
                return
            self.loading = True
            try:
                snap = resolve_local_toxicity_snapshot(self.model_name, self.onnx_file)
                if snap is None:
                    from huggingface_hub import snapshot_download

                    snap = Path(
                        snapshot_download(
                            repo_id=self.model_name,
                            allow_patterns=[
                                "config.json",
                                "tokenizer.json",
                                "tokenizer_config.json",
                                self.onnx_file,
                            ],
                        )
                    )

                import onnxruntime as ort
                from tokenizers import Tokenizer

                cfg = json.loads((snap / "config.json").read_text(encoding="utf-8"))
                self.id2label = {int(k): str(v) for k, v in cfg.get("id2label", {}).items()}

                tok = Tokenizer.from_file(str(snap / "tokenizer.json"))
                tok.enable_padding(pad_id=0, pad_token="[PAD]")
                tok.enable_truncation(max_length=128)
                self.tokenizer = tok

                opts = ort.SessionOptions()
                opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                opts.log_severity_level = 3
                self.session = ort.InferenceSession(
                    str(snap / self.onnx_file),
                    sess_options=opts,
                    providers=["CPUExecutionProvider"],
                )
                self._input_names = {i.name for i in self.session.get_inputs()}
                loaded_now = True
            except Exception as exc:
                self.model_error = str(exc)
            finally:
                self.loading = False
        finally:
            self._lock.release()

        if loaded_now and self.on_ready is not None:
            try:
                self.on_ready()
            except Exception:
                pass

    def score_lines(
        self,
        texts: list[str],
        *,
        threshold: float | None = None,
        block_on_load: bool = False,
    ) -> list[dict[str, Any] | None]:
        """Return ``{label, badge, score}`` for each abusive/toxic line, else ``None``."""
        if not self.enabled or not texts:
            return [None for _ in texts]

        thr = float(self.threshold if threshold is None else threshold)
        severe_thr = max(0.50, thr - 0.16)
        results: list[dict[str, Any] | None] = [None for _ in texts]

        # 1. Instant deterministic CJK harassment check (0.05 ms) + benign tech filter
        onnx_indices: list[int] = []
        onnx_texts: list[str] = []
        for idx, raw in enumerate(texts):
            s = raw.strip()
            if len(s) < 3:
                continue
            if _BENIGN_TECH_RE.search(s):
                continue
            if any(p.search(s) for p in _CJK_HARASSMENT_PATTERNS):
                results[idx] = {
                    "label": "insult",
                    "badge": "HIDDEN:HARASSMENT",
                    "score": 0.95,
                }
                continue
            # Only send lines with Latin text to the English MiniLMv2 ONNX classifier
            if any("a" <= ch.lower() <= "z" for ch in s):
                onnx_indices.append(idx)
                onnx_texts.append(s)

        if not onnx_texts or not self.installed:
            return results

        if not block_on_load and self.session is None:
            self.preload_async()
            return results

        self._ensure_model(block=block_on_load)
        if self.session is None or self.tokenizer is None:
            return results

        try:
            with self._infer_lock:
                encs = self.tokenizer.encode_batch(onnx_texts)
                ids = np.array([e.ids for e in encs], dtype=np.int64)
                mask = np.array([e.attention_mask for e in encs], dtype=np.int64)
                feeds: dict[str, np.ndarray] = {"input_ids": ids, "attention_mask": mask}
                if "token_type_ids" in self._input_names:
                    feeds["token_type_ids"] = np.array([e.type_ids for e in encs], dtype=np.int64)
                logits = self.session.run(None, feeds)[0]
                probs = 1.0 / (1.0 + np.exp(-np.clip(logits, -30.0, 30.0)))
        except Exception as exc:
            self.model_error = str(exc)
            return results

        # Prioritize most informative sub-label (threat > identity_hate > severe_toxic > insult > toxic)
        priority = ("threat", "identity_hate", "severe_toxic", "insult", "obscene", "toxic")
        for idx, row in zip(onnx_indices, probs):
            label_scores = {
                self.id2label.get(i, f"cls_{i}"): float(p) for i, p in enumerate(row)
            }
            best_lbl = None
            best_score = 0.0
            for lbl in priority:
                sc = label_scores.get(lbl, 0.0)
                req = severe_thr if lbl in ("threat", "identity_hate", "severe_toxic") else thr
                if sc >= req:
                    best_lbl = lbl
                    best_score = max(sc, label_scores.get("toxic", sc))
                    break
            if best_lbl is not None:
                results[idx] = {
                    "label": best_lbl,
                    "badge": _LABEL_BADGE.get(best_lbl, "HIDDEN:TOXIC"),
                    "score": best_score,
                }
        return results
