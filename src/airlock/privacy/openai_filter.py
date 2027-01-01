"""Optional local OpenAI privacy-filter (50M active MoE) ONNX detector with constrained BIOES Viterbi.

Uses ``openai/privacy-filter`` (Apache 2.0) running 100% locally via ``onnxruntime`` + ``tokenizers``
with zero PyTorch dependency (~21 MB runtime vs ~690 MB PyTorch).
"""

from __future__ import annotations

import importlib.util
import json
import os
import threading
from pathlib import Path
from typing import Any, Callable

import numpy as np

DEFAULT_OPENAI_FILTER_MODEL = "openai/privacy-filter"
DEFAULT_OPENAI_ONNX_VARIANT = "model_q4.onnx"

# Map openai/privacy-filter's 8 official span classes into Airlock's privacy categories
OPENAI_LABEL_TO_CATEGORY: dict[str, str] = {
    "secret": "Security",
    "account_number": "Financial",
    "private_person": "PII",
    "private_email": "PII",
    "private_phone": "PII",
    "private_date": "PII",
    "private_address": "Location",
    "private_url": "Security",
}

OPENAI_LABEL_BADGE: dict[str, str] = {
    "secret": "AI:SECRET",
    "account_number": "AI:ACCOUNT",
    "private_person": "AI:PERSON",
    "private_email": "AI:EMAIL",
    "private_phone": "AI:PHONE",
    "private_date": "AI:DOB",
    "private_address": "AI:ADDRESS",
    "private_url": "AI:URL",
}


def is_onnx_privacy_filter_installed() -> bool:
    """Return True when onnxruntime and tokenizers are importable."""
    try:
        return (
            importlib.util.find_spec("onnxruntime") is not None
            and importlib.util.find_spec("tokenizers") is not None
        )
    except Exception:
        return False


def resolve_local_openai_filter_snapshot(
    model_name: str = DEFAULT_OPENAI_FILTER_MODEL,
    variant: str = DEFAULT_OPENAI_ONNX_VARIANT,
) -> Path | None:
    """Locate a cached local snapshot containing config.json, tokenizer.json, and onnx weights."""
    override = os.getenv("AIRLOCK_PRIVACY_FILTER_PATH")
    if override:
        p = Path(override)
        if (p / "onnx" / variant).is_file() and (p / "tokenizer.json").is_file():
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
            and (cand / "onnx" / variant).is_file()
        ):
            return cand
    return None


def _build_bioes_transition_matrix(id2label: list[str]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build exact constrained BIOES Viterbi transition/start/end log-masks."""
    n = len(id2label)
    neg_inf = -1e9
    trans = np.full((n, n), neg_inf, dtype=np.float32)
    start_mask = np.full(n, neg_inf, dtype=np.float32)
    end_mask = np.full(n, neg_inf, dtype=np.float32)

    parsed: list[tuple[str, str]] = []
    for lbl in id2label:
        if lbl == "O" or "-" not in lbl:
            parsed.append(("O", ""))
        else:
            p, ent = lbl.split("-", 1)
            parsed.append((p, ent))

    for j, (pj, _) in enumerate(parsed):
        if pj in ("O", "B", "S"):
            start_mask[j] = 0.0
        if pj in ("O", "E", "S"):
            end_mask[j] = 0.0

    for i, (pi, ei) in enumerate(parsed):
        for j, (pj, ej) in enumerate(parsed):
            if pi in ("O", "E", "S"):
                if pj in ("O", "B", "S"):
                    trans[i, j] = 0.0
            elif pi in ("B", "I"):
                if pj in ("I", "E") and ei == ej:
                    trans[i, j] = 0.0

    return trans, start_mask, end_mask


def viterbi_decode_bioes(
    logits: np.ndarray,
    id2label: list[str],
    trans: np.ndarray,
    start_mask: np.ndarray,
    end_mask: np.ndarray,
    o_bias: float = 0.0,
) -> tuple[list[str], list[float]]:
    """Run constrained BIOES Viterbi decoding over per-token logits ``(seq_len, num_labels)``."""
    seq_len, num_labels = logits.shape
    if seq_len == 0:
        return [], []

    # Numerically stable log-softmax
    shifted = logits.astype(np.float32) - np.max(logits, axis=-1, keepdims=True)
    log_z = np.log(np.sum(np.exp(shifted), axis=-1, keepdims=True))
    log_probs = shifted - log_z
    probs = np.exp(log_probs)

    emissions = log_probs.copy()
    if o_bias != 0.0 and num_labels > 0:
        emissions[:, 0] += float(o_bias)

    dp = np.empty((seq_len, num_labels), dtype=np.float32)
    back = np.zeros((seq_len, num_labels), dtype=np.int32)
    dp[0] = emissions[0] + start_mask

    for t in range(1, seq_len):
        scores = dp[t - 1][:, None] + trans
        best_prev = np.argmax(scores, axis=0)
        back[t] = best_prev
        dp[t] = scores[best_prev, np.arange(num_labels)] + emissions[t]

    last_scores = dp[seq_len - 1] + end_mask
    path = [0] * seq_len
    path[seq_len - 1] = int(np.argmax(last_scores))
    for t in range(seq_len - 2, -1, -1):
        path[t] = int(back[t + 1, path[t + 1]])

    labels = [id2label[idx] if 0 <= idx < num_labels else "O" for idx in path]
    token_scores = [float(probs[t, path[t]]) for t in range(seq_len)]
    return labels, token_scores


def extract_spans_from_bioes(
    text: str,
    offsets: list[tuple[int, int]],
    labels: list[str],
    scores: list[float],
) -> list[dict[str, Any]]:
    """Merge BIOES token tags + tokenizer char offsets into trimmed character spans."""
    raw_spans: list[tuple[str, int, int, float]] = []
    cur_ent: str | None = None
    cur_s = 0
    cur_e = 0
    cur_scores: list[float] = []

    def _flush() -> None:
        nonlocal cur_ent, cur_scores
        if cur_ent is not None and cur_e > cur_s:
            mean_sc = float(sum(cur_scores) / max(len(cur_scores), 1))
            raw_spans.append((cur_ent, cur_s, cur_e, mean_sc))
        cur_ent = None
        cur_scores = []

    for (s, e), lbl, sc in zip(offsets, labels, scores):
        if lbl == "O" or e <= s:
            _flush()
            continue
        pref, ent = lbl.split("-", 1)
        if pref == "S":
            _flush()
            raw_spans.append((ent, s, e, sc))
        elif pref == "B":
            _flush()
            cur_ent, cur_s, cur_e, cur_scores = ent, s, e, [sc]
        elif pref == "I":
            if cur_ent == ent:
                cur_e = e
                cur_scores.append(sc)
            else:
                _flush()
                cur_ent, cur_s, cur_e, cur_scores = ent, s, e, [sc]
        elif pref == "E":
            if cur_ent == ent:
                cur_e = e
                cur_scores.append(sc)
                _flush()
            else:
                _flush()
                raw_spans.append((ent, s, e, sc))
        else:
            _flush()
    _flush()

    out: list[dict[str, Any]] = []
    for ent, s, e, sc in raw_spans:
        # Trim leading/trailing whitespace produced by BPE space-prefixed tokens (e.g. " Xixian")
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e <= s:
            continue
        cat = OPENAI_LABEL_TO_CATEGORY.get(ent)
        if not cat:
            continue
        out.append(
            {
                "label": ent,
                "badge": OPENAI_LABEL_BADGE.get(ent, f"AI:{cat.upper()}"),
                "category": cat,
                "text": text[s:e],
                "score": sc,
                "start": s,
                "end": e,
            }
        )
    return out


class OptionalOpenAIPrivacyFilter:
    """Fast local ONNX backend for ``openai/privacy-filter`` (~70 ms per 10-line batch on CPU)."""

    backend_name = "openai/privacy-filter"

    def __init__(
        self,
        model_name: str = DEFAULT_OPENAI_FILTER_MODEL,
        variant: str = DEFAULT_OPENAI_ONNX_VARIANT,
        enabled: bool = False,
        on_ready: Callable[[], None] | None = None,
        o_bias: float = 0.0,
    ) -> None:
        self.model_name = model_name
        self.variant = variant
        self.enabled = enabled and os.getenv("AIRLOCK_DISABLE_PRIVACY_FILTER", "0") != "1"
        self.on_ready = on_ready
        self.o_bias = float(o_bias)

        self.session: Any = None
        self.tokenizer: Any = None
        self.id2label: list[str] = []
        self._trans: np.ndarray | None = None
        self._start_mask: np.ndarray | None = None
        self._end_mask: np.ndarray | None = None
        self._input_names: set[str] = set()

        self.model_error: str | None = None
        self.loading: bool = False
        self.installed: bool = is_onnx_privacy_filter_installed()
        self.using_local_cache: bool = (
            resolve_local_openai_filter_snapshot(model_name, variant) is not None
        )
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()

    @property
    def model(self) -> Any:
        return self.session

    @property
    def status(self) -> str:
        if not self.installed:
            return "unavailable"
        if not self.enabled:
            return "off"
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
            name="airlock-privacy-filter-loader",
            daemon=True,
        ).start()

    def _ensure_model(self, block: bool = True) -> None:
        if not self.enabled or self.session is not None or self.model_error is not None:
            return
        if not self.installed:
            self.model_error = "onnxruntime/tokenizers not installed"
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
                snap = resolve_local_openai_filter_snapshot(self.model_name, self.variant)
                if snap is None:
                    from huggingface_hub import snapshot_download

                    snap_str = snapshot_download(
                        repo_id=self.model_name,
                        allow_patterns=[
                            "config.json",
                            "tokenizer.json",
                            "tokenizer_config.json",
                            "viterbi_calibration.json",
                            f"onnx/{self.variant}*",
                        ],
                    )
                    snap = Path(snap_str)
                self.using_local_cache = True

                import onnxruntime as ort
                from tokenizers import Tokenizer

                cfg = json.loads((snap / "config.json").read_text(encoding="utf-8"))
                raw_id2label = cfg.get("id2label", {})
                n_labels = max((int(k) for k in raw_id2label), default=0) + 1
                self.id2label = [str(raw_id2label.get(str(i), "O")) for i in range(n_labels)]
                self._trans, self._start_mask, self._end_mask = _build_bioes_transition_matrix(
                    self.id2label
                )
                self.tokenizer = Tokenizer.from_file(str(snap / "tokenizer.json"))

                sess_opts = ort.SessionOptions()
                sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                sess_opts.log_severity_level = 3  # Suppress noisy provider warnings
                # CPU EP is faster (~70 ms) than partial CoreML EP partitioning (~86 ms) on Apple Silicon
                providers = ["CPUExecutionProvider"]
                if os.getenv("AIRLOCK_ONNX_COREML", "0") == "1":
                    providers = ["CoreMLExecutionProvider", "CPUExecutionProvider"]
                self.session = ort.InferenceSession(
                    str(snap / "onnx" / self.variant),
                    sess_options=sess_opts,
                    providers=providers,
                )
                self._input_names = {inp.name for inp in self.session.get_inputs()}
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
        """Run a single concatenated forward pass across ``texts`` (leverages 128K context & cross-line cues)."""
        if not self.enabled or not texts:
            return [[] for _ in texts]

        if not block_on_load and self.session is None:
            self.preload_async()
            return None

        self._ensure_model(block=block_on_load)
        if self.session is None or self.tokenizer is None:
            return None

        # Join candidate lines with newlines so one 70ms pass scores the whole screen WITH context!
        line_ranges: list[tuple[int, int]] = []
        parts: list[str] = []
        cursor = 0
        for idx, t in enumerate(texts):
            if idx > 0:
                parts.append("\n")
                cursor += 1
            start = cursor
            parts.append(t)
            cursor += len(t)
            line_ranges.append((start, cursor))
        joined = "".join(parts)

        try:
            with self._infer_lock:
                enc = self.tokenizer.encode(joined, add_special_tokens=False)
                if not enc.ids:
                    return [[] for _ in texts]
                ids = np.array([enc.ids[:2048]], dtype=np.int64)
                feeds: dict[str, np.ndarray] = {"input_ids": ids}
                if "attention_mask" in self._input_names:
                    feeds["attention_mask"] = np.ones_like(ids, dtype=np.int64)
                if "position_ids" in self._input_names:
                    feeds["position_ids"] = np.arange(ids.shape[1], dtype=np.int64)[None, :]

                logits = self.session.run(None, feeds)[0][0]
        except Exception as exc:
            self.model_error = str(exc)
            return None

        labels, token_scores = viterbi_decode_bioes(
            logits,
            self.id2label,
            self._trans,
            self._start_mask,
            self._end_mask,
            o_bias=self.o_bias,
        )
        all_spans = extract_spans_from_bioes(
            joined, enc.offsets[: len(labels)], labels, token_scores
        )

        # Map joined-document spans cleanly back to individual line-local char offsets
        per_line: list[list[dict[str, Any]]] = [[] for _ in texts]
        for sp in all_spans:
            if not enabled_categories.get(sp["category"], False):
                continue
            if sp["score"] < threshold:
                continue
            sp_s, sp_e = sp["start"], sp["end"]
            for line_idx, (ls, le) in enumerate(line_ranges):
                if sp_e <= ls or sp_s >= le:
                    continue
                local_s = max(sp_s, ls) - ls
                local_e = min(sp_e, le) - ls
                line_txt = texts[line_idx]
                while local_s < local_e and line_txt[local_s].isspace():
                    local_s += 1
                while local_e > local_s and line_txt[local_e - 1].isspace():
                    local_e -= 1
                if local_e <= local_s:
                    continue
                per_line[line_idx].append(
                    {
                        "label": sp["label"],
                        "badge": sp["badge"],
                        "category": sp["category"],
                        "text": line_txt[local_s:local_e],
                        "score": sp["score"],
                        "start": local_s,
                        "end": local_e,
                    }
                )
        return per_line
